import json
from pathlib import Path

import pytest

from replay.engine import inspect_trace

SAMPLES = Path("tests/fixtures/write_sequence.jsonl")


def test_write_order_without_go():
    report = inspect_trace(SAMPLES)
    a, b, c = report["records"]
    assert all(row["decision_match"] is None for row in (a, b, c))
    assert all(row["status"] == "validated" for row in (a, b, c))
    assert a["write_sequence_valid"] is b["write_sequence_valid"] is True
    assert a["failed"] == [] and b["failed"] == ["prewrite"]
    assert c["write_sequence_valid"] is False
    assert c["write_issues"] == ["spec_after_prewrite_failure"]
    assert report["issues"] == [{"line": 3, "reason": "spec_after_prewrite_failure"}]


def check(tmp_path, stages, action="ScaleDown", timer_op="keep"):
    sample = json.loads(SAMPLES.read_text("utf-8").splitlines()[0])
    sample["decision"].update(action=action, timer_op=timer_op)
    sample["result"].update(stages)
    path = tmp_path / "row.jsonl"
    path.write_text(json.dumps(sample), "utf-8")
    return inspect_trace(path)["records"][0]


@pytest.mark.parametrize(
    ("stages", "reason"),
    [
        ({"prewrite": "not_attempted"}, "spec_after_prewrite_not_attempted"),
        ({"spec": "failed"}, "status_after_spec_failure"),
        ({"spec": "not_attempted"}, "status_after_spec_not_attempted"),
        ({"timer": "ok"}, "unexpected_timer"),
        ({"timer": "failed", "spec": "unknown"}, "prewrite_after_timer_failure"),
    ],
)
def test_inconsistent_writes(tmp_path, stages, reason):
    row = check(tmp_path, stages)
    assert row["write_sequence_valid"] is False
    assert reason in row["write_issues"]


def test_hold_decision_does_not_write_replicas(tmp_path):
    row = check(tmp_path, {}, action="None")
    assert row["write_issues"] == ["unexpected_prewrite", "unexpected_spec"]
    assert row["write_sequence_valid"] is False


@pytest.mark.parametrize(
    "stages",
    [
        {"prewrite": "unknown"},
        {"spec": "unknown"},
        {"timer": "unknown"},
        {"spec": "not_attempted", "status": "not_attempted"},
        {"status": "not_attempted"},
    ],
)
def test_missing_observations_are_not_failures(tmp_path, stages):
    row = check(tmp_path, stages)
    assert row["write_sequence_valid"] is None
    assert row["write_issues"] == row["failed"] == []


def test_unknown_after_failure_retains_known_failure(tmp_path):
    row = check(tmp_path, {"prewrite": "failed", "spec": "unknown", "status": "not_attempted"})
    assert row["write_sequence_valid"] is None
    assert row["write_issues"] == []
    assert row["failed"] == ["prewrite"]


def test_timer_is_optional_but_can_block_all_later_writes(tmp_path):
    # This input has a previous low-load timestamp, so clearing it needs a patch.
    assert check(tmp_path, {}, "ScaleUp", "clear")["write_sequence_valid"] is None
    assert check(tmp_path, {"timer": "ok"}, "ScaleUp", "clear")["write_sequence_valid"] is True
    stages = dict.fromkeys(("prewrite", "spec", "status"), "not_attempted")
    stages["timer"] = "failed"
    assert check(tmp_path, stages, "ScaleUp", "clear")["write_sequence_valid"] is True
    stages["prewrite"] = "ok"
    assert check(tmp_path, stages, "ScaleUp", "clear")["write_issues"] == [
        "prewrite_after_timer_failure"
    ]
