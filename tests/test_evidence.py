import json
from copy import deepcopy
from pathlib import Path

import pytest

from replay.facts import describe, event_windows
from replay.grading import keys, verify_engine
from replay.ingest import get_case, import_cases, read
from replay.runners import METHODS, prepare, validate
from replay.tools import call, counter_delta, events_near, timeline
from replay.views import evidence_index, ns, project, resolve, rows, utc


def test_frozen(cases, tmp_path):
    path = tmp_path / "views.db"
    summary = import_cases(path)
    assert len(cases) == len(summary["cases"]) == 18
    assert sum(o["rows"] for o in summary["cases"].values()) == 767
    for cid, v in cases.items():
        assert v == get_case(cid, path)
    assert "reason_code" not in path.read_bytes().decode(errors="ignore")
    verify_engine(read(Path("reports/go.json"))["results"])


@pytest.mark.parametrize("cid", ["D01", "D02", "D03", "D04", "D05", "D06", "D07", "D08"])
def test_reference_support(cases, cid):
    v = cases[cid]
    result = describe(v)
    assert result["verdict"] == keys()[cid]["verdict"]
    assert validate(result, v) == "ok"
    assert bool(result["missing"]) == (cid in ("D02", "D04", "D06", "D07"))


def test_window_and_counter(cases):
    v = cases["D01"]
    held = timeline(v, kinds=["samples"])["rows"]
    assert len(held) == 53
    pod = held[0]["holder_pod"]
    assert all(r["holder_pod"] == pod for r in held)
    assert len(timeline(v, kinds=["nodes"])["rows"]) == 2
    delta = counter_delta(v, pod, "decisions_total")
    assert delta["first"]["ref"] == "metrics:49"
    assert delta["last"]["ref"] == "metrics:71"
    assert delta["delta"] == 4
    assert counter_delta(v, pod, "decisions_total", end=delta["last"]["time"])["delta"] == 3
    assert counter_delta(v, pod, "decisions_total", max_gap_s=2)["reason"] == "gap"
    assert counter_delta(v, "other", "decisions_total")["status"] == "unavailable"
    assert not resolve(evidence_index(v), "metrics:47")
    assert not resolve(evidence_index(v), "metrics:49-71")
    assert len(resolve(evidence_index(v), "samples:102-154")) == 53
    metrics = v["evidence"]["metrics"]["rows"]
    metrics[2][-1] = "2"
    assert counter_delta(v, pod, "decisions_total")["reason"] == "reset"
    metrics[2][1] = metrics[0][1]
    assert counter_delta(v, pod, "decisions_total")["reason"] == "out_of_order"
    del metrics[1:]
    assert counter_delta(v, pod, "decisions_total")["reason"] == "insufficient_samples"


def test_ha_and_telemetry(cases):
    assert describe(cases["D03"])["summary"]["记录间隔"] == "21.955 s"
    assert list(describe(cases["D05"])["summary"].values()) == [34, 13, 4, 2]
    assert list(describe(cases["D08"])["summary"].values()) == [3, 0, 3, 0]
    hit = events_near(cases["D07"], "P2", ["P2.replicas:189", "P2.replicas:192"])
    assert hit["count"] == 1
    assert hit["events"][0]["ref"] == "P2.failures:22"
    assert hit["events"][0]["offset_s"]["P2.replicas:189"] == pytest.approx(-18.013, abs=0.001)
    both = events_near(cases["D07"], "P2", ["P2.replicas:189", "P2.replicas:192"], 40)
    assert both["count"] == 1 and len(both["events"][0]["offset_s"]) == 2
    t = "2026-12-13T12:00:00.000000001Z"
    assert utc(ns(t)) == t


def test_projections_before_tools_or_index(cases):
    sentinel = "PRIVATE_SENTINEL"
    for cid, v in cases.items():
        raw = deepcopy(v)
        e = raw["evidence"]
        raw["answer"] = e["reason_code"] = sentinel
        if cid.startswith("P"):
            e["known"] = {"action": sentinel}
        if "input" in e:
            e["input"]["why"] = sentinel
            e["votes"][0]["reason"] = sentinel
        if cid == "D02":
            e["metrics"] = cases["D01"]["evidence"]["metrics"]
        if "samples" in e:
            e["samples"]["columns"].append("reason_code")
            for row in e["samples"]["rows"]:
                row.append(sentinel)
        clean = project(raw)
        assert clean == v
        for m in METHODS:
            text = json.dumps(prepare(raw, m, 16000))
            assert sentinel not in text
            if cid == "D02":
                assert "decisions_total" not in text and "metrics:" not in text
        assert sentinel not in json.dumps(evidence_index(clean))
        assert sentinel not in json.dumps(call(clean, "timeline", {}))
    assert not any(r["kind"] == "metrics" for r in rows(cases["D02"]))
    assert call(cases["D02"], "evidence", {"ids": ["metrics:49"]})["status"] == "unavailable"
    assert call(cases["D02"], "timeline", {"case": "D01"})["status"] == "invalid_arguments"
    assert call(cases["P05"], "timeline", {})["status"] == "unavailable"
    assert call(cases["E05"], "evidence", {"ids": ["reason_code"]})["status"] == "unavailable"


def test_window_explorer_respects_deduplication_and_fixed_question(cases):
    view = cases["D07"]
    before = describe(view)
    (trial,) = event_windows(view)
    assert trial["trial"] == "P2" and trial["checked"] == 22
    assert trial["counts"][10] == {"events": 0, "pairs": 0}
    assert trial["counts"][30] == {"events": 1, "pairs": 1}
    assert trial["counts"][40] == {"events": 1, "pairs": 2}
    assert trial["nearest"]["ref"] == "P2.failures:22"
    assert trial["nearest"]["offset"] == pytest.approx(-18.013386)
    assert [p["markers"][0]["ref"] for p in trial["tracks"]] == ["P2.failures:22"] * 2
    assert describe(view) == before
    assert event_windows(cases["D01"]) == []
    a, b = event_windows(cases["D08"])
    assert a["checked"] == 195 and b["checked"] == 226
    assert all(t["counts"][60] == {"events": 0, "pairs": 0} for t in (a, b))
    assert all(len(t["tracks"]) == 3 for t in (a, b))
