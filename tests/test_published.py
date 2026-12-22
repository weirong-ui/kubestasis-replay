"""Regression checks for the published Qwen3 experiment, without the model or logs."""

import asyncio
import json
from collections import Counter
from pathlib import Path
from shutil import copytree

import httpx
import pytest

from replay.api import create_app
from replay.comparison import compare_fields
from replay.ingest import read
from replay.report_check import check_report, load_report
from replay.studies import PUBLISHED

DEV = PUBLISHED["dev"][1]
POLICY = PUBLISHED["policy"][1]
ASSISTED = Path("reports/ai-assisted-review")


@pytest.mark.parametrize(("name", "baseline"), [("dev", DEV), ("fields", POLICY)])
def test_ai_assisted_review_preserves_original_attempts(name, baseline):
    folder = ASSISTED / name
    summary = read(ASSISTED / "summary.json")[name]
    before, original = load_report(baseline)
    after, reviewed = load_report(folder)
    assert after["review_source"] == "ai-assisted"
    assert before["batch_sha256"] == after["batch_sha256"] == summary["batch_sha256"]
    assert before["config"] == after["config"]
    assert original.keys() == reviewed.keys()
    assert check_report(folder) == summary["report_check"]

    # In these two batches, public prompt/response pairs reproduce the private group counts.
    units = {}
    reviewed_ids = set()
    for key, row in reviewed.items():
        first = original[key]
        assert first | {k: row[k] for k in ("grade", "supported", "review_pass")} == row
        if first["status"] != "ok":
            assert first == row
            continue
        reviewed_ids.add(key)
        assert row["review_pass"] is False
        signature = row["case"], row["prompt_sha256"], row["response_sha256"]
        result = row["claims"], row["supported"]
        assert units.setdefault(signature, result) == result
    assert len(units) == summary["unit_count"] == summary["merge"]["resolved"]
    assert summary["merge"]["pending"] == summary["units_passed"] == 0
    assert len(reviewed_ids) == summary["attempts_reviewed"] == after["review_count"]
    for index, field in enumerate(("claims", "supported")):
        assert sum(u[index] for u in units.values()) == summary[f"unit_{field}"]
        total = sum(reviewed[k][field] for k in reviewed_ids)
        assert total == summary[f"reviewed_attempt_{field}"]

    if name == "fields":
        ruling = read(folder / "adjudications.json")["1/tools/P02"]
        assert ruling["claim_support"] == [False, False, True, False, False, False]
        for n in after["rounds"]:
            row = reviewed[f"{n}/tools/P02"]
            assert row["supported"] == ruling["supported"] == 1
            assert row["review_pass"] is ruling["pass"] is False
            assert row["grade"] == "wrong_decision"
        passed = [k for k, r in original.items() if r["grade"] == "pass"]
        assert len(passed) == 27
        assert all(reviewed[k]["grade"] == "unsupported_or_incomplete" for k in passed)


def test_published_field_comparison():
    a, original = load_report(DEV)
    b, policy = load_report(POLICY)
    assert len(original) == 162 and len(policy) == 90
    assert a["review_count"] == b["review_count"] == 0
    assert Counter(r["grade"] for r in original.values()) == {
        "pending": 36,
        "invalid_json": 6,
        "timeout": 6,
        "citation": 114,
    }
    assert Counter(r["grade"] for r in policy.values()) == {
        "pending": 45,
        "pass": 27,
        "wrong_decision": 18,
    }
    changes = set()
    for key, row in policy.items():
        before = original[key]
        assert row["prompt_sha256"] == before["prompt_sha256"]
        assert row["tools"] == before["tools"] == 0
        if row["decision_match"] != before["decision_match"]:
            assert row["decision_match"] is True
            changes.add(key)
    assert changes == {f"{n}/{method}/P03" for n in (1, 2, 3) for method in ("direct", "retrieval")}
    report = compare_fields(DEV, POLICY)
    assert "程序摘要和启动参数一致" in report
    assert Path("reports/field-comparison.md").read_text("utf8") == report


@pytest.mark.parametrize("key", ["binary_sha256", "version", "args"])
def test_different_runtime_cannot_be_paired(tmp_path, key):
    folder = copytree(POLICY, tmp_path / "policy")
    path = folder / "environment.json"
    env = read(path)
    env["backend"][key] = "e" * 64
    path.write_text(json.dumps(env), "utf8")
    with pytest.raises(ValueError, match=f"backend environment.*{key}"):
        compare_fields(DEV, folder)


def test_both_published_examples_open_offline(tmp_path):
    app = create_app(db=tmp_path / "views.sqlite")

    async def check():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
        ) as client:
            for study, other, total in [("dev", "policy", 162), ("policy", "dev", 90)]:
                page = await client.get(f"/study?study={study}&record=1/direct/P03")
                assert page.status_code == 200
                assert page.text.count('class="cell ') == total
                assert 'data-current="1/direct/P03"' in page.text
                assert f'data-other="{other}"' in page.text
                answer = await client.get(f"/?case=P03&study={study}&attempt=1/direct")
                assert answer.status_code == 200
                assert "取最大值为 100（QPS）" in answer.text
                assert "生成回答" not in answer.text
            assert (await client.get("/study?study=policy&record=1/direct/D03")).status_code == 404

    asyncio.run(check())
