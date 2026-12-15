"""Verify the published scorecard without loading a model or private response logs."""

import csv
import hashlib
import io
import math
import re
from collections import Counter
from itertools import product

from .audit import INTERRUPTED
from .grading import keys
from .ingest import KIT, digest, load_cases, read
from .provenance import PROTOCOL, fingerprint, initial_refs
from .runners import METHODS, SUITES, Config, prepare
from .tables import render
from .views import rows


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


def _expected_grade(r, key, cfg):
    prediction = r["case"].startswith("P")
    if r["expected"] != key["verdict"] or r["model"] != cfg.model:
        raise ValueError("unexpected answer key or model")
    status = r["status"]
    if bool(cfg.model) == (status == "not_configured"):
        raise ValueError("model configuration disagrees with status")
    if prediction and cfg.model:
        correct = (
            r["prediction_case_matches"] and r["action"] == key["action"] and r["to"] == key["to"]
        )
        if r["prediction_case_matches"] is None or r["decision_match"] != correct:
            raise ValueError(f"{r['id']}: prediction mismatch")
    elif (
        r["decision_match"] is not None
        or r["prediction_case_matches"] is not None
        or r["action"]
        or r["to"] is not None
    ):
        raise ValueError("unexpected prediction fields")
    reviewed = r["review_pass"] is not None
    if reviewed != (r["supported"] is not None) or (
        reviewed
        and (
            not 0 <= r["supported"] <= r["claims"]
            or r["review_pass"]
            and r["supported"] != r["claims"]
        )
    ):
        raise ValueError("inconsistent review counts")
    if status == "not_configured":
        return "unrun"
    if status in INTERRUPTED | {
        "citation",
        "citation_not_observed",
        "schema",
        "empty",
        "missing_gap",
        "invalid_json",
        "tool_budget",
    }:
        return status
    if (
        status != "ok"
        or r["cited_unseen"]
        or r["cited_unknown"]
        or not r["cited_observed"]
        or not r["claims"]
    ):
        raise ValueError("inconsistent citation or status")
    if r["verdict"] != key["verdict"]:
        return "wrong_verdict"
    if prediction and not r["decision_match"]:
        return "wrong_decision"
    if reviewed and not r["review_pass"]:
        return "unsupported_or_incomplete"
    return "pass" if prediction or reviewed else "pending"


def load_report(folder):
    meta = read(folder / "metadata.json")
    if meta["protocol"] != PROTOCOL or meta["manifest"] != digest(KIT / "manifest.json"):
        raise ValueError("unexpected protocol or manifest")
    if not re.fullmatch("[0-9a-f]{64}", meta["batch_sha256"]):
        raise ValueError("invalid batch digest")
    rounds = meta["rounds"]
    if (
        rounds not in ([1], [1, 2, 3])
        or not all(type(n) is int for n in rounds)
        or meta["suite"] not in SUITES
    ):
        raise ValueError("invalid report plan")
    cfg = Config(**meta["config"])
    views = {v["id"]: v for v in load_cases() if v["id"][0] in SUITES[meta["suite"]]}
    answers = keys()
    data = (folder / "scores.csv").read_bytes()
    if hashlib.sha256(data).hexdigest() != meta["scores_sha256"]:
        raise ValueError("scores.csv digest mismatch")
    reader = csv.DictReader(io.StringIO(data.decode("utf-8-sig"), newline=""))
    if not reader.fieldnames or len(set(reader.fieldnames)) != len(reader.fieldnames):
        raise ValueError("invalid scores.csv header")
    expected = {f"{n}/{m}/{cid}" for n, m, cid in product(rounds, METHODS, views)}
    indexed = {}
    planned = {}
    for cid, view in views.items():
        available = sum(1 for _ in rows(view))
        for method in METHODS:
            prompt, removed = prepare(view, method, cfg.max_input, cfg.ranker)
            planned[cid, method] = (
                fingerprint(prompt),
                removed,
                sum(":" in ref for ref in initial_refs(prompt)),
                available,
            )
    for row in reader:
        r = _parse(row)
        n, m, cid = r["repeat"], r["method"], r["case"]
        if r["id"] != f"{n}/{m}/{cid}" or r["id"] not in expected:
            raise ValueError("unexpected or duplicate report entry")
        expected.remove(r["id"])
        sha, removed, initial, available = planned[cid, m]
        if (r["prompt_sha256"], r["truncated_chunks"], r["initial_rows"]) != (
            sha,
            removed,
            initial,
        ):
            raise ValueError(f"{r['id']}: prompt mismatch")
        if (
            r["observed_rows"] > available
            or r["tools"] > 4
            or r["turns"] > 5
            or r["delivered_calls"] > r["tools"]
            or r["query_count"] > r["delivered_calls"]
            or (m != "tools" and (r["tools"] or r["observed_rows"] > initial))
        ):
            raise ValueError(f"{r['id']}: inconsistent coverage or calls")
        if r["status"] in INTERRUPTED | {"not_configured"}:
            if r["response_sha256"]:
                raise ValueError("interrupted attempt has a final response digest")
        elif not re.fullmatch("[0-9a-f]{64}", r["response_sha256"]):
            raise ValueError("missing response digest")
        if r["grade"] != _expected_grade(r, answers[cid], cfg):
            raise ValueError(f"{r['id']}: grade mismatch")
        indexed[r["id"]] = r
    if expected or meta["review_count"] != sum(
        r["review_pass"] is not None for r in indexed.values()
    ):
        raise ValueError("incomplete report or reviews")
    if (folder / "report.md").read_text("utf-8") != render(list(indexed.values()), meta, views):
        raise ValueError("report.md differs from the computed tables")
    return meta, indexed


def check_report(folder):
    meta, indexed = load_report(folder)
    return {
        "suite": meta["suite"],
        "scores": len(indexed),
        "reviewed": meta["review_count"],
        "grade_counts": dict(Counter(r["grade"] for r in indexed.values())),
        "verified": ["scorecard", "prompts", "predictions", "tables"],
        "requires_original_log": ["model responses", "tool delivery", "citation visibility"],
    }
