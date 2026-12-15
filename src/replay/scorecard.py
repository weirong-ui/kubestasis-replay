"""Read published scores and a small selection of single-turn answers, without grading keys."""

import csv
import hashlib
import io
import json
import math
from collections import Counter

from .audit import citations
from .ingest import read
from .provenance import fingerprint, initial_refs
from .runners import Config, prepare, validate


def _parse(row):
    for key in ("decision_match", "prediction_case_matches", "review_pass"):
        if row[key] not in ("True", "False", ""):
            raise ValueError(f"invalid boolean in {key}")
        row[key] = None if row[key] == "" else row[key] == "True"
    for key in (
        "repeat",
        "claims",
        "tools",
        "turns",
        "truncated_chunks",
        "initial_rows",
        "observed_rows",
        "query_count",
        "delivered_calls",
        "truncated_calls",
        "unavailable_calls",
        "duplicate_calls",
        "cited_observed",
        "cited_unseen",
        "cited_unknown",
        "input_tokens",
        "output_tokens",
    ):
        row[key] = int(row[key])
        if row[key] < 0:
            raise ValueError(f"negative {key}")
    for key in ("to", "supported"):
        row[key] = int(row[key]) if row[key] else None
    for key in ("latency_ms", "cost_usd"):
        if key == "cost_usd" and not row[key]:
            row[key] = None
            continue
        row[key] = float(row[key])
        if not math.isfinite(row[key]) or row[key] < 0:
            raise ValueError(f"invalid {key}")
    return row


def read_scores(folder):
    meta = read(folder / "metadata.json")
    data = (folder / "scores.csv").read_bytes()
    if hashlib.sha256(data).hexdigest() != meta["scores_sha256"]:
        raise ValueError("scores.csv digest mismatch")
    reader = csv.DictReader(io.StringIO(data.decode("utf-8-sig"), newline=""))
    if not reader.fieldnames or len(set(reader.fieldnames)) != len(reader.fieldnames):
        raise ValueError("invalid scores.csv header")
    return meta, [_parse(r) for r in reader]


def examples(folder, meta, scores, views):
    """Reconstruct a public excerpt entirely from the frozen case and the exact response."""
    path = folder / "examples.json"
    if not path.exists():
        return {}
    cfg = Config(**meta["config"])
    selected = {}
    for key, content in read(path).items():
        row = scores[key]
        if (
            row["turns"] != 1
            or row["tools"]
            or not isinstance(content, str)
            or fingerprint([content]) != row["response_sha256"]
        ):
            raise ValueError(f"{key}: example digest mismatch")
        view = views[row["case"]]
        messages, _ = prepare(view, row["method"], cfg.max_input, cfg.ranker)
        observed = sorted(initial_refs(messages))
        answer = json.loads(content)
        refs = citations({"queries": {}, "observed_refs": observed, "answer": answer}, view)
        counts = Counter(r["status"] for r in refs.values())
        if (
            fingerprint(messages) != row["prompt_sha256"]
            or validate(answer, view, observed) != row["status"]
            or answer.get("verdict") != row["verdict"]
            or len(answer["claims"]) != row["claims"]
            or (
                row["case"].startswith("P")
                and (answer["action"] != row["action"] or answer["to"] != row["to"])
            )
            or (row["cited_observed"], row["cited_unseen"], row["cited_unknown"])
            != (counts["observed"], counts["not_observed"], counts["unknown"])
        ):
            raise ValueError(f"{key}: example disagrees with scores")
        selected[key] = {
            **{
                k: row[k]
                for k in (
                    "status",
                    "method",
                    "repeat",
                    "input_tokens",
                    "output_tokens",
                    "latency_ms",
                    "grade",
                )
            },
            "queries": {},
            "calls": [],
            "observed": observed,
            "answer": answer,
            "response": content,
            "citations": {k: v["status"] for k, v in refs.items()},
        }
    return selected
