"""Verify the published scorecard without loading a model or private response logs."""

import re
from collections import Counter
from itertools import product

from .audit import INTERRUPTED
from .grading import keys
from .ingest import KIT, digest, load_cases, read
from .provenance import PROTOCOL, fingerprint, initial_refs
from .runners import METHODS, SUITES, Config, prepare
from .scorecard import examples, read_scores
from .tables import render
from .views import rows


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
    meta, records = read_scores(folder)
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
    for r in records:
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
            or r["truncated_calls"] > r["tools"]
            or r["unavailable_calls"] + r["duplicate_calls"] > r["tools"]
            or r["query_count"] > r["delivered_calls"]
            or (m != "tools" and (r["tools"] or r["observed_rows"] > initial))
        ):
            raise ValueError(f"{r['id']}: inconsistent coverage or calls")
        if r["status"] not in INTERRUPTED | {"not_configured"} and (
            r["turns"] != r["tools"] + 1
            or r["tools"] != r["delivered_calls"]
            or r["observed_rows"] < initial
            or r["input_tokens"] > cfg.max_input
            or r["output_tokens"] > cfg.max_output
        ):
            raise ValueError(f"{r['id']}: inconsistent usage or completed turns")
        price = None
        if r["turns"] and cfg.input_usd is not None:
            price = (r["input_tokens"] * cfg.input_usd + r["output_tokens"] * cfg.output_usd) / 1e6
        if price != r["cost_usd"]:
            raise ValueError(f"{r['id']}: inconsistent cost")
        if r["status"] == "citation_not_observed" and not r["cited_unseen"]:
            raise ValueError(f"{r['id']}: missing unobserved citation")
        if r["status"] in INTERRUPTED | {"not_configured"}:
            if r["response_sha256"]:
                raise ValueError("interrupted attempt has a final response digest")
        elif not re.fullmatch("[0-9a-f]{64}", r["response_sha256"]):
            raise ValueError("missing response digest")
        if r["grade"] != _expected_grade(r, answers[cid], cfg):
            raise ValueError(f"{r['id']}: grade mismatch")
        indexed[r["id"]] = r
    if (
        expected
        or type(meta["review_count"]) is not int
        or meta["review_count"] != sum(r["review_pass"] is not None for r in indexed.values())
    ):
        raise ValueError("incomplete report or reviews")
    if (folder / "report.md").read_text("utf-8") != render(list(indexed.values()), meta, views):
        raise ValueError("report.md differs from the computed tables")
    examples(folder, meta, indexed, views)
    if (folder / "environment.json").is_file():
        env = read(folder / "environment.json")
        seen = env["returned_model_names"]
        if (
            env["batch_sha256"] != meta["batch_sha256"]
            or env["manifest_sha256"] != meta["manifest"]
            or env["model"]["sha256"] != cfg.model_sha256
            or env["temperature"] != 0
            or observed_model_names(seen, cfg.model) != sum(r["turns"] for r in records)
            or not re.fullmatch("[0-9a-f]{64}", env["backend"]["binary_sha256"])
        ):
            raise ValueError("environment does not match report")
    return meta, indexed


def observed_model_names(counts, expected):
    if set(counts) != {expected} or type(counts[expected]) is not int:
        raise ValueError("unexpected model names in environment")
    return counts[expected]


def check_report(folder):
    meta, indexed = load_report(folder)
    verified = ["scorecard", "prompts", "predictions", "tables"]
    if (folder / "examples.json").exists():
        verified.append("examples")
    if (folder / "environment.json").exists():
        verified.append("environment references")
    return {
        "suite": meta["suite"],
        "scores": len(indexed),
        "reviewed": meta["review_count"],
        "grade_counts": dict(Counter(r["grade"] for r in indexed.values())),
        "verified": verified,
        "requires_original_log": ["model responses", "tool delivery", "citation visibility"],
    }
