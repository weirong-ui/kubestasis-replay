from copy import deepcopy

import httpx
import pytest

from replay.audit import verify_attempt
from replay.runners import Config, attempt


def response(content, *, inp=100, out=25):
    return {
        "choices": [{"message": {"content": content}}],
        "usage": {"prompt_tokens": inp, "completion_tokens": out},
    }


@pytest.mark.parametrize(
    ("outcome", "status"),
    [
        (TimeoutError(), "timeout"),
        (httpx.RequestError("unavailable"), "model_error"),
        (ValueError("not JSON"), "invalid_response"),
        ({}, "invalid_response"),
        ({"usage": {"prompt_tokens": 5, "completion_tokens": 10}}, "invalid_response"),
        (response("ignored", inp=False), "invalid_usage"),
        (response("ignored", out=1201), "budget"),
        (response("ignored", inp=16001), "budget"),
    ],
)
def test_audit_reconstructs_interrupted_turns(cases, outcome, status):
    view = cases["D01"]
    responses = iter([response('{"tool":"timeline","args":{"kinds":["nodes"]}}'), outcome])

    def ask(*args):
        r = next(responses)
        if isinstance(r, Exception):
            raise r
        return r

    item = attempt(view, "tools", Config("stub"), ask)
    assert item["status"] == status
    assert verify_attempt(item, view) == status
    for key, value in (
        ("observed_refs", ["metrics:71"]),
        ("input_tokens", 1),
        ("answer", {}),
        ("prompt_sha256", "other"),
        ("latency_ms", -1),
        ("latency_ms", float("nan")),
    ):
        assert verify_attempt(dict(item, **{key: value}), view) == "trace_mismatch"
    altered = deepcopy(item)
    altered["calls"][0]["delivered"] = not altered["calls"][0]["delivered"]
    assert verify_attempt(altered, view) == "trace_mismatch"
    altered = deepcopy(item)
    altered["turns"][0]["request_sha256"] = "other"
    assert verify_attempt(altered, view) == "trace_mismatch"


def test_audit_response_after_deadline(cases):
    elapsed = 0

    def late(*args):
        nonlocal elapsed
        elapsed = 60.5
        return response('{"case":"P04"}')

    view = cases["P04"]
    item = attempt(view, "direct", Config("stub"), late, clock=lambda: elapsed)
    assert item["status"] == "timeout"
    assert "content" not in item["turns"][0]
    assert item["latency_ms"] == 60500
    assert verify_attempt(item, view) == "timeout"
    assert verify_attempt(dict(item, latency_ms=10), view) == "trace_mismatch"


def test_audit_budget_before_initial_request(cases):
    view = cases["D01"]
    item = attempt(view, "direct", Config("stub", max_input=1))
    assert item["status"] == "budget" and not item["turns"]
    assert verify_attempt(item, view) == "budget"
    assert verify_attempt(dict(item, status="timeout"), view) == "trace_mismatch"
