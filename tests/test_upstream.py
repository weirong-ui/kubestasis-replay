"""Build provenance for v1 traces and the historical Go baseline."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from replay import BASE, cli, engine, upstream
from replay.capture import capture
from replay.ingest import load_cases
from replay.upstream import INSPECT_FIX

MIXED = Path("tests/fixtures/mixed_builds.jsonl")


def test_mixed_validation_needs_no_checkout(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("offline validation must not run Git or Go")

    monkeypatch.setattr(subprocess, "run", unexpected)
    result = engine.inspect_trace(MIXED)
    assert result["issues"] == []
    assert [r["build"] for r in result["records"]] == [BASE, INSPECT_FIX]
    for row in result["records"]:
        assert row["status"] == "validated"
        assert row["replayed_build"] is None and row["decision_match"] is None
        assert row["write_sequence_valid"] is True


@pytest.mark.parametrize("bad", [None, [], INSPECT_FIX[:7], "main", "a" * 40, BASE.upper()])
def test_unverified_build_never_runs_go(tmp_path, bad):
    sample = json.loads(MIXED.read_text("utf-8").splitlines()[0])
    path = tmp_path / "unsupported.jsonl"
    path.write_text(json.dumps(dict(sample, build=bad)), "utf-8")
    result = engine.inspect_trace(path, tmp_path / "absent")
    assert result["issues"] == [{"line": 1, "reason": "version"}]
    row = result["records"][0]
    assert row["status"] == "incomplete"
    assert row["replayed_build"] is None and row["decision_match"] is None


def test_dispatch_groups_only_valid_decisions_by_build(tmp_path, monkeypatch):
    old, new = map(json.loads, MIXED.read_text("utf-8").splitlines())
    rows = [old, dict(new, v=2), new, dict(old, seq=43, evaluated=False), dict(old, seq=44)]
    path = tmp_path / "input.jsonl"
    path.write_text("\n".join(map(json.dumps, rows)), "utf-8")
    calls = []

    def run(root, batch, *, build):
        calls.append((root, build, [item["id"] for item in batch]))
        return {item["id"]: rows[int(item["id"]) - 1]["decision"] for item in batch}

    roots = {Path("old"): BASE, Path("new"): INSPECT_FIX}
    monkeypatch.setattr(upstream, "trace_checkout", lambda root: (root, roots[root]))
    monkeypatch.setattr(engine, "replay", run)
    with pytest.raises(ValueError, match="Missing --upstream for " + INSPECT_FIX):
        engine.inspect_trace(path, Path("old"))
    with pytest.raises(ValueError, match="Duplicate --upstream"):
        engine.inspect_trace(path, [Path("new"), Path("new")])
    assert calls == []
    result = engine.inspect_trace(path, [Path("new"), Path("old")])
    assert calls == [(Path("old"), BASE, ["1", "5"]), (Path("new"), INSPECT_FIX, ["3"])]
    assert result["issues"] == [{"line": 2, "reason": "version"}]
    assert [r["replayed_build"] for r in result["records"]] == [BASE, None, INSPECT_FIX, None, BASE]
    assert [r["status"] for r in result["records"]] == [
        "match",
        "incomplete",
        "match",
        "skipped",
        "match",
    ]


def test_checkout_requires_known_clean_root(tmp_path, monkeypatch):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()

    git("init", "-q")
    file = tmp_path / "go.mod"
    file.write_text("module example.com/fake\n", "utf-8")
    git("add", "go.mod")
    git("-c", "user.name=test", "-c", "user.email=test@example.org", "commit", "-qm", "test")
    with pytest.raises(ValueError, match="Unsupported upstream commit"):
        upstream.trace_checkout(tmp_path)
    build = git("rev-parse", "HEAD")
    monkeypatch.setattr(upstream, "TRACE_BUILDS", {build})
    assert upstream.trace_checkout(tmp_path) == (tmp_path.resolve(), build)
    nested = tmp_path / "nested"
    nested.mkdir()
    with pytest.raises(ValueError, match="root of an upstream checkout"):
        upstream.trace_checkout(nested)
    extra = nested / "extra.go"
    extra.write_text("package example\n", "utf-8")
    with pytest.raises(ValueError, match="clean upstream"):
        upstream.trace_checkout(tmp_path)
    extra.unlink()
    file.write_text("changed\n", "utf-8")
    with pytest.raises(ValueError, match="clean upstream"):
        upstream.trace_checkout(tmp_path)
    git("add", "go.mod")
    with pytest.raises(ValueError, match="clean upstream"):
        upstream.trace_checkout(tmp_path)


@pytest.fixture
def checkouts():
    old = os.environ.get("KUBESTASIS_SOURCE")
    new = os.environ.get("KUBESTASIS_SOURCE_0ED8C47")
    if not old or not new:
        pytest.skip("requires both KubeStasis checkouts")
    return Path(old), Path(new)


def test_historical_replay_stays_pinned(checkouts):
    old, new = checkouts
    assert engine.pinned_checkout(old) == old.resolve()
    with pytest.raises(ValueError, match=BASE):
        engine.replay(new, [])
    with pytest.raises(ValueError, match=INSPECT_FIX):
        engine.replay(old, [], build=INSPECT_FIX)
    with pytest.raises(ValueError, match="Missing --upstream for " + BASE):
        engine.inspect_trace("tests/fixtures/boundary.jsonl", new)


def test_new_decide_matches_ten_frozen_policy_cases(checkouts):
    _, new = checkouts
    archived = json.loads(Path("reports/go.json").read_text("utf-8"))
    assert archived["base"] == BASE
    batch = [
        engine.snapshot(case["id"], case["evidence"])
        for case in load_cases()
        if case["id"][0] in "PE"
    ]
    assert len(batch) == 10
    assert engine.replay(new, batch, build=INSPECT_FIX) == archived["results"]


def test_mixed_cli_uses_actual_git_heads(checkouts, monkeypatch, capsys):
    old, new = checkouts
    monkeypatch.setattr(
        sys, "argv", ["replay", "trace", str(MIXED), "--upstream", str(new), "--upstream", str(old)]
    )
    cli.main()
    result = json.loads(capsys.readouterr().out)
    assert not result["issues"]
    before, at = result["records"]
    assert before["replayed_build"] == before["build"] == BASE
    assert at["replayed_build"] == at["build"] == INSPECT_FIX
    assert before["status"] == at["status"] == "match"
    assert [before["replayed"]["to"], at["replayed"]["to"]] == [5, 4]


def test_cross_build_controller_behavior(checkouts, tmp_path):
    paths = []
    outputs = []
    for root, build in zip(checkouts, (BASE, INSPECT_FIX), strict=True):
        path = tmp_path / f"{build}.jsonl"
        runs = capture(root, path, inspect_failure=True)
        assert len(runs) == 12 and all(r["build"] == build for r in runs.values())
        assert all(json.loads(line)["build"] == build for line in path.read_bytes().splitlines())
        outputs.append(runs)
        paths.append(path)
    old, new = outputs
    before, after = old.pop("inspect-failure"), new.pop("inspect-failure")
    assert before["replay"] == "match" and before["queries"] == 2
    assert before["persisted"] == 6 and not before["returned_error"]
    assert after["replay"] == "skipped" and after["queries"] == 0
    assert after["persisted"] == 4 and after["returned_error"]
    assert after["decision"] is None and set(after["writes"].values()) == {"not_attempted"}
    assert old.keys() == new.keys()
    for scenario in old:
        assert dict(old[scenario], build=INSPECT_FIX) == new[scenario]

    mixed = tmp_path / "combined.jsonl"
    mixed.write_bytes(b"".join(path.read_bytes() for path in paths))
    result = engine.inspect_trace(mixed, checkouts)
    assert not result["issues"]
    assert [row["status"] for row in result["records"]] == (
        ["match"] * 10 + ["skipped", "match"] + ["match"] * 10 + ["skipped", "skipped"]
    )
