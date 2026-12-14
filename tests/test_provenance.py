import json
from copy import deepcopy

import pytest

from replay.audit import inspect_attempt, verify_attempt
from replay.facts import describe
from replay.grading import keys, score
from replay.ingest import KIT, digest
from replay.runners import Config, attempt, initial_refs, prepare
from replay.tools import events_near


def reply(view, *refs):
    return {
        "case": view["id"],
        "verdict": "answer",
        "claims": [{"text": "fact", "refs": list(refs)}],
        "limits": [],
        "missing": [],
    }


def run(v, method, answer, *tools, **options):
    responses = iter([*tools, answer])

    def backend(*_):
        return {
            "choices": [{"message": {"content": json.dumps(next(responses))}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 20},
        }

    result = attempt(v, method, Config("stub", **options), backend)
    assert verify_attempt(result, v) == result["status"]
    return result


def fetch(*ids):
    return {"tool": "evidence", "args": {"ids": list(ids)}}


def test_observed_and_rechecked(cases):
    v = cases["D01"]
    a = reply(v, "metrics:71")
    direct = run(v, "direct", a)
    assert direct["status"] == "ok"
    assert score(direct, v, keys()["D01"], None)[0] == "pending"
    for method in ("retrieval", "tools"):
        missing = run(v, method, a)
        assert missing["status"] == "citation_not_observed"
        assert "metrics:71" not in missing["observed_refs"]
        assert (
            score(missing, v, keys()["D01"], {"supported": 1, "pass": True})[0]
            == "citation_not_observed"
        )
        missing["observed_refs"].append("metrics:71")
        assert verify_attempt(missing, v) == "trace_mismatch"
    found = run(v, "tools", a, fetch("metrics:71"))
    assert found["status"] == "ok" and "metrics:71" in found["turns"][1]["refs"]
    assert found["calls"][0]["delivered"]
    for field in ("result_sha256", "sent_sha256", "refs", "args"):
        altered = deepcopy(found)
        altered["calls"][0][field] = "forged"
        assert verify_attempt(altered, v) == "trace_mismatch"
    del found["observed_refs"]
    assert verify_attempt(found, v) == "untraceable"
    assert score({"status": "ok", "answer": a}, v, keys()["D01"], None) == ("untraceable", None)
    assert run(v, "retrieval", a, ranker="bm25")["status"] == "ok"
    assert run(v, "direct", a, max_input=3500)["status"] == "citation_not_observed"


def test_audit_cli(cases, tmp_path):
    v = cases["D01"]
    a = reply(v, "metrics:71", "metrics:49")
    item = run(v, "tools", a, fetch("metrics:49"))
    path = tmp_path / "audit.jsonl"
    item.update(repeat=1, manifest=digest(KIT / "manifest.json"))
    path.write_text(json.dumps(item), "utf-8")
    result = inspect_attempt(path, "1/tools/D01", True)
    assert result["cited"]["metrics:71"] == {"status": "not_observed", "evidence": []}
    assert result["cited"]["metrics:49"]["status"] == "observed"
    assert len(result["messages"]) == 5
    assert "metrics:71" not in result["messages"][-2]["content"]
    with pytest.raises(ValueError, match="one matching"):
        inspect_attempt(path, "1/tools/D02")


def test_ranges_and_truncation(cases):
    v = cases["D01"]
    a = reply(v, "samples:102-104")
    assert (
        run(v, "tools", a, fetch("samples:102", "samples:104"))["status"] == "citation_not_observed"
    )
    assert run(v, "tools", a, fetch("samples:102-104"))["status"] == "ok"
    r = run(v, "tools", a, fetch("samples:102-154"), max_input=3500)
    assert r["calls"][0]["truncated"] and r["calls"][0]["refs"] == []
    assert r["status"] == "citation_not_observed"
    assert (
        run(v, "tools", reply(v, "metrics:49-71"), fetch("metrics:49", "metrics:71"))["status"]
        == "citation"
    )
    d2 = cases["D02"]
    assert run(d2, "tools", reply(d2, "metrics:71"), fetch("metrics:71"))["status"] == "citation"


def test_tool_result_visibility(cases):
    v = cases["D01"]
    pod = v["evidence"]["metrics"]["rows"][0][2]
    tool = {"tool": "counter_delta", "args": {"pod": pod, "field": "decisions_total"}}
    assert run(v, "tools", reply(v, "metrics:49", "metrics:71"), tool)["status"] == "ok"
    assert run(v, "tools", reply(v, "metrics:51"), tool)["status"] == "citation_not_observed"
    t = {"tool": "timeline", "args": {"kinds": ["nodes"]}}
    assert run(v, "tools", reply(v, "nodes:299", "nodes:452"), t)["status"] == "ok"
    assert run(v, "tools", reply(v, "nodes:455"), t)["status"] == "citation_not_observed"


@pytest.mark.parametrize(
    ("trial", "lines", "count"), [("P1", [180, 204, 228], 195), ("P3", [181, 205, 229], 226)]
)
def test_zero_hit_query(cases, trial, lines, count):
    v = cases["D08"]
    anchors = [f"{trial}.replicas:{line}" for line in lines]
    query = events_near(v, trial, anchors)
    ref = query["query_id"]
    assert query["summary"]["checked"] == count
    assert query["summary"]["count"] == 0
    assert events_near(v, trial, list(reversed(anchors)))["query_id"] == ref
    assert events_near(v, trial, anchors, 29)["query_id"] != ref
    tool = {"tool": "events_near", "args": {"trial": trial, "anchors": anchors}}
    result = run(v, "tools", reply(v, ref), tool)
    assert result["status"] == "ok"
    assert result["queries"][ref] == query["summary"]
    assert run(v, "tools", reply(v, ref))["status"] == "citation"
    assert (
        run(v, "tools", reply(v, f"{trial}.failures:1"), tool)["status"] == "citation_not_observed"
    )
    result["queries"][ref]["count"] = 12
    assert verify_attempt(result, v) == "trace_mismatch"


def test_prompt_coverage(cases):
    for cid in ("D05", "D06"):
        for method in ("direct", "retrieval", "tools"):
            msgs, _ = prepare(cases[cid], method, 16000)
            assert "尝试写入之前计数" in msgs[1]["content"]
            assert "definition" in initial_refs(msgs)
    for ranker in ("overlap", "bm25"):
        for method in ("direct", "retrieval", "tools"):
            msgs, _ = prepare(cases["D08"], method, 16000, ranker)
            assert {"P1.replicas:228", "P3.replicas:229"} <= initial_refs(msgs)
    for cid in ("P04", "E02"):
        v = cases[cid]
        assert run(v, "direct", reply(v, "votes[0].want", "policy"))["status"] == (
            "schema" if cid == "P04" else "ok"
        )


@pytest.mark.parametrize(
    ("sec", "fragments", "anchors"),
    [
        (940, ["晚 5.000 秒", "早 10.000 秒"], [189, 192]),
        (970, ["晚 20.000 秒"], [192]),
        (935, ["同时", "早 15.000 秒"], [189, 192]),
        (980, ["晚 30.000 秒"], [192]),
    ],
)
def test_offset_sign(cases, sec, fragments, anchors):
    v = cases["D07"]
    v["evidence"]["P2"]["failures"]["rows"][-1][1] = sec
    result = describe(v)
    last = result["claims"][-1]
    assert all(s in last["text"] for s in fragments)
    assert last["refs"] == [f"P2.replicas:{line}" for line in anchors] + ["P2.failures:22"]
    assert result["summary"]["P2 邻近失败"] == 1
