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
from replay.report_check import load_report
from replay.studies import PUBLISHED

DEV = PUBLISHED["dev"][1]
POLICY = PUBLISHED["policy"][1]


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
