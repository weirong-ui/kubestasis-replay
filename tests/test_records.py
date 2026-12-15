import json
from pathlib import Path

import pytest

from replay.audit import load_archive
from replay.grading import grade
from replay.ingest import digest
from replay.records import read_batch
from replay.review import create_packets
from replay.runners import Config, batch


@pytest.mark.parametrize(("suite", "count"), [("policy", 10), ("history", 8), ("dev", 18)])
def test_suites_and_partial_rounds(tmp_path, cases, suite, count):
    src = tmp_path / "data.jsonl"
    out = tmp_path / "scores"
    cfg = Config(structured=True, field_refs=True)
    batch(src, cases.values(), cfg, 3, suite=suite)
    assert grade(src, out) == {"unrun": count * 9}
    report = (out / "report.md").read_text("utf-8")
    assert f"题组 {suite} 共 {count} 道" in report
    assert "策略题引用字段约束 开启" in report
    log = read_batch(src, complete=True)
    assert len(log.items) == count * 9 and log.sha256 == digest(src)
    assert log.rounds == [1, 2, 3] and len(log.views) == count
    lines = src.read_bytes().splitlines()
    src.write_bytes(b"\n".join(lines[: count * 3]))
    assert len(load_archive(src)[1]) == count
    with pytest.raises(ValueError, match="incomplete batch"):
        grade(src, tmp_path / "partial")
    with pytest.raises(ValueError, match="unexpected resume"):
        batch(
            tmp_path / "wrong",
            cases.values(),
            cfg,
            3,
            src,
            "history" if suite == "policy" else "policy",
        )
    dest = tmp_path / "continued"
    batch(dest, cases.values(), cfg, 3, src, suite)
    assert len(read_batch(dest, complete=True).items) == count * 9


def test_legacy_plan_and_mixed_logs(tmp_path, cases):
    src = tmp_path / "old.jsonl"
    batch(src, cases.values(), Config())
    rows = [json.loads(line) for line in src.read_bytes().splitlines()]
    for row in rows:
        del row["suite"], row["planned_repeats"], row["config"]["field_refs"]

    def write():
        src.write_bytes(b"\r\n".join(json.dumps(row).encode() for row in rows))

    write()
    assert grade(src, tmp_path / "legacy") == {"unrun": 54}
    rows[1].update(suite="history", planned_repeats=1)
    write()
    for reader in [read_batch, load_archive, lambda p: create_packets(p, tmp_path / "packets")]:
        with pytest.raises(ValueError, match="mixed batch plans"):
            reader(src)
    src.write_bytes(src.read_bytes().replace(b'"case":', b'"case":"extra","case":', 1))
    with pytest.raises(ValueError, match="duplicate key"):
        read_batch(src)


def test_snapshot_digest_is_tied_to_the_bytes_read(monkeypatch, tmp_path, cases):
    src = tmp_path / "data"
    batch(src, cases.values(), Config())
    original = digest(src)
    read = Path.read_bytes

    def change_after_read(self):
        data = read(self)
        if self == src:
            self.write_bytes(data + b"\n")
        return data

    monkeypatch.setattr(Path, "read_bytes", change_after_read)
    assert grade(src, tmp_path) == {"unrun": 54}
    assert original in (tmp_path / "report.md").read_text("utf-8")


@pytest.mark.parametrize(
    "kwargs",
    [
        {"structured": "false"},
        {"max_input": True},
        {"timeout": False},
        {"model": 42},
        {"input_usd": True, "output_usd": 5},
    ],
)
def test_reject_invalid_config(kwargs):
    with pytest.raises(ValueError):
        Config(**kwargs)
