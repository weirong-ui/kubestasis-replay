import json
from dataclasses import replace

import pytest

from replay import runners
from replay.grading import grade
from replay.provenance import compact
from replay.runners import Config, batch


def test_resume_retains_failed_attempts_without_reissuing_requests(tmp_path, cases, monkeypatch):
    cfg = Config("recorded", ranker="bm25", structured=True)
    old = tmp_path / "old.jsonl"
    path = tmp_path / "new.jsonl"
    calls = []
    real = runners.attempt

    def timeout(view, method, config):
        calls.append((view["id"], method))

        def ask(*args):
            raise TimeoutError

        return real(view, method, config, ask)

    monkeypatch.setattr(runners, "attempt", timeout)
    batch(old, cases.values(), cfg, repeats=3)
    lines = old.read_bytes().splitlines()[:101]
    # v0.2 originally did not write the optional field_refs flag.
    prefix = b"".join(line.replace(b',"field_refs":false', b"") + b"\r\n" for line in lines)
    old.write_bytes(prefix)
    calls.clear()
    assert batch(path, cases.values(), cfg, 3, old) == {"records": 162, "resumed": 101}
    assert len(calls) == 61 and calls[0] == ("P04", "tools")
    assert old.read_bytes() == prefix and path.read_bytes().startswith(prefix)
    assert grade(path, tmp_path / "report") == {"timeout": 162}
    assert "2/tools/P04 | timeout" in (tmp_path / "report/report.md").read_text("utf-8")
    assert old.read_bytes() == prefix
    with pytest.raises(FileExistsError):
        batch(old, cases.values(), cfg, 3, old)
    with pytest.raises(ValueError, match="unfinished"):
        batch(tmp_path / "extra", cases.values(), cfg, 3, path)
    assert len(calls) == 61


def test_resume_rejects_inconsistent_prefix_before_output(tmp_path, cases):
    src, dest = tmp_path / "partial", tmp_path / "rest"
    cfg = Config(structured=True)
    batch(src, cases.values(), cfg)
    a, b, c = (json.loads(line) for line in src.read_bytes().splitlines()[:3])
    for lines in (
        [],
        [b],
        [a, a],
        [a, c],
        [dict(a, repeat=True)],
        [dict(a, method="tools")],
        [dict(a, manifest="other")],
        [dict(a, protocol="old")],
        [dict(a, prompt_sha256="changed")],
        [dict(a, observed_refs=["metrics:71"])],
        [dict(a, config=dict(a["config"], ranker="bm25"))],
    ):
        src.write_text("\n".join(map(compact, lines)), "utf-8")
        with pytest.raises(ValueError):
            batch(dest, cases.values(), cfg, resume_from=src)
        assert not dest.exists()
    src.write_text(compact(a) + '\n{"case":', "utf-8")
    with pytest.raises(ValueError):
        batch(dest, cases.values(), cfg, resume_from=src)
    assert not dest.exists()
    src.write_text(compact(a), "utf-8")
    for other in (replace(cfg, model="new"), replace(cfg, field_refs=True)):
        with pytest.raises(ValueError, match="configuration"):
            batch(dest, cases.values(), other, resume_from=src)
    assert not dest.exists()
    batch(dest, cases.values(), cfg, resume_from=src)
    assert grade(dest, tmp_path / "report") == {"unrun": 54}
