import json

import pytest

from replay import BASE
from replay.engine import inspect_trace, snapshot


def record():
    return {
        "v": 1,
        "build": BASE,
        "at": "2026-12-13T12:00:00.123456789Z",
        "instance": "one/boot",
        "seq": 1,
        "run": "a",
        "evaluated": True,
        "path": "scaler",
        "input": {
            "current": 5,
            "min": 1,
            "max": 10,
            "has_source": True,
            "has_policy": True,
            "window_s": 60,
            "cooldown_s": 120,
            "hysteresis_pct": 10,
            "step_pct": 20,
            "last_scaling_at": None,
            "below_target_since": "2026-12-13T11:59:00.123456790Z",
            "metrics": [{"type": "QPS", "target": "100"}],
        },
        "votes": [{"type": "QPS", "index": 0, "target": "100", "ok": True, "want": 1}],
        "result": {"prewrite": "not_attempted", "spec": "not_attempted", "status": "ok"},
        "decision": {"action": "None", "to": 5, "reason_code": "stabilizing", "timer_op": "keep"},
    }


def test_validation():
    r = record()
    assert snapshot("1", r, r["at"])["below"].endswith("123456790Z")
    r["votes"][0]["index"] = 1
    with pytest.raises(ValueError, match="vote"):
        snapshot("1", r, r["at"])
    r["votes"][0]["index"] = 0
    r["votes"][0]["target"] = "99"
    with pytest.raises(ValueError, match="sequence"):
        snapshot("1", r, r["at"])
    r["input"]["has_source"] = False
    r["votes"] = []
    assert not snapshot("1", r, r["at"])["source"]
    r["input"]["has_policy"] = False
    assert not snapshot("1", r, r["at"])["policy"]


def test_jsonl_faults(tmp_path):
    path = tmp_path / "input.jsonl"
    r = record()
    items = [
        r,
        dict(r, instance="two"),
        dict(r, seq=3, dropped=1),
        r,
        dict(r, seq=4, at="2026-12-13T11:58:00Z", evaluated=False),
        dict(r, seq=5, build="unknown"),
        dict(r, seq=6, input={}),
    ]
    path.write_text("\n".join(map(json.dumps, items)) + '\n{"v":', "utf-8")
    info = inspect_trace(path)
    assert [i["status"] for i in info["records"]] == ["validated"] * 3 + [
        "incomplete",
        "skipped",
    ] + ["incomplete"] * 3
    assert {i["reason"] for i in info["issues"]} >= {
        "sequence_gap",
        "queue_drops",
        "out_of_order",
        "duplicate",
        "version",
    }
    assert info["issues"][-1]["line"] == 8


@pytest.mark.parametrize("stage", ["prewrite", "spec", "status"])
def test_write_failures(stage, tmp_path):
    r = record()
    stages = ["prewrite", "spec", "status"]
    r["result"] = {
        k: "ok" if i < stages.index(stage) else "failed" if k == stage else "not_attempted"
        for i, k in enumerate(stages)
    }
    path = tmp_path / "write.jsonl"
    path.write_text(json.dumps(r), "utf-8")
    item = inspect_trace(path)["records"][0]
    assert item["failed"] == [stage]
    assert item["writes"] == r["result"]


def test_live_go(tmp_path):
    import os

    if not os.environ.get("KUBESTASIS_SOURCE"):
        pytest.skip("requires a pinned Go checkout")
    a, b = record(), record()
    b["seq"] = 2
    b["input"]["below_target_since"] = "2026-12-13T11:59:00.123456789Z"
    c = record()
    c["seq"] = 3
    c["input"]["metrics"] *= 2
    c["votes"].append(dict(c["votes"][0], index=1, want=8))
    path = tmp_path / "boundary.jsonl"
    path.write_text("\n".join(map(json.dumps, [a, b, c])), "utf-8")
    data = inspect_trace(path, os.environ["KUBESTASIS_SOURCE"])
    assert not data["issues"]
    first, second, third = data["records"]
    assert first["status"] == "match"
    assert first["decision_match"] is True and first["write_sequence_valid"] is True
    assert second["status"] == "mismatch" and second["replayed"]["to"] == 4
    assert second["decision_match"] is False and second["write_sequence_valid"] is True
    assert third["replayed"]["to"] == 8


def test_replay_does_not_hide_bad_write_sequence():
    import os

    if not (root := os.environ.get("KUBESTASIS_SOURCE")):
        pytest.skip("requires a pinned Go checkout")
    report = inspect_trace("tests/fixtures/write_sequence.jsonl", root)
    assert [row["decision_match"] for row in report["records"]] == [True, True, True]
    assert [row["write_sequence_valid"] for row in report["records"]] == [True, True, False]
    assert report["issues"] == [{"line": 3, "reason": "spec_after_prewrite_failure"}]
