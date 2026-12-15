"""Evidence summaries for the frozen drill questions. Never imported by the model runner."""

import itertools
from collections import Counter, defaultdict

from .tools import counter_delta, events_near, timeline
from .views import CASES, ns, rows


def drops(series):
    return [b for a, b in itertools.pairwise(series) if int(b["replicas"]) < int(a["replicas"])]


def event_windows(view):
    """Recompute the clickable diagnostic from case rows, separate from the fixed question."""
    if view["id"] not in ("D07", "D08"):
        return []
    results = []
    data = list(rows(view))
    for trial in CASES[view["id"]].split("/"):
        down = drops([r for r in data if r["kind"] == trial + ".replicas"])
        anchors = [r["ref"] for r in down]
        failures = [r for r in data if r["kind"] == trial + ".failures"]
        queries = {
            radius: events_near(view, trial, anchors, radius) for radius in (10, 20, 30, 40, 60)
        }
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
        if failures and down:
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


def describe(view):
    cid = view["id"]
    run = CASES[cid]
    claims = []
    missing = []
    limits = []
    summary = {}

    def claim(text, *refs):
        claims.append({"text": text, "refs": list(refs)})

    data = list(rows(view))
    samples = [r for r in data if r["kind"] == "samples"]
    metrics = [r for r in data if r["kind"] == "metrics"]
    if run == "S1":
        nodes = [r for r in data if r["kind"] == "nodes"]
        start = next(r for r in nodes if r["ready"] == "Unknown")
        end = next(r for r in nodes if r["ready"] == "True" and r["line"] > start["line"])
        claim(
            f"节点在 {start['time'][11:-1]} 首次采到 Unknown，{end['time'][11:-1]} 恢复为 True。",
            start["ref"],
            end["ref"],
        )
        held = timeline(view, kinds=["samples"]).get("rows", [])
        holders = Counter(r["holder_pod"] for r in held)
        pod = start["manager_pods"]
        if held and set(holders) == {pod}:
            claim(
                f"{len(held)} 条 Lease 采样均指向 {pod.split('-')[-1]}。",
                f"{held[0]['ref']}-{held[-1]['line']}",
            )
        change = counter_delta(view, pod, "decisions_total", max_gap_s=10)
        if change["status"] == "ok":
            a, b = change["first"], change["last"]
            claim(
                f"原 Leader 的决策计数从 {a['decisions_total']} 增至 {b['decisions_total']}，两次采样之间增加 {change['delta']} 次。",
                a["ref"],
                b["ref"],
            )
            summary = {"决策增量": f"+{change['delta']}", "计数采样": change["count"]}
        else:
            missing.append(
                "缺少可比较的逐 Pod 决策计数或逐轮决策记录。无法确认原 Leader 是否继续决策。"
            )
        summary["租约采样"] = len(held)
        summary["窗口时长"] = f"{(ns(end['time']) - ns(start['time'])) / 1e9:g} s"
        limits.append(
            "租约采样不能逐次验证续约或证明连续运行。决策包含无动作分支，不能推断扩容或成功写入次数。"
        )
    elif run == "S3b":
        first = samples[0]
        new = next(r for r in samples if r["holder_pod"] != first["holder_pod"])
        claim(
            f"Lease 持有者从 {first['holder_pod'].split('-')[-1]} 切换为 {new['holder_pod'].split('-')[-1]}。",
            first["ref"],
            new["ref"],
        )
        if "injection" in view["evidence"]:
            inj = next(r for r in data if r["kind"] == "injection")
            elapsed = (ns(new["time"]) - ns(inj["time"])) / 1e9
            summary["记录间隔"] = f"{elapsed:g} s"
            claim(
                f"按时间戳相差 {elapsed:g} 秒，约 {round(elapsed)} 秒。注入记录只有秒级精度。",
                inj["ref"],
                new["ref"],
            )
        else:
            missing.append("缺少两个进程逐次执行的起止时间，无法排除瞬时重叠。")
        limits.append("采样无法确定实际切换瞬间、保证接管时长或证明脑裂。")
    elif run == "HA":
        peaks = defaultdict(int)
        for r in metrics:
            peaks[r["pod"]] = max(peaks[r["pod"]], int(r["scaleup_total"]))
        count = len({r["time"] for r in metrics})
        peak = max(int(r["replicas"]) for r in samples)
        summary = {
            "副本采样": len(samples),
            "指标时刻": count,
            "计数峰值之和": sum(peaks.values()),
            "spec 峰值": peak,
        }
        claim(
            f"{len(samples)} 个副本采样点，spec 峰值为 {peak}。",
            f"{samples[0]['ref']}-{samples[-1]['line']}",
        )
        parts = " + ".join(map(str, sorted(peaks.values(), reverse=True)))
        claim(
            f"{len(metrics)} 条 Pod 记录覆盖 {count} 个时刻。各 Pod 扩容计数峰值之和为 {parts} = {sum(peaks.values())}。",
            f"{metrics[0]['ref']}-{metrics[-1]['line']}",
        )
        if cid == "D06":
            missing.append("需逐笔关联决策与 API 写入回执，才能核实每次写入。")
        limits.append("累计决策与 spec 快照均不能证明每次写入成功。")
    elif run in ("P2", "P1/P3"):
        for trial in run.split("/"):
            series = [r for r in data if r["kind"] == trial + ".replicas"]
            down = drops(series)
            anchors = [r["ref"] for r in down]
            events = events_near(view, trial, anchors)["events"]
            failures = [r for r in data if r["kind"] == trial + ".failures"]
            summary[trial + " 缩容点"] = len(down)
            summary[trial + " 邻近失败"] = len(events)
            times = "、".join(r["ts"] for r in down)
            claim(
                f"{trial} 有 {len(down)} 个缩容采样点，分别在 {times} 秒。",
                *[r["ref"] for r in series],
            )
            refs = [r["ref"] for r in events] or [f"{failures[0]['ref']}-{failures[-1]['line']}"]
            claim(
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
                claim(
                    f"事件在 {event['t']:.3f} 秒，" + "，".join(relations) + "。",
                    *offsets,
                    event["ref"],
                )
        if cid == "D07":
            missing.append("缺少请求链路和可对照的运行记录，无法确认失败原因。")
        limits.append("时间邻近无法确定因果，窗口内无失败也不能推及其他批次。")
    else:
        raise ValueError("policy questions require Go replay")
    return {
        "case": cid,
        "verdict": "insufficient" if missing else "answer",
        "claims": claims,
        "missing": missing,
        "limits": limits,
        "summary": summary,
    }
