import csv
import json

import pytest

from replay.facts import describe
from replay.grading import decision_match, diagnostics, grade, keys, score
from replay.runners import Config, attempt, batch, prepare, validate


def fake_response(value, inp=100, out=40):
    return {
        "choices": [
            {"message": {"content": value if isinstance(value, str) else json.dumps(value)}}
        ],
        "usage": {"prompt_tokens": inp, "completion_tokens": out},
    }


def test_projection_and_limits(cases):
    cfg = Config("test", input_usd=1, output_usd=2)
    v = cases["D02"]
    messages = []

    def model(cfg, history, remaining, timeout):
        messages.append(list(history))
        if len(messages) == 1:
            return fake_response({"tool": "evidence", "args": {"ids": ["metrics:49"]}})
        assert "unavailable" in history[-1]["content"]
        assert remaining == 1160 and timeout > 0
        return fake_response(describe(v))

    result = attempt(v, "tools", cfg, model)
    assert len(messages) == 2 and result["status"] == "citation_not_observed"
    assert result["cost_usd"] == pytest.approx(0.00036)
    assert result["input_tokens"] == 200
    assert result["calls"][0]["status"] == "unavailable"
    assert "decisions_total" not in str(messages)

    def loop(*args):
        return fake_response({"tool": "evidence", "args": {"ids": ["nodes:299"]}})

    assert attempt(v, "direct", cfg, loop)["status"] == "tool_budget"
    too_many = attempt(v, "tools", cfg, loop)
    assert too_many["status"] == "tool_budget" and len(too_many["calls"]) == 4
    with pytest.raises(ValueError, match="loopback"):
        Config("test", "https://example.com/api")


@pytest.mark.parametrize(
    ("content", "status"),
    [
        ("no", "invalid_json"),
        ({}, "schema"),
        ("null", "schema"),
        (
            {
                "case": "D01",
                "verdict": "answer",
                "claims": [{"text": "x", "refs": ["metrics:47"]}],
                "missing": [],
                "limits": [],
            },
            "citation",
        ),
    ],
)
def test_invalid_replies(cases, content, status):
    v = cases["D01"]
    cfg = Config("test")
    assert attempt(v, "direct", cfg, lambda *a: fake_response(content))["status"] == status


def test_failure_and_prompt_limits(cases):
    cfg = Config("test")

    def timeout(*args):
        raise TimeoutError

    assert attempt(cases["P01"], "tools", cfg, timeout)["status"] == "timeout"
    assert (
        attempt(cases["P01"], "direct", cfg, lambda *a: fake_response({}, out=1201))["status"]
        == "budget"
    )
    assert (
        attempt(cases["P01"], "direct", cfg, lambda *a: fake_response({}, inp=16001))["status"]
        == "budget"
    )
    _, removed = prepare(cases["D08"], "direct", 16000)
    assert removed > 0
    msgs, _ = prepare(cases["D08"], "retrieval", 16000)
    assert len(json.loads(msgs[-1]["content"])["evidence"]) == 6
    for cid in ("P04", "E02"):
        initial = prepare(cases[cid], "retrieval", 16000)[0][-1]["content"]
        assert "votes[0]" in initial and "window_s" in initial
        assert ("known" in initial) == cid.startswith("E")


def test_reviews(cases):
    v = cases["D01"]
    key = keys()["D01"]
    item = attempt(v, "direct", Config("test"), lambda *_: fake_response(describe(v)))
    assert score(item, v, key, None) == ("pending", None)
    assert score(item, v, key, {"pass": True, "supported": 3}) == ("pass", 3)
    assert score(item, v, key, {"pass": True, "supported": 2})[0] == "unsupported_or_incomplete"
    p = {
        "case": "P04",
        "verdict": "answer",
        "claims": [{"text": "x", "refs": ["input.below_s"]}],
        "action": "None",
        "to": 5,
        "limits": [],
        "missing": [],
    }
    assert validate(p, cases["P04"]) == "ok"
    p["to"] = 4
    assert (
        score(
            attempt(cases["P04"], "direct", Config("test"), lambda *_: fake_response(p)),
            cases["P04"],
            keys()["P04"],
            None,
        )[0]
        == "wrong_decision"
    )


def test_full_preflight(tmp_path, cases):
    file = tmp_path / "attempts.jsonl"
    batch(file, cases.values(), Config())
    assert grade(file, tmp_path) == {"unrun": 54}
    with pytest.raises(FileExistsError):
        batch(file, cases.values(), Config())
    assert len(file.read_text("utf-8").splitlines()) == 54
    assert "N/A" in (tmp_path / "report.md").read_text("utf-8")
    with (tmp_path / "scores.csv").open(encoding="utf-8-sig") as f:
        assert all(not row["response_sha256"] for row in csv.DictReader(f))
    with file.open("a", encoding="utf-8") as f:
        f.write(file.read_text("utf-8").splitlines()[0] + "\n")
    with pytest.raises(ValueError, match="invalid batch"):
        grade(file, tmp_path)


def test_full_batch_with_stub(monkeypatch, tmp_path, cases):
    from replay import runners

    def fake(cfg, msgs, *args):
        cid = json.loads(msgs[1]["content"])["id"]
        if cid.startswith("D"):
            return fake_response(describe(cases[cid]))
        return fake_response("{}")

    real = attempt
    monkeypatch.setattr(runners, "attempt", lambda v, m, c: real(v, m, c, fake))
    path = tmp_path / "stub.jsonl"
    batch(path, cases.values(), Config("stub"), repeats=3)
    assert grade(path, tmp_path) == {"pending": 30, "citation_not_observed": 42, "schema": 90}
    report = (tmp_path / "report.md").read_text("utf-8")
    assert "汇总" in report and "待审" in report
    assert "原文完全相同的比例为 39/39 (100.0%)" in report
    assert "| 3 | 18 | 18 | 0 | 0 | 0 | 0 | 0 | 0 |" in report


def test_tool_and_response_diagnostics(cases):
    def repeated(*args):
        return fake_response({"tool": "evidence", "args": {"ids": ["metrics:49"]}})

    item = attempt(cases["D02"], "tools", Config("test"), repeated)
    row = diagnostics(item)
    assert row["turns"] == 5 and row["delivered_calls"] == 4
    assert row["unavailable_calls"] == 1 and row["duplicate_calls"] == 3
    assert len(row["response_sha256"]) == 64
    item["turns"][0]["content"] += " "
    assert row["response_sha256"] != diagnostics(item)["response_sha256"]
    assert diagnostics(dict(item, status="timeout"))["response_sha256"] is None
    assert "metrics:49" not in str(row)


def test_prediction_diagnostic_keeps_citation_failure(monkeypatch, tmp_path, cases):
    from replay import runners

    answer = {
        "case": "P04",
        "action": "None",
        "to": 5,
        "verdict": "answer",
        "claims": [{"text": "保持 5", "refs": ["input:current"]}],
        "missing": [],
        "limits": [],
    }
    key = keys()["P04"]
    assert decision_match(answer, key)
    assert not decision_match(dict(answer, to=5.0), key)
    assert not decision_match(dict(answer, case="P05"), key)
    assert not decision_match(dict(answer, action="ScaleDown"), key)
    assert not decision_match(dict(answer, to=True), dict(key, to=1))
    assert not decision_match(None, key)

    def fake(cfg, messages, *_):
        cid = json.loads(messages[1]["content"])["id"]
        return fake_response(answer if cid == "P04" else {})

    monkeypatch.setattr(runners, "attempt", lambda v, m, c: attempt(v, m, c, fake))
    path = tmp_path / "predictions.jsonl"
    batch(path, cases.values(), Config("local"))
    assert grade(path, tmp_path) == {"citation": 3, "schema": 51}
    with (tmp_path / "scores.csv").open(encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        if r["case"] == "P04":
            assert r["decision_match"] == "True" and r["grade"] == "citation"
        else:
            assert r["decision_match"] == ("False" if r["case"].startswith("P") else "")
    assert "1/5 (20.0%) | 0/5 (0.0%)" in (tmp_path / "report.md").read_text("utf-8")
