"""Offline verification of prompts and tool delivery from the frozen views and local response log."""

import json
import math

import httpx

from .ingest import KIT, digest, load_cases
from .provenance import PROTOCOL, compact
from .runners import METHODS, Config, attempt
from .views import evidence_index, resolve

INTERRUPTED = {
    "timeout",
    "budget",
    "model_error",
    "invalid_response",
    "invalid_usage",
}
INCOMPLETE = INTERRUPTED | {"untraceable", "trace_mismatch", "unrun"}


def _rebuild(item, view, transcript, *, failed_before_receive=False):
    cfg = Config(**item["config"])
    turns = iter(item["turns"])
    status = item["status"]
    # Offline computation must not time out because of a busy grading host.
    elapsed = 0

    def replay_turn(cfg, messages, remaining, timeout):
        nonlocal elapsed
        turn = next(turns, None)
        if turn is None:
            # Reproduce the failure boundary, never synthesize an answer or usage.
            if status == "timeout":
                raise TimeoutError
            if status == "model_error":
                raise httpx.RequestError("recorded transport failure")
            if status == "invalid_usage":
                return {"usage": {"prompt_tokens": None, "completion_tokens": None}}
            if status == "invalid_response":
                if failed_before_receive:
                    raise ValueError("response could not be decoded")
                return {}
            raise StopIteration
        response = {
            "usage": {"prompt_tokens": turn["input"], "completion_tokens": turn["output"]},
            "model": turn["model"],
        }
        if "content" in turn:
            response["choices"] = [{"message": {"content": turn["content"]}}]
            if transcript is not None:
                transcript[:] = list(messages)
                transcript.append({"role": "assistant", "content": turn["content"]})
        elif status == "timeout" and item["latency_ms"] >= 1000 * cfg.timeout:
            # The server returned usage after the deadline. No content was accepted.
            elapsed = cfg.timeout + 1
        return response

    return attempt(view, item["method"], cfg, replay_turn, clock=lambda: elapsed)


def verify_attempt(item, view, transcript=None):
    if (
        item.get("protocol") != PROTOCOL
        or not {"observed_refs", "initial_refs", "queries", "turns", "calls"} <= item.keys()
    ):
        return "untraceable"
    try:
        latency = item["latency_ms"]
        if (
            type(latency) not in (int, float)
            or not math.isfinite(latency)
            or latency < 0
            or not isinstance(item["turns"], list)
            or (item["status"] in INTERRUPTED and "answer" in item)
        ):
            return "trace_mismatch"
        rebuilt = _rebuild(item, view, transcript)
        if item["status"] == "invalid_response" and (
            rebuilt["observed_refs"] != item["observed_refs"] or rebuilt["calls"] != item["calls"]
        ):
            rebuilt = _rebuild(item, view, transcript, failed_before_receive=True)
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
            if (key in item) != (key in rebuilt) or compact(item.get(key)) != compact(
                rebuilt.get(key)
            ):
                return "trace_mismatch"
        if rebuilt["status"] != item["status"]:
            return "trace_mismatch"
        return "unrun" if rebuilt["status"] == "not_configured" else rebuilt["status"]
    except (TypeError, ValueError, KeyError, StopIteration, AttributeError, OverflowError):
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
    return audit_record(item, view, show_messages)


def audit_record(item, view, show_messages=False):
    key = f"{item['repeat']}/{item['method']}/{item['case']}"
    transcript = []
    status = verify_attempt(item, view, transcript)
    report = {"id": key, "verification": status, "recorded_status": item["status"]}
    if status in INCOMPLETE:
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


def load_archive(path):
    """Verify a snapshot of an explicitly selected log for the local case viewer."""
    manifest = digest(KIT / "manifest.json")
    views = {v["id"]: v for v in load_cases()}
    records = {}
    config = None
    with path.open(encoding="utf-8") as f:
        for line in f:
            item = json.loads(line)
            cid, method, n = item["case"], item["method"], item["repeat"]
            if (
                item.get("manifest") != manifest
                or cid not in views
                or method not in METHODS
                or type(n) is not int
                or n not in range(1, 4)
            ):
                raise ValueError("invalid archive entry")
            if config is not None and config != item["config"]:
                raise ValueError("mixed configurations")
            config = item["config"]
            current = records.setdefault(cid, {})
            key = f"{n}/{method}"
            if key in current:
                raise ValueError("duplicate archive entry")
            report = audit_record(item, views[cid])
            status = report["verification"]
            if status in ("untraceable", "trace_mismatch"):
                raise ValueError(f"{report['id']}: {status}")
            current[key] = record = {"status": status, "method": method, "repeat": n}
            if status in INCOMPLETE:
                if status in INTERRUPTED:
                    record["diagnostics"] = {
                        k: item.get(k)
                        for k in ("latency_ms", "input_tokens", "output_tokens", "calls", "turns")
                    }
                continue
            record.update(
                latency_ms=item["latency_ms"],
                input_tokens=item["input_tokens"],
                output_tokens=item["output_tokens"],
                calls=item["calls"],
                queries=item["queries"],
                observed=item["observed_refs"],
                answer=report.get("answer"),
                response=item["turns"][-1]["content"],
                citations={k: v["status"] for k, v in report["cited"].items()},
            )
    if not records:
        raise ValueError("empty archive")
    return Config(**config), records
