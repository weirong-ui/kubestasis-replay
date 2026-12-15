"""Separate offline grader. The API and model workers never load this module."""

import csv
import json
from collections import Counter

from . import KIT
from .audit import INTERRUPTED, citations, verify_attempt
from .ingest import digest, read
from .provenance import PROTOCOL, fingerprint
from .records import read_batch
from .review import decision, read_decisions
from .runners import validate
from .tables import render


def keys():
    path = KIT / "grading/answers.json"
    if digest(path) != read(KIT / "manifest.json")["files"]["grading/answers.json"]:
        raise ValueError("grading key changed")
    return {r["id"]: r for r in read(path)}


def verify_engine(results):
    expected = keys()
    if set(results) != {k for k in expected if k[0] in "PE"}:
        raise ValueError("missing controlled case")
    for cid, item in results.items():
        for k in ("action", "to", "reason_code"):
            if item[k] != expected[cid][k]:
                raise ValueError(f"{cid}: {k} mismatch")


def decision_match(answer, key):
    """Compare the two prediction fields alone, even for rejected citations."""
    return (
        isinstance(answer, dict)
        and answer.get("case") == key["id"]
        and type(answer.get("to")) is int
        and answer["to"] == key["to"]
        and answer.get("action") == key["action"]
    )


def diagnostics(item):
    """Keep hashes and counts for paired checks without exporting response text."""
    calls = item["calls"]
    responses = [turn["content"] for turn in item["turns"] if "content" in turn]
    return {
        "status": item["status"],
        "turns": len(item["turns"]),
        "delivered_calls": sum(c["delivered"] for c in calls),
        "truncated_calls": sum(bool(c.get("truncated")) for c in calls),
        "unavailable_calls": sum(c["status"] == "unavailable" for c in calls),
        "duplicate_calls": sum(c["status"] == "duplicate" for c in calls),
        "response_sha256": fingerprint(responses)
        if responses and item["status"] not in INTERRUPTED
        else None,
    }


def score(item, v, key, review):
    answer = item.get("answer")
    error = verify_attempt(item, v)
    if error == "ok":
        error = validate(answer, v, item["observed_refs"], item["queries"])
    if error == "ok" and answer["verdict"] != key["verdict"]:
        error = "wrong_verdict"
    if error == "ok" and v["id"].startswith("P") and not decision_match(answer, key):
        error = "wrong_decision"
    if error in ("unrun", "untraceable", "trace_mismatch"):
        return error, None
    count = (
        len(answer["claims"])
        if isinstance(answer, dict) and isinstance(answer.get("claims"), list)
        else 0
    )
    supported = None
    if review:
        supported = review["supported"]
        if (
            type(supported) is not int
            or not 0 <= supported <= count
            or type(review["pass"]) is not bool
        ):
            raise ValueError("invalid review")
        if error == "ok" and (not review["pass"] or supported != count):
            error = "unsupported_or_incomplete"
    if error != "ok":
        return error, supported
    if not v["id"].startswith("P") and not review:
        return "pending", None
    return "pass", supported


def grade(path, out, reviews=None):
    log = read_batch(path, complete=True)
    views, config = log.views, log.config
    answers = keys()
    manual = read_decisions(path, reviews, batch_sha256=log.sha256) if reviews else {}
    if set(manual) - log.items.keys():
        raise ValueError("invalid reviews")
    records = []
    for key, item in log.items.items():
        cid = item["case"]
        review = None
        if key in manual:
            answer = item.get("answer")
            if not isinstance(answer, dict) or not isinstance(answer.get("claims"), list):
                raise ValueError("no claims to review")
            review = decision(manual[key], len(answer["claims"]))
        status, supported = score(item, views[cid], answers[cid], review)
        if status in ("trace_mismatch", "untraceable"):
            raise ValueError(f"{key}: {status}")
        answer = item.get("answer")
        answer = answer if isinstance(answer, dict) else {}
        claims = answer.get("claims")
        is_prediction = cid.startswith("P") and status != "unrun"
        refs = Counter(ref["status"] for ref in citations(item, views[cid]).values())
        records.append(
            {
                "id": key,
                "case": cid,
                "method": item["method"],
                "repeat": item["repeat"],
                "model": config["model"],
                "grade": status,
                "decision_match": decision_match(answer, answers[cid]) if is_prediction else None,
                "prediction_case_matches": answer.get("case") == cid if is_prediction else None,
                "action": answer.get("action")
                if is_prediction and answer.get("action") in ("ScaleUp", "ScaleDown", "None")
                else None,
                "to": answer.get("to") if is_prediction and type(answer.get("to")) is int else None,
                "expected": answers[cid]["verdict"],
                "verdict": answer.get("verdict")
                if answer.get("verdict") in ("answer", "insufficient")
                else None,
                "claims": len(claims) if isinstance(claims, list) else 0,
                "supported": supported,
                "review_pass": review["pass"] if review else None,
                "cited_observed": refs["observed"],
                "cited_unseen": refs["not_observed"],
                "cited_unknown": refs["unknown"],
                "tools": len(item["calls"]),
                "prompt_sha256": item.get("prompt_sha256"),
                "initial_rows": sum(":" in r for r in item.get("initial_refs", [])),
                "observed_rows": sum(
                    ":" in r and not r.startswith("query:") for r in item.get("observed_refs", [])
                ),
                "query_count": len(item.get("queries", {})),
                **diagnostics(item),
                **{
                    k: item[k]
                    for k in (
                        "input_tokens",
                        "output_tokens",
                        "cost_usd",
                        "latency_ms",
                        "truncated_chunks",
                    )
                },
            }
        )
    out.mkdir(exist_ok=True, parents=True)
    with (out / "scores.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(records[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(records)

    meta = {
        "protocol": PROTOCOL,
        "suite": log.suite,
        "rounds": log.rounds,
        "manifest": log.manifest,
        "batch_sha256": log.sha256,
        "scores_sha256": digest(out / "scores.csv"),
        "config": config,
        "review_count": len(manual),
    }
    (out / "metadata.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2) + "\n", "utf-8", newline="\n"
    )
    (out / "report.md").write_text(render(records, meta, views), "utf-8", newline="\n")
    return dict(Counter(r["grade"] for r in records))
