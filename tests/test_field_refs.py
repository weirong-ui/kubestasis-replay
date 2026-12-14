import json
from copy import deepcopy

import pytest

from replay.audit import verify_attempt
from replay.provenance import compact, initial_refs
from replay.runners import Config, attempt, prepare
from replay.schema import policy_refs, response_format


def options(messages):
    schema = response_format(messages, True)["json_schema"]["schema"]
    answer = schema.get("anyOf", [schema])[0]
    claims = answer["properties"]["claims"]["items"]
    return claims["properties"]["refs"]["items"]["enum"]


def test_field_refs_only_affect_policy_citation_paths(cases):
    with pytest.raises(ValueError, match="structured"):
        Config(field_refs=True)
    for cid, view in cases.items():
        for method in ("direct", "retrieval", "tools"):
            messages, _ = prepare(view, method, 16000, "bm25")
            if cid.startswith("D"):
                assert response_format(messages) == response_format(messages, True)
                continue
            refs = options(messages)
            assert refs == sorted(initial_refs(messages))
            assert "input.current" in refs and "input:current" not in refs
            assert ("known.to" in refs) == cid.startswith("E")
            assert "votes[0].want" in refs
            assert not {"reason_code", "grading", "expected"} & set(refs)


def test_field_refs_follow_delivered_evidence(cases):
    messages, _ = prepare(cases["P04"], "tools", 16000)
    context = json.loads(messages[1]["content"])
    context["evidence"] = []
    messages[1]["content"] = compact(context)
    messages.append(
        {
            "role": "assistant",
            "content": compact({"tool": "evidence", "args": {"ids": ["votes[0]"]}}),
        }
    )
    messages.append({"role": "user", "content": compact({"status": "result_too_large"})})
    assert options(messages) == ["policy"]
    messages[-1]["content"] = compact({"status": "ok", "data": {"votes[0]": [{"want": 1}]}})
    assert policy_refs(messages) == ["policy", "votes[0]", "votes[0].want"]
    assert "votes[1]" not in options(messages)


def test_constraint_is_audited_but_does_not_change_grading(cases):
    view = cases["P04"]

    def backend(*args):
        answer = {
            "case": "P04",
            "verdict": "answer",
            "claims": [{"text": "example", "refs": ["input:current"]}],
            "missing": [],
            "limits": [],
            "action": "None",
            "to": 5,
        }
        return {
            "choices": [{"message": {"content": compact(answer)}}],
            "usage": {"prompt_tokens": 200, "completion_tokens": 30},
        }

    original = attempt(view, "direct", Config("test", structured=True), backend)
    del original["config"]["field_refs"]
    assert verify_attempt(original, view) == "citation"
    constrained = attempt(view, "direct", Config("test", structured=True, field_refs=True), backend)
    assert original["prompt_sha256"] == constrained["prompt_sha256"]
    assert original["turns"][0]["request_sha256"] != constrained["turns"][0]["request_sha256"]
    assert verify_attempt(constrained, view) == "citation"
    altered = deepcopy(constrained)
    altered["config"]["field_refs"] = False
    assert verify_attempt(altered, view) == "trace_mismatch"
