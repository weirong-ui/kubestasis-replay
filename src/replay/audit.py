"""Offline verification of prompts and tool delivery from the frozen views and local response log."""

import json

from .ingest import KIT, digest, load_cases
from .provenance import PROTOCOL, compact
from .runners import Config, attempt
from .views import evidence_index, resolve


def verify_attempt(item, view, transcript=None):
    if (
        item.get("protocol") != PROTOCOL
        or not {"observed_refs", "initial_refs", "queries", "turns", "calls"} <= item.keys()
    ):
        return "untraceable"
    if item.get("status") in {
        "model_error",
        "invalid_response",
        "invalid_usage",
        "timeout",
        "budget",
    }:
        # These failed transports or interrupted turns never earn credit.
        return item["status"]
    try:
        turns = iter(item["turns"])

        def replay_turn(cfg, messages, remaining, timeout):
            turn = next(turns)
            if transcript is not None:
                transcript[:] = list(messages)
                transcript.append({"role": "assistant", "content": turn["content"]})
            return {
                "choices": [{"message": {"content": turn["content"]}}],
                "usage": {"prompt_tokens": turn["input"], "completion_tokens": turn["output"]},
                "model": turn["model"],
            }

        cfg = Config(**item["config"])
        rebuilt = attempt(view, item["method"], cfg, replay_turn)
        if not item["turns"] and item.get("status") != "not_configured":
            return "trace_mismatch"
        for key in (
            "case",
            "prompt_sha256",
            "truncated_chunks",
            "initial_refs",
            "observed_refs",
            "queries",
            "turns",
            "calls",
            "answer",
            "input_tokens",
            "output_tokens",
            "cost_usd",
        ):
            if compact(item.get(key)) != compact(rebuilt.get(key)):
                return "trace_mismatch"
        if rebuilt["status"] != item["status"]:
            return rebuilt["status"] if rebuilt["status"] != "ok" else "trace_mismatch"
        return "unrun" if rebuilt["status"] == "not_configured" else rebuilt["status"]
    except (TypeError, ValueError, KeyError, StopIteration, AttributeError):
        return "trace_mismatch"


def inspect_attempt(path, key, show_messages=False):
    entries = []
    with path.open(encoding="utf-8") as file:
        for line in file:
            item = json.loads(line)
            if f"{item['repeat']}/{item['method']}/{item['case']}" == key:
                entries.append(item)
    if len(entries) != 1:
        raise ValueError("expected exactly one matching attempt")
    item = entries[0]
    if item.get("manifest") != digest(KIT / "manifest.json"):
        raise ValueError("manifest mismatch")
    views = {v["id"]: v for v in load_cases()}
    view = views[item["case"]]
    transcript = []
    status = verify_attempt(item, view, transcript)
    report = {"id": key, "verification": status, "recorded_status": item["status"]}
    if status in (
        "untraceable",
        "trace_mismatch",
        "unrun",
        "timeout",
        "budget",
        "model_error",
        "invalid_response",
        "invalid_usage",
    ):
        return report
    index = evidence_index(view) | item["queries"]
    observed = {r: index[r] for r in item["observed_refs"]}
    cited = {}
    answer = item.get("answer")
    if isinstance(answer, dict) and isinstance(answer.get("claims"), list):
        for claim in answer["claims"]:
            if not isinstance(claim, dict) or not isinstance(claim.get("refs"), list):
                continue
            for ref in claim["refs"]:
                if isinstance(ref, str):
                    data = resolve(observed, ref)
                    cited[ref] = {
                        "status": "observed"
                        if data
                        else "not_observed"
                        if resolve(index, ref)
                        else "unknown",
                        "evidence": data,
                    }
    report.update(
        answer=answer, cited=cited, calls=item["calls"], observed_refs=item["observed_refs"]
    )
    if show_messages:
        report["messages"] = transcript
    return report
