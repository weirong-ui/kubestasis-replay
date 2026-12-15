import os
import shutil
from pathlib import Path

import pytest

from replay.sweep import SECOND, SOURCE, align, check_sweep, read_run
from replay.views import ns, utc


def test_closed_telemetry_interval_and_signed_window_offsets():
    start = ns("2026-12-06T09:00:00Z")
    samples = [{"ts": t, "replicas": n} for t, n in [(0, 4), (30, 3), (50, 2), (1110, 1)]]
    # The first/last collected instants are each on the edge of an anchor window.
    times = [
        -1,
        0,
        40 * SECOND,
        50 * SECOND,
        80 * SECOND,
        80 * SECOND + 1,
        1080 * SECOND - 1,
        1080 * SECOND,
        1140 * SECOND,
        1140 * SECOND + 1,
    ]
    events = [{"ts": utc(start + t), "kind": "test"} for t in times]
    anchors, counts, hits = align(samples, events, start, 1140)
    assert anchors == {3: 30 * SECOND, 4: 50 * SECOND, 5: 1110 * SECOND}
    assert counts == {"warmup": 1, "inside": 8, "after": 1}
    assert [(h["line"], h["offsets"]) for h in hits] == [
        (2, {3: -30}),
        (3, {3: 10, 4: -10}),
        (4, {3: 20, 4: 0}),
        (5, {4: 30}),
        (8, {5: -30}),
        (9, {5: 30}),
    ]


def test_distinct_source_lines_at_same_timestamp_count_separately():
    stamp = "2026-12-06T09:00:00Z"
    samples = [{"ts": 0, "replicas": 3}, {"ts": 5, "replicas": 2}]
    _, _, hits = align(samples, [{"ts": stamp, "kind": "test"}] * 2, ns(stamp), 1140)
    assert [h["line"] for h in hits] == [1, 2]


@pytest.fixture
def upstream():
    if not (root := os.environ.get("KUBESTASIS_SOURCE")):
        pytest.skip("requires the pinned stabilization sweep")
    return Path(root)


def test_pinned_sweep(upstream, tmp_path):
    report = tmp_path / "sweep.md"
    assert check_sweep(upstream, report) == {
        "samples": 6412,
        "events": 4122,
        "warmup": 2639,
        "inside": 1483,
        "after": 0,
        "runs": 28,
        "anchors": 64,
        "nearby": 3,
    }
    assert report.read_bytes() == Path("reports/sweep.md").read_bytes()


def test_missing_stream_is_not_a_zero_observation(upstream, tmp_path):
    for ext in ("csv", "meta.txt"):
        shutil.copyfile(upstream / SOURCE / f"run-A2.{ext}", tmp_path / f"run-A2.{ext}")
    with pytest.raises(FileNotFoundError):
        read_run(tmp_path, "A2")
    stream = tmp_path / "run-A2.failures.jsonl"
    stream.touch()
    assert read_run(tmp_path, "A2")["events"] == 0
    stream.write_text("{}\n", "utf-8")
    with pytest.raises(ValueError, match="incomplete failure stream"):
        read_run(tmp_path, "A2")
    meta = tmp_path / "run-A2.meta.txt"
    meta.write_text(meta.read_text("utf-8").replace("arm=hpa", "arm=ks"), "utf-8")
    with pytest.raises(ValueError, match="inconsistent metadata"):
        read_run(tmp_path, "A2")
