import json
import os
from pathlib import Path

import pytest

from replay.capture import capture
from replay.engine import inspect_trace


def test_controller_round_trip(tmp_path):
    if not (root := os.environ.get("KUBESTASIS_SOURCE")):
        pytest.skip("requires a pinned Go checkout")
    path = tmp_path / "rounds.jsonl"
    runs = capture(root, path)
    assert len(runs) == 11
    assert runs["finalizer"]["replay"] == "skipped"
    assert runs["finalizer"]["decision"] is None
    assert runs["finalizer"]["write_sequence_valid"] is None
    assert all(r["write_sequence_valid"] is True for k, r in runs.items() if k != "finalizer")
    assert sum(r["replay"] == "match" for r in runs.values()) == 10
    for name, row in runs.items():
        assert row["returned_error"] == name.endswith("-failure")
        assert row["queries"] == (0 if name in ("finalizer", "no-source", "no-policy") else 2)
    for name, replicas, reported, stages in [
        ("success", 6, 6, ["ok", "ok", "ok"]),
        ("prewrite-failure", 4, 0, ["failed", "not_attempted", "not_attempted"]),
        ("spec-failure", 4, 0, ["ok", "failed", "not_attempted"]),
        ("status-failure", 6, 0, ["ok", "ok", "failed"]),
    ]:
        row = runs[name]
        assert row["decision"]["action"] == "ScaleUp" and row["decision"]["to"] == 6
        assert [row["writes"][k] for k in ("prewrite", "spec", "status")] == stages
        assert row["persisted"] == replicas and row["reported"] == reported
        assert row["last_scaling_at_present"] == (stages[0] == "ok")
    assert runs["decline"]["persisted"] == 3
    assert runs["timer"]["below_target_since_present"]
    assert runs["timer"]["writes"]["timer"] == "ok"
    assert not runs["timer-failure"]["below_target_since_present"]
    assert runs["timer-failure"]["writes"]["timer"] == "failed"
    assert runs["timer-failure"]["writes"]["status"] == "not_attempted"
    assert runs["abstain"]["decision"]["reason_code"] == "no_metrics_data"
    assert runs["no-policy"]["decision"]["reason_code"] == "no_policy"
    assert runs["no-source"]["decision"]["reason_code"] == "no_metrics_source"
    with pytest.raises(FileExistsError):
        capture(root, path)

    # The original votes stay distinct despite sharing a metric type.
    sample = json.loads(path.read_bytes().splitlines()[0])
    assert [v["target"] for v in sample["votes"]] == ["10", "20"]
    assert [v["want"] for v in sample["votes"]] == [6, None]
    sample["decision"]["signals"] = {"QPS": 5}
    wrong = tmp_path / "wrong.jsonl"
    wrong.write_text(json.dumps(sample), "utf-8")
    result = inspect_trace(wrong, root)["records"][0]
    assert result["status"] == "mismatch" and result["diff"] == ["signals"]


def test_trace_ambiguous_fields(tmp_path):
    raw = Path("tests/fixtures/boundary.jsonl").read_text("utf-8").strip()
    path = tmp_path / "bad.jsonl"
    path.write_text(
        "\n".join(
            [
                raw.replace('"decision":{', '"decision":{"to":1,'),
                raw.replace('"decision":{', '"decision":{"signals":{"QPS":true},'),
                raw.replace('"v":1', '"v":1,"dropped":true'),
                raw.replace('"v":1', '"v":1,"dropped":-2'),
                raw.replace('"v":1', '"v":1,"extra":NaN'),
            ]
        ),
        "utf-8",
    )
    result = inspect_trace(path)
    assert [issue["reason"] for issue in result["issues"]] == [
        "duplicate JSON field: to",
        "invalid decision.signals",
        "invalid dropped count",
        "invalid dropped count",
        "invalid JSON constant: NaN",
    ]
    assert all(row["status"] == "incomplete" for row in result["records"])
