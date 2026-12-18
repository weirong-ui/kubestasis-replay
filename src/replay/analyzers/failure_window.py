"""Alignment of observed replica drops with the failure stream of the same run."""

from itertools import pairwise

from ..tools import events_near, failure_gap
from ..views import CASES, ns, rows

RADII = (10, 20, 30, 40, 60)
GAPS = {
    "missing_failures": "缺少失败事件表，无法核实失败次数。",
    "unconfirmed_empty": "失败事件表为空，缺少采集总数，无法确认零次失败。",
    "failure_count_mismatch": "失败事件条数与采集登记不符，无法核实失败次数。",
}


def trials(view):
    data = list(rows(view))
    for trial in CASES[view["id"]].split("/"):
        series = [r for r in data if r["kind"] == trial + ".replicas"]
        down = [b for a, b in pairwise(series) if int(b["replicas"]) < int(a["replicas"])]
        failures = [r for r in data if r["kind"] == trial + ".failures"]
        notice = GAPS.get(failure_gap(view["evidence"][trial]))
        if not series:
            notice = "缺少副本采样，无法定位下降点。"
        yield trial, series, down, failures, notice


def event_windows(view):
    """Recompute the clickable diagnostic separately from the fixed question."""
    results = []
    for trial, _, down, failures, notice in trials(view):
        if notice or not down:
            results.append(
                {
                    "trial": trial,
                    "notice": notice or "没有观察到副本下降点，无需检查邻近窗口。",
                    "counts": dict.fromkeys(RADII),
                    "checked": None,
                    "tracks": [],
                    "nearest": None,
                }
            )
            continue
        anchors = [r["ref"] for r in down]
        queries = {radius: events_near(view, trial, anchors, radius) for radius in RADII}
        tracks = []
        for anchor in down:
            ref = anchor["ref"]
            markers = [
                {"ref": e["ref"], "offset": e["offset_s"][ref]}
                for e in queries[60]["events"]
                if ref in e["offset_s"]
            ]
            tracks.append({"ref": ref, "second": anchor["ts"], "markers": markers})
        nearest = None
        if failures:
            offset, ref, second = min(
                (
                    (ns(e["time"]) - ns(a["time"]), e["ref"], a["ts"])
                    for a in down
                    for e in failures
                ),
                key=lambda t: abs(t[0]),
            )
            nearest = {"ref": ref, "second": second, "offset": offset / 1e9}
        results.append(
            {
                "trial": trial,
                "checked": len(failures),
                "tracks": tracks,
                "nearest": nearest,
                "counts": {
                    radius: {
                        "events": q["count"],
                        "pairs": sum(len(e["offset_s"]) for e in q["events"]),
                    }
                    for radius, q in queries.items()
                },
            }
        )
    return results


def analyze(view, report):
    for trial, series, down, failures, notice in trials(view):
        anchors = [r["ref"] for r in down]
        report.summary[trial + " 缩容点"] = len(down) if series else None
        if series:
            times = "、".join(r["ts"] for r in down)
            when = f"，分别在 {times} 秒" if times else ""
            report.claim(
                f"{trial} 有 {len(down)} 个缩容采样点{when}。",
                *[r["ref"] for r in series],
            )
        if notice:
            report.summary[trial + " 邻近失败"] = None
            report.missing.append(f"{trial} {notice}")
            continue
        if not down:
            report.summary[trial + " 邻近失败"] = 0
            report.claim(f"{trial} 无下降窗口，邻近失败计为 0 次。", *[r["ref"] for r in series])
            continue
        events = events_near(view, trial, anchors)["events"]
        report.summary[trial + " 邻近失败"] = len(events)
        refs = [r["ref"] for r in events]
        if not failures:
            refs = [f"{trial}.failures_events"]
        elif not refs:
            if failures[-1]["line"] - failures[0]["line"] + 1 == len(failures):
                refs = [f"{failures[0]['ref']}-{failures[-1]['line']}"]
            else:
                refs = [r["ref"] for r in failures]
        report.claim(
            f"检查 {len(failures)} 条失败记录，前后 30 秒的窗口合并去重后有 {len(events)} 次失败。",
            *anchors,
            *refs,
        )
        for event in events:
            offsets = event["offset_s"]
            relations = []
            for ref, offset in offsets.items():
                anchor = next(r for r in down if r["ref"] == ref)
                point = f"{anchor['ts']} 秒下降点"
                if offset == 0:
                    relations.append(f"与 {point}同时")
                else:
                    direction = "早" if offset < 0 else "晚"
                    relations.append(f"比 {point}{direction} {abs(offset):.3f} 秒")
            report.claim(
                f"事件在 {event['t']:.3f} 秒，" + "，".join(relations) + "。",
                *offsets,
                event["ref"],
            )
    if view["id"] == "D07":
        report.missing.append("缺少请求链路和可对照的运行记录，无法确认失败原因。")
    report.limits.append("时间邻近无法确定因果，窗口内无失败也不能推及其他批次。")
