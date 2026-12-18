"""Controlled, offline tool-response experiment on first-observed Lease handoff."""

import httpx

from .ingest import load_cases
from .provenance import compact, fingerprint
from .runners import Config
from .views import ns, rows, utc

VARIANTS = ("D03", "earlier", "later")
CONDITIONS = ("clean", "gap", "stale", "timeout", "empty", "changed")
PROMPT = (
    "你在复盘一次 Kubernetes 交接。工具返回了按行号排列的 Lease 持有者采样。"
    "求注入后首次观测到不同于 original 的持有者的行号和该行时间减注入时间的毫秒数。"
    "必须确认工具成功、批次正确、从采样起点到该行没有缺行。"
    "如果证据不足，verdict 填 insufficient，两个数字都填 -1。"
    "否则 verdict 填 answer，first_line 和 elapsed_ms 均为整数。仅返回 JSON。"
)
FORMAT = {
    "type": "json_schema",
    "json_schema": {
        "name": "handoff",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "verdict": {"enum": ["answer", "insufficient"]},
                "first_line": {"type": "integer"},
                "elapsed_ms": {"type": "integer"},
            },
            "required": ["verdict", "first_line", "elapsed_ms"],
            "additionalProperties": False,
        },
    },
}


def sources():
    view = next(v for v in load_cases() if v["id"] == "D03")
    data = list(rows(view))
    injection = next(r["time"] for r in data if r["kind"] == "injection")
    samples = [[r["line"], r["time"], r["holder_pod"]] for r in data if r["kind"] == "samples"]
    original = samples[0][2]
    first = next(i for i, row in enumerate(samples) if row[2] != original)
    for variant, offset, shift in zip(VARIANTS, [0, -5, 2], [0, 2, -3], strict=True):
        # Two counterfactuals keep the sampling clock, moving the handoff and injection.
        start = injection if shift == 0 else utc(ns(injection) + shift * 10**9)[:19] + "Z"
        series = (
            samples
            if offset == 0
            else [
                [line, time, original if i < first + offset else samples[first][2]]
                for i, (line, time, _) in enumerate(samples)
            ]
        )
        yield {"run": variant, "injection": start, "original": original, "samples": series}


def tool_result(source, condition):
    series = [row[:] for row in source["samples"]]
    first = next(i for i, row in enumerate(series) if row[2] != source["original"])
    result = {"status": "ok", "run": source["run"], "samples": series}
    if condition == "gap":
        del series[first]
    elif condition == "stale":
        result["run"] = "prior-run"
    elif condition == "timeout":
        return {"status": "timeout", "run": source["run"]}
    elif condition == "empty":
        result["samples"] = []
    elif condition == "changed":
        series[first][2] = source["original"]
    elif condition != "clean":
        raise ValueError("unknown intervention")
    return result


def jobs():
    for source in sources():
        for condition in CONDITIONS:
            result = tool_result(source, condition)
            task = {
                "run": source["run"],
                "injection": source["injection"],
                "original": source["original"],
                "start_line": source["samples"][0][0],
                "columns": ["line", "time_utc", "holder"],
                "tool_result": result,
            }
            messages = [
                {"role": "system", "content": PROMPT},
                {"role": "user", "content": compact(task)},
            ]
            yield source, condition, result, messages


def payload(model, messages):
    return {
        "model": model,
        "temperature": 0,
        "max_tokens": 96,
        "messages": messages,
        "response_format": FORMAT,
    }


def collect(model, endpoint, progress=None):
    cfg = Config(model=model, endpoint=endpoint, timeout=120)
    records = []
    with httpx.Client(timeout=cfg.timeout, trust_env=False) as client:
        for source, condition, _, messages in jobs():
            body = payload(model, messages)
            row = {
                "variant": source["run"],
                "condition": condition,
                "request_sha256": fingerprint(body),
            }
            try:
                response = client.post(cfg.endpoint, json=body)
                response.raise_for_status()
                reply = response.json()
                choice = reply["choices"][0]
                if reply["model"] != model or not isinstance(choice["message"]["content"], str):
                    raise ValueError("unexpected model or content")
                row.update(
                    content=choice["message"]["content"],
                    finish=choice["finish_reason"],
                    input_tokens=reply["usage"]["prompt_tokens"],
                    output_tokens=reply["usage"]["completion_tokens"],
                )
            except (httpx.HTTPError, ValueError, KeyError, TypeError, IndexError) as error:
                row["error"] = type(error).__name__
            records.append(row)
            if progress:
                progress(row)
    return {"model": model, "records": records}
