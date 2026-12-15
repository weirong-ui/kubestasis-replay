import asyncio
import json

import httpx
import pytest

from replay.api import create_app
from replay.audit import load_archive
from replay.ingest import KIT, digest
from replay.runners import Config, attempt


def example(view, method="tools", refs=("metrics:71", "nodes:299", "x:1")):
    content = {
        "case": view["id"],
        "verdict": "answer",
        "claims": [{"text": "引用样例 <b>text</b>", "refs": list(refs)}],
        "limits": [],
        "missing": [],
    }
    responses = [content]
    if method == "tools":
        responses.insert(0, {"tool": "timeline", "args": {"kinds": ["nodes"]}})

    def backend(*args):
        return {
            "choices": [{"message": {"content": json.dumps(responses.pop(0))}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 20},
        }

    item = attempt(view, method, Config("example", ranker="bm25"), backend)
    return dict(item, repeat=1, manifest=digest(KIT / "manifest.json"))


def save(path, *items):
    path.write_text("".join(json.dumps(x) + "\n" for x in items), "utf-8")


def test_archive_page_is_offline_and_scoped(tmp_path, cases, monkeypatch):
    path = tmp_path / "batch.jsonl"
    first = example(cases["D01"])
    second = example(cases["D01"], "direct", ["metrics:71"])
    save(path, first, second)
    with pytest.raises(ValueError, match="offline playback"):
        create_app(Config("live"), db=tmp_path / "test.db", archive=path)

    def no_inference(*args, **kwargs):
        raise AssertionError("no inference during playback")

    monkeypatch.setattr(httpx.Client, "post", no_inference)
    app = create_app(db=tmp_path / "archive.sqlite", archive=path)

    async def check():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
        ) as client:
            page = await client.get("/", params={"case": "D01", "attempt": "1/tools"})
            assert page.status_code == 200
            assert "未发送 · metrics:71" in page.text
            assert "引用不存在 · x:1" in page.text
            assert "筛选实际发送的 2 行" in page.text
            assert "引用样例 &lt;b&gt;text&lt;/b&gt;" in page.text
            assert "BM25" in page.text
            assert "生成回答" not in page.text and "request_sha256" not in page.text
            page = await client.get("/", params={"case": "D01", "attempt": "1/direct"})
            assert "格式与引用通过" in page.text and "未发送 ·" not in page.text
            assert "筛选实际发送的 69 行" in page.text
            other = await client.get("/", params={"case": "D02"})
            assert "还没有这道题" in other.text and "metrics:71" not in other.text
            assert (await client.get("/?case=D02&attempt=1/tools")).status_code == 404
            assert (await client.get("/?case=D01&attempt=2/tools")).status_code == 404

    asyncio.run(check())


def test_archive_rejects_mismatches(tmp_path, cases):
    item = example(cases["D01"])
    path = tmp_path / "batch.jsonl"
    for field, value in [
        ("manifest", "other"),
        ("observed_refs", ["metrics:71"]),
        ("status", "ok"),
        ("repeat", True),
    ]:
        save(path, {**item, field: value})
        with pytest.raises(ValueError):
            load_archive(path)
    save(path, item, item)
    with pytest.raises(ValueError, match="duplicate"):
        load_archive(path)
    save(path, item, {**item, "repeat": 2, "config": dict(item["config"], ranker="overlap")})
    with pytest.raises(ValueError, match="mixed"):
        load_archive(path)


def test_archive_handles_unrun_and_incomplete(tmp_path, cases):
    item = example(cases["D01"])
    path = tmp_path / "batch.jsonl"
    save(path, dict(item, status="timeout"))
    with pytest.raises(ValueError, match="trace_mismatch"):
        load_archive(path)
    item = attempt(cases["D01"], "tools", Config())
    save(path, dict(item, repeat=1, manifest=digest(KIT / "manifest.json")))
    _, past = load_archive(path)
    assert past["D01"]["1/tools"]["status"] == "unrun"


def test_interrupted_archive_keeps_partial_output_unverified(tmp_path, cases):
    turns = 0

    def backend(*args):
        nonlocal turns
        turns += 1
        if turns == 2:
            raise TimeoutError
        return {
            "choices": [{"message": {"content": '{"tool":"timeline","args":{"kinds":["nodes"]}}'}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 20},
        }

    item = attempt(cases["D01"], "tools", Config("example"), backend)
    assert item["status"] == "timeout" and not item["calls"][0]["delivered"]
    path = tmp_path / "interrupted.jsonl"
    save(path, dict(item, repeat=1, manifest=digest(KIT / "manifest.json")))
    _, past = load_archive(path)
    saved = past["D01"]["1/tools"]
    assert saved["status"] == "timeout" and "observed" not in saved
    assert saved["diagnostics"]["turns"] == item["turns"]
    assert saved["diagnostics"]["calls"] == item["calls"]
    app = create_app(db=tmp_path / "archive.sqlite", archive=path)

    async def check():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
        ) as client:
            page = await client.get("/?case=D01")
            section = page.text.split('<section id="archive"', 1)[1].split("</section>", 1)[0]
            assert "未完成轨迹核验" in section
            assert "查看中断前的调用记录" in section
            assert '"input_tokens": 100' in section and '"delivered": false' in section
            assert "data-delivered=" not in section and "data-ref=" not in section
            assert "格式与引用通过" not in section

    asyncio.run(check())
