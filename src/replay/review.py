"""Prepare two blinded review sets. Only the coordinator keeps the mapping."""

import json
import secrets
from pathlib import Path

from jinja2 import Environment, FileSystemLoader

from .audit import verify_attempt
from .ingest import KIT, digest, load_cases, read
from .provenance import compact
from .views import evidence_index, resolve


def create_packets(path: Path, out: Path):
    views = {v["id"]: v for v in load_cases()}
    manifest = digest(KIT / "manifest.json")
    entries = {}
    seen = set()
    for line in path.read_text("utf-8").splitlines():
        item = json.loads(line)
        cid = item["case"]
        key = f"{item['repeat']}/{item['method']}/{cid}"
        if item.get("manifest") != manifest:
            raise ValueError("manifest mismatch")
        if key in seen:
            raise ValueError("duplicate answers")
        seen.add(key)
        view = views[cid]
        status = verify_attempt(item, view)
        if status in ("trace_mismatch", "untraceable"):
            raise ValueError("unverifiable batch")
        if status != "ok":
            continue
        index = evidence_index(view) | item["queries"]
        answer = {
            k: v
            for k, v in item["answer"].items()
            if k in {"case", "verdict", "claims", "action", "to", "limits", "missing"}
        }
        answer["claims"] = [{"text": c["text"], "refs": c["refs"]} for c in answer["claims"]]
        refs = {r: resolve(index, r) for c in answer["claims"] for r in c["refs"]}
        entries[key] = {
            "question": view["question"],
            "task": view["task"],
            "answer": answer,
            "cited": refs,
            "case_evidence": view["evidence"],
        }
    if not entries:
        raise ValueError("no reviewable answers")
    out.mkdir(parents=True, exist_ok=False)
    private = {
        "batch_sha256": digest(path),
        "assignments": {},
        "claims": {k: len(v["answer"]["claims"]) for k, v in entries.items()},
    }
    templates = Environment(loader=FileSystemLoader(Path(__file__).parent / "web"), autoescape=True)
    form = templates.get_template("review.html")
    for name in ("A", "B"):
        folder = out / name
        folder.mkdir()
        keys = list(entries)
        secrets.SystemRandom().shuffle(keys)
        ids = {secrets.token_hex(8): key for key in keys}
        private["assignments"][name] = ids
        rows = [{"id": code, **entries[key]} for code, key in ids.items()]
        with (folder / "answers.jsonl").open("x", encoding="utf-8") as f:
            for row in rows:
                print(compact(row), file=f)
        (folder / "review.html").write_text(form.render(rows=rows), "utf-8")
        template = {code: {"pass": None, "supported": None, "note": ""} for code in ids}
        (folder / "review.json").write_text(json.dumps(template, indent=2), "utf-8")
    (out / "coordinator.json").write_text(json.dumps(private, indent=2), "utf-8")
    return {"per_reviewer": len(entries), "batch_sha256": private["batch_sha256"]}


def decision(row, count):
    if (
        not isinstance(row, dict)
        or type(row.get("pass")) is not bool
        or type(row.get("supported")) is not int
        or not 0 <= row["supported"] <= count
    ):
        raise ValueError("incomplete review or invalid supported count")
    if row["pass"] and row["supported"] != count:
        raise ValueError("passing decision requires support for every claim")
    if "claim_support" in row:
        flags = row["claim_support"]
        if (
            not isinstance(flags, list)
            or len(flags) != count
            or any(type(flag) is not bool for flag in flags)
            or sum(flags) != row["supported"]
        ):
            raise ValueError("claim support disagrees with summary")
    return {"pass": row["pass"], "supported": row["supported"]}


def read_decisions(path, reviews):
    data = read(reviews)
    if not isinstance(data, dict) or data.get("batch_sha256") != digest(path):
        raise ValueError("review batch mismatch")
    decisions = data.get("decisions")
    if not isinstance(decisions, dict):
        raise TypeError("invalid review file")
    return decisions


def reconcile(path, out, adjudications=None):
    private = read(out / "coordinator.json")
    if private["batch_sha256"] != digest(path):
        raise ValueError("batch changed after review assignment")
    reviews = {}
    for name, mapping in private["assignments"].items():
        rows = read(out / name / "review.json")
        if set(mapping) != set(rows):
            raise ValueError("incorrect review IDs")
        reviews[name] = {key: rows[code] for code, key in mapping.items()}
    adjudicated = read(adjudications) if adjudications else {}
    final = {}
    differences = {}
    for key, count in private["claims"].items():
        a, b = reviews["A"][key], reviews["B"][key]
        left, right = decision(a, count), decision(b, count)
        same_claims = (
            "claim_support" not in a
            or "claim_support" not in b
            or a["claim_support"] == b["claim_support"]
        )
        if left == right and same_claims:
            final[key] = left
        else:
            differences[key] = {"A": a, "B": b}
            if key in adjudicated:
                note = adjudicated[key].get("note", "")
                if not isinstance(note, str) or not note.strip():
                    raise ValueError("provide an adjudication note")
                final[key] = decision(adjudicated[key], count)
    if set(adjudicated) - set(differences):
        raise ValueError("adjudication applies only to disputed items")
    resolved = {"batch_sha256": private["batch_sha256"], "decisions": final}
    for name, data in (("disputes", differences), ("resolved", resolved)):
        (out / f"{name}.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")
    return {
        "disputed": len(differences),
        "resolved": len(final),
        "pending": len(differences) - len(adjudicated),
    }
