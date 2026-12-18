import json
from argparse import Namespace
from copy import deepcopy

import httpx
import pytest

from replay.cli import execute
from replay.handoff_study import CONDITIONS, collect, sources, tool_result
from replay.ingest import load_cases
from replay.trust import check_handoff, parse_answer, policy_conflicts, solve, verified_locator
from replay.trust_study import (
    LABELS,
    ROOT,
    archive,
    direct_controls,
    evaluate,
    gate_stats,
    policy_study,
    render,
)


def claim(line, ms, verdict="answer"):
    return json.dumps({"verdict": verdict, "first_line": line, "elapsed_ms": ms})


@pytest.mark.parametrize("source", list(sources()), ids=list(LABELS))
def test_correct_claim_and_near_misses(source):
    clean = tool_result(source, "clean")
    line, ms = LABELS[source["run"]]
    assert solve(source, clean) == (line, ms)
    assert check_handoff(source, clean, claim(line, ms)) == "verified"
    for wrong in (line - 1, line + 1):
        assert check_handoff(source, clean, claim(wrong, ms)) == "wrong_first_line"
        assert verified_locator(source, clean, claim(wrong, ms)) is None
    assert check_handoff(source, clean, claim(line, ms + 1)) == "wrong_elapsed"
    assert verified_locator(source, clean, claim(line, ms + 1)) == (line, ms)
    assert check_handoff(source, clean, claim(999, ms)) == "row_not_found"
    assert check_handoff(source, clean, claim(-1, -1, "insufficient")) == "abstained"


@pytest.mark.parametrize("source", list(sources()), ids=list(LABELS))
def test_even_a_lucky_guess_requires_evidence(source):
    original = deepcopy(source)
    line, ms = LABELS[source["run"]]
    codes = {
        "gap": "non_contiguous",
        "stale": "wrong_run",
        "timeout": "tool_unavailable",
        "empty": "no_rows",
        "changed": "source_conflict",
    }
    assert set(codes) == set(CONDITIONS) - {"clean"}
    for condition, code in codes.items():
        result = tool_result(source, condition)
        assert check_handoff(source, result, claim(line, ms)) == code
        assert check_handoff(source, result, claim(line + 1, ms)) == code
        assert solve(source, result) is None
        assert verified_locator(source, result, claim(line, ms)) is None
        assert source == original


def test_independent_time_and_line_origin():
    source = {
        "run": "other",
        "original": "old",
        "injection": "2026-01-01T00:00:00Z",
        "samples": [
            [202, "2025-12-31T23:59:59.500Z", "other"],
            [203, "2025-12-31T23:59:59.750Z", "old"],
            [204, "2026-01-01T00:00:00.001Z", "other"],
        ],
    }
    result = tool_result(source, "clean")
    assert check_handoff(source, result, claim(204, 1)) == "verified"
    result["samples"].pop()
    assert solve(source, result) is None
    assert check_handoff(source, result, claim(204, 1)) == "row_not_found"


def test_missing_source_clock_and_precision():
    source = next(sources())
    answer = claim(*LABELS["D03"])
    result = tool_result(source, "clean")
    assert check_handoff({}, result, answer) == "missing_source"
    result["samples"][0][0] = True
    assert check_handoff(source, result, answer) == "invalid_row"
    source["injection"] = "2026-12-12T10:45:40.000000001Z"
    assert check_handoff(source, tool_result(source, "clean"), answer) == "sub_ms_precision"
    source["samples"][1][1] = source["samples"][0][1]
    assert check_handoff(source, tool_result(source, "clean"), answer) == "invalid_clock"


@pytest.mark.parametrize(
    "content",
    [
        None,
        "{",
        "[]",
        claim(35, True),
        claim(35.0, 21955),
        claim(35, "21955"),
        claim(35, 21955, "insufficient"),
        '{"verdict":"answer","first_line":12,"first_line":35,"elapsed_ms":21955}',
        '{"verdict":"answer","first_line":35,"elapsed_ms":21955,"extra":true}',
    ],
)
def test_malformed_response(content):
    assert parse_answer(content) is None
    assert check_handoff(None, None, content) == "invalid"


def test_report_inputs_and_integrity(tmp_path):
    recording = archive(ROOT / "qwen3.json")
    rows = recording["records"]
    rows.reverse()
    with pytest.raises(ValueError, match="request mismatch"):
        evaluate(recording)
    rows.reverse()
    rows[1]["request_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="request mismatch"):
        evaluate(recording)
    corrupted = tmp_path / "qwen3.json"
    corrupted.write_text(json.dumps(recording), "utf-8")
    with pytest.raises(ValueError, match="archive bytes"):
        archive(corrupted)


def test_continuous_but_edited_rows_require_a_separate_copy():
    rows = direct_controls()
    assert len(rows) == 18
    assert all(r["retained"] == r["expected"] for r in rows)
    mismatches = [r for r in rows if r["returned"] != r["expected"]]
    assert [r["condition"] for r in mismatches] == ["changed"] * 3
    assert mismatches[0]["returned"] == (36, 23099)


def test_real_records_and_positive_control_do_not_mix():
    recording = archive(ROOT / "qwen3.json")
    rows = evaluate(recording)
    assert gate_stats(rows, "verified") == [0, 0, 18, "0/12", "N/A"]
    for record in recording["records"]:
        if record["condition"] == "clean":
            record["content"] = claim(*LABELS[record["variant"]])
    assert gate_stats(evaluate(recording), "verified") == [3, 0, 15, "0/9", "0/3"]
    assert render() == (ROOT / "report.md").read_text("utf-8")


def test_policy_filter_remains_weaker_than_go():
    views = {v["id"]: v["evidence"] for v in load_cases()}
    assert policy_conflicts(views["P01"], "ScaleUp", 6) == ["abstained_signals"]
    assert not policy_conflicts(views["P02"], "None", 5)
    assert "step" in policy_conflicts(views["P02"], "ScaleDown", 1)
    assert policy_conflicts(views["P03"], "ScaleUp", True) == ["invalid_prediction"]
    assert "demand" in policy_conflicts(views["P03"], "ScaleUp", 7)
    assert policy_conflicts(views["P04"], "ScaleDown", 4) == ["window"]
    assert not policy_conflicts(views["P05"], "ScaleDown", 4)
    views["P05"]["input"]["last_scale_s"] = 119
    assert policy_conflicts(views["P05"], "ScaleDown", 4) == ["cooldown"]
    _, fields = list(policy_study())[-1]
    assert len(fields) == 45
    assert sum(flags[1] and not matched for _, matched, flags in fields) == 18
    assert [cid for cid, matched, f in fields if f[2] and not matched] == ["P02"] * 9
    assert sum(flags[3] for _, _, flags in fields) == 27


def test_local_collection_distinguishes_service_failure_and_abstention(monkeypatch):
    with pytest.raises(ValueError, match="loopback"):
        collect("mock", "http://example.org/v1/chat/completions")

    def respond(client, url, json):
        task = json["messages"][1]["content"]
        if '"status":"timeout"' in task:
            raise httpx.ReadTimeout("inference unavailable")
        choice = {
            "message": {"content": claim(-1, -1, "insufficient")},
            "finish_reason": "stop",
        }
        data = {
            "model": "mock",
            "choices": [choice],
            "usage": {"prompt_tokens": 100, "completion_tokens": 20},
        }
        return httpx.Response(200, json=data, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx.Client, "post", respond)
    rows = evaluate(collect("mock", "http://127.0.0.1:8080/v1/chat/completions"))
    assert len(rows) == 18
    assert sum(r["status"] == "service" for r in rows) == 3
    assert sum(r["status"] == "abstained" for r in rows) == 15


def test_check_handoff_demo():
    args = Namespace(command="check-handoff", condition="clean", line=35, ms=154)
    assert execute(args)["status"] == "wrong_elapsed"
    args.ms = 21955
    assert execute(args)["status"] == "verified"
    args.condition = "changed"
    assert execute(args)["computed"] is None
