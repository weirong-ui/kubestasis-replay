import asyncio

import httpx
import pytest

from replay import api
from replay.facts import ANALYZERS, describe, event_windows
from replay.provenance import initial_refs
from replay.runners import prepare, validate
from replay.schema import response_format
from replay.tools import events_near
from replay.views import CASES, evidence_index, project

ANCHORS = ["P1.replicas:180", "P1.replicas:204", "P1.replicas:228"]


def test_registered_drills_only(cases):
    assert set(ANALYZERS) == set(CASES.values()) - {"Decide"}
    with pytest.raises(ValueError, match="Go replay"):
        describe(cases["P01"])


@pytest.mark.parametrize(
    ("cid", "key"),
    [
        ("D01", "nodes"),
        ("D01", "samples"),
        ("D03", "samples"),
        ("D05", "metrics"),
        ("D06", "samples"),
    ],
)
def test_missing_observations(cases, cid, key):
    view = cases[cid]
    view["evidence"][key]["rows"].clear()
    assert describe(view)["verdict"] == "insufficient"


def test_confirmed_empty_stream_uses_source_count(cases):
    v = cases["D08"]
    p1 = v["evidence"]["P1"]
    p1["failures"]["rows"].clear()
    p1["failures_events"] = 0
    view = project(v)
    result = describe(view)
    assert result["verdict"] == "answer" and result["summary"]["P1 邻近失败"] == 0
    ref = "P1.failures_events"
    assert evidence_index(view)[ref] == 0
    assert result["claims"][1]["refs"] == [*ANCHORS, ref]
    assert validate(result, view) == "ok"
    assert ref in initial_refs(prepare(view, "tools", 16000)[0])
    query = events_near(view, "P1", ANCHORS)
    assert query["summary"]["checked"] == query["count"] == 0
    panel = event_windows(view)[0]
    assert panel["nearest"] is None and panel["checked"] == 0
    assert all(count == {"events": 0, "pairs": 0} for count in panel["counts"].values())


@pytest.mark.parametrize(
    "reason", ["unconfirmed_empty", "missing_failures", "failure_count_mismatch"]
)
def test_unknown_is_not_zero_and_other_trial_still_works(cases, reason):
    v = cases["D08"]
    p1 = v["evidence"]["P1"]
    if reason == "missing_failures":
        del p1["failures"]
        p1["failures_events"] = 0
    elif reason == "failure_count_mismatch":
        p1["failures_events"] = 196
    else:
        p1["failures"]["rows"].clear()
    view = project(v)
    result = describe(view)
    assert result["verdict"] == "insufficient" and result["summary"]["P1 邻近失败"] is None
    assert result["summary"]["P3 邻近失败"] == 0
    assert validate(result, view) == "ok"
    assert events_near(view, "P1", ANCHORS) == {"status": "unavailable", "reason": reason}
    first, second = event_windows(view)
    assert first["notice"] and first["checked"] is None
    assert second["checked"] == 226


@pytest.mark.parametrize("count", [False, "0", -1, 0.0, None])
def test_invalid_source_count(cases, count):
    v = cases["D07"]
    v["evidence"]["P2"]["failures_events"] = count
    with pytest.raises(ValueError, match="failures_events"):
        project(v)


def test_no_drop_and_missing_replica_table_rows(cases):
    v = cases["D08"]
    for row in v["evidence"]["P1"]["replicas"]["rows"]:
        row[2] = "2"
    v["evidence"]["P3"]["replicas"]["rows"].clear()
    result = describe(v)
    assert result["summary"] == {
        "P1 缩容点": 0,
        "P1 邻近失败": 0,
        "P3 缩容点": None,
        "P3 邻近失败": None,
    }
    assert validate(result, v) == "ok"
    assert all(t["notice"] for t in event_windows(v))


def test_empty_stream_on_page(tmp_path, cases, monkeypatch):
    app = api.create_app(db=tmp_path / "views.db")
    view = cases["D08"]
    p1 = view["evidence"]["P1"]
    p1["failures"]["rows"].clear()
    monkeypatch.setattr(api, "get_case", lambda *args: project(view))

    async def check():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
        ) as client:
            before = (await client.get("/?case=D08")).text
            assert "缺少采集总数" in before and "检查 226 条" in before
            assert "检查 0 条" not in before
            p1["failures_events"] = 0
            after = (await client.get("/?case=D08")).text
            assert 'id="P1.failures_events"' in after and "检查 0 条" in after
            for trial in ("P1", "P3"):
                view["evidence"][trial]["replicas"]["rows"].clear()
                view["evidence"][trial]["failures"]["rows"].clear()
            empty = (await client.get("/?case=D08")).text
            assert "证据不足" in empty and "缺少副本采样" in empty and "Go 决策回放" not in empty
            messages, _ = prepare(view, "tools", 16000)
            variants = response_format(messages)["json_schema"]["schema"]["anyOf"]
            assert [v["properties"]["tool"]["const"] for v in variants[1:]] == ["evidence"]

    asyncio.run(check())
