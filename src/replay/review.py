"""Prepare two blinded review sets. Only the coordinator keeps the mapping."""

import json
import secrets
from pathlib import Path

from jinja2 import Environment, FileSystemLoader

from .audit import verify_attempt
from .ingest import digest, read
from .provenance import compact, fingerprint
from .records import read_batch
from .views import evidence_index, resolve


def _units(log, group_identical):
    """Never merge by case or a predicted decision alone. Require the full recorded exchange."""
    groups = {}
    representatives = {}
    for key, item in log.items.items():
        view = log.views[item["case"]]
        status = verify_attempt(item, view)
        if status in ("trace_mismatch", "untraceable"):
            raise ValueError("unverifiable batch")
        if status != "ok":
            continue
        unit = key
        if group_identical:
            signature = fingerprint(
                [item[k] for k in ("case", "turns", "calls", "queries", "observed_refs")]
            )
            unit = representatives.setdefault(signature, key)
        groups.setdefault(unit, []).append(key)
    return groups


def create_packets(path: Path, out: Path, *, group_identical=False):
    log = read_batch(path)
    groups = _units(log, group_identical)
    entries = {}
    for key in groups:
        item = log.items[key]
        view = log.views[item["case"]]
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
        "batch_sha256": log.sha256,
        "assignments": {},
        "claims": {k: len(v["answer"]["claims"]) for k, v in entries.items()},
        "group_identical": group_identical,
        "groups": groups,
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
    return {
        "per_reviewer": len(entries),
        "eligible_attempts": sum(map(len, groups.values())),
        "batch_sha256": private["batch_sha256"],
    }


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


def read_decisions(path, reviews, *, batch_sha256=None):
    data = read(reviews)
    if not isinstance(data, dict) or data.get("batch_sha256") != (batch_sha256 or digest(path)):
        raise ValueError("review batch mismatch")
    decisions = data.get("decisions")
    if not isinstance(decisions, dict):
        raise TypeError("invalid review file")
    return decisions


def _agreement(pairs):
    """Binary counts before adjudication. Kappa is undefined for constant agreement."""
    n = len(pairs)
    yes = sum(a and b for a, b in pairs)
    no = sum(not a and not b for a, b in pairs)
    left = sum(a for a, _ in pairs)
    right = sum(b for _, b in pairs)
    expected = left * right + (n - left) * (n - right)
    denom = n * n - expected
    return {
        "total": n,
        "both_yes": yes,
        "both_no": no,
        "a_yes_b_no": left - yes,
        "a_no_b_yes": right - yes,
        "agreement": (yes + no) / n if n else None,
        "cohen_kappa": ((yes + no) * n - expected) / denom if denom else None,
    }


def reconcile(path, out, adjudications=None):
    private = read(out / "coordinator.json")
    if private["batch_sha256"] != digest(path):
        raise ValueError("batch changed after review assignment")
    if "groups" in private:
        log = read_batch(path)
        groups = _units(log, private["group_identical"])
        sizes = {k: len(log.items[k]["answer"]["claims"]) for k in groups}
        if (
            log.sha256 != private["batch_sha256"]
            or groups != private["groups"]
            or sizes != private["claims"]
        ):
            raise ValueError("incorrect review groups")
    else:
        groups = {k: [k] for k in private["claims"]}
    if set(private["assignments"]) != {"A", "B"}:
        raise ValueError("expected two reviewers")
    reviews = {}
    for name, mapping in private["assignments"].items():
        rows = read(out / name / "review.json")
        if (
            len(mapping) != len(groups)
            or set(mapping.values()) != set(groups)
            or set(mapping) != set(rows)
        ):
            raise ValueError("incorrect review IDs")
        reviews[name] = {key: rows[code] for code, key in mapping.items()}
    adjudicated = read(adjudications) if adjudications else {}
    if not isinstance(adjudicated, dict) or not all(
        isinstance(r, dict) for r in adjudicated.values()
    ):
        raise ValueError("invalid adjudications")
    final = {}
    differences = {}
    passes, claims = [], []
    for key, count in private["claims"].items():
        a, b = reviews["A"][key], reviews["B"][key]
        left, right = decision(a, count), decision(b, count)
        passes.append((left["pass"], right["pass"]))
        if "claim_support" in a and "claim_support" in b:
            claims.extend(zip(a["claim_support"], b["claim_support"], strict=True))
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
    resolved = {
        "batch_sha256": private["batch_sha256"],
        "resolved_units": len(final),
        "group_identical": private.get("group_identical", False),
        "decisions": {k: result for unit, result in final.items() for k in groups[unit]},
    }
    agreement = {
        "batch_sha256": private["batch_sha256"],
        "group_identical": private.get("group_identical", False),
        "eligible_attempts": sum(map(len, groups.values())),
        "review_units": len(groups),
        "disputes": len(differences),
        "pass": _agreement(passes),
        "claims_in_units": sum(private["claims"].values()),
        "claim_support": _agreement(claims),
    }
    for name, data in (("disputes", differences), ("resolved", resolved), ("agreement", agreement)):
        (out / f"{name}.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")
    return {
        "disputed": len(differences),
        "resolved": len(final),
        "pending": len(differences) - len(adjudicated),
    }
