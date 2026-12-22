"""Round-trip the upstream writer without replacing controller source."""

import json
import os
from pathlib import Path

import pytest

from replay import BASE
from replay.capture import capture
from replay.engine import inspect_trace
from replay.upstream import DECISION_SINK, INSPECT_FIX


def sample():
    row = json.loads(Path("tests/fixtures/mixed_builds.jsonl").read_bytes().splitlines()[0])
    row["result"]["timer"] = "not_attempted"
    row["decision"]["signals"] = {"QPS": 1}
    return dict(
        row,
        build=DECISION_SINK,
        seq=1,
        dropped=0,
        instance="pod/" + "a" * 32,
        name="sample",
        namespace="default",
        uid="app-id",
        resource_version="v1",
        write_versions={"status": "v2"},
        finished_at=row["at"],
        returned_error=False,
    )


def inspect(tmp_path, *rows, root=None):
    path = tmp_path / "trace.jsonl"
    path.write_text("\n".join(map(json.dumps, rows)), "utf-8")
    return inspect_trace(path, root)


@pytest.mark.parametrize(
    "change",
    [
        {"uid": ""},
        {"resource_version": 1},
        {"write_versions": {}},
        {"write_versions": {"status": "v2", "timer": "v1"}},
        {"write_versions": {"status": 2}},
        {"instance": "pod/"},
        {"seq": 0},
        {"returned_error": 1},
        {"finished_at": "2026-12-13T11:59:59Z"},
        {"path": "inspect"},
        {"path": "inspect", "evaluated": False},
        {"votes": []},
    ],
)
def test_bad_metadata_never_reaches_go(tmp_path, change):
    report = inspect(tmp_path, sample() | change, root=tmp_path / "absent")
    assert report["issues"]
    assert report["records"][0]["status"] == "incomplete"


def test_native_sequence_gaps_and_loss(tmp_path):
    row = sample()
    report = inspect(tmp_path, dict(row, seq=2), dict(row, seq=4, dropped=1))
    assert [issue["reason"] for issue in report["issues"]] == [
        "sequence_gap",
        "sequence_gap",
        "queue_drops",
    ]
    assert all(r["status"] == "validated" for r in report["records"])


def test_unreadable_object_has_only_request_key(tmp_path):
    row = sample()
    for field in ("uid", "resource_version", "input", "decision"):
        del row[field]
    row.update(path="get", returned_error=True, evaluated=False, votes=[], write_versions={})
    row["result"]["status"] = "not_attempted"
    result = inspect(tmp_path, row)
    assert result["issues"] == []
    assert result["records"][0]["status"] == "skipped"
    row["result"]["status"] = "failed"
    assert inspect(tmp_path, row)["records"][0]["status"] == "incomplete"


@pytest.fixture
def sink():
    if not (root := os.environ.get("KUBESTASIS_SOURCE_SINK")):
        pytest.skip("requires the DecisionSink revision")
    return Path(root)


@pytest.fixture
def empty_metrics():
    row = sample()
    row["input"].update(metrics=[], below_target_since=None)
    row["votes"] = []
    row["decision"].update(reason_code="no_metrics_data", timer_op="clear", signals={})
    return row


def test_omitted_policy_metrics_are_explicitly_empty(tmp_path, empty_metrics):
    result = inspect(tmp_path, empty_metrics)
    assert result["issues"] == []
    assert result["records"][0]["status"] == "validated"
    empty_metrics["input"].pop("metrics")
    assert inspect(tmp_path, empty_metrics)["records"][0]["status"] == "incomplete"


def test_empty_metrics_replay(sink, tmp_path, empty_metrics):
    result = inspect(tmp_path, empty_metrics, root=sink)
    assert result["issues"] == []
    assert result["records"][0]["status"] == "match"


def test_native_collector(sink, tmp_path):
    path = tmp_path / "native.jsonl"
    result = capture(sink, path, inspect_failure=True)
    assert len(result) == 12
    rows = list(map(json.loads, path.read_bytes().splitlines()))
    assert [r["seq"] for r in rows] == list(range(1, 13))
    assert len({r["instance"] for r in rows}) == 1
    assert all(r["dropped"] == 0 and r["build"] == DECISION_SINK for r in rows)
    assert all("scenario" not in r and "persisted" not in r for r in rows)
    assert [r["path"] for r in rows] == ["scaler"] * 10 + ["finalizer", "inspect"]
    assert [v["want"] for v in rows[0]["votes"]] == [6, None]
    assert rows[0]["input"]["last_scaling_at"] is None
    assert rows[0]["input"]["current"] == 4
    assert rows[0]["decision"]["to"] == 6
    assert set(rows[0]["write_versions"]) == {"prewrite", "spec", "status"}
    assert rows[1]["write_versions"] == {}
    assert rows[-1]["returned_error"] and not rows[-1]["evaluated"]
    assert all(r["write_sequence_valid"] is True for r in result.values() if r["decision"])
    assert sum(r["replay"] == "match" for r in result.values()) == 10
    with pytest.raises(FileExistsError):
        capture(sink, path)


def test_all_three_builds(sink, tmp_path):
    if not (old := os.environ.get("KUBESTASIS_SOURCE")) or not (
        new := os.environ.get("KUBESTASIS_SOURCE_0ED8C47")
    ):
        pytest.skip("requires both historical revisions")
    runs = capture(sink, inspect_failure=True)
    previous = capture(new, inspect_failure=True)
    assert runs == {name: dict(r, build=DECISION_SINK) for name, r in previous.items()}
    mixed = list(
        map(json.loads, Path("tests/fixtures/mixed_builds.jsonl").read_bytes().splitlines())
    )
    result = inspect(tmp_path, *mixed, sample(), root=[sink, old, new])
    assert result["issues"] == []
    assert [r["replayed_build"] for r in result["records"]] == [BASE, INSPECT_FIX, DECISION_SINK]
    assert all(r["status"] == "match" for r in result["records"])
