from collections import defaultdict

from ..views import rows


def analyze(view, report):
    data = list(rows(view))
    samples = [r for r in data if r["kind"] == "samples"]
    metrics = [r for r in data if r["kind"] == "metrics"]
    if not samples or not metrics:
        report.missing.append("缺少副本或计数采样，无法对照峰值。")
        return
    peaks = defaultdict(int)
    for r in metrics:
        peaks[r["pod"]] = max(peaks[r["pod"]], int(r["scaleup_total"]))
    count = len({r["time"] for r in metrics})
    peak = max(int(r["replicas"]) for r in samples)
    report.summary = {
        "副本采样": len(samples),
        "指标时刻": count,
        "计数峰值之和": sum(peaks.values()),
        "spec 峰值": peak,
    }
    report.claim(
        f"{len(samples)} 个副本采样点，spec 峰值为 {peak}。",
        f"{samples[0]['ref']}-{samples[-1]['line']}",
    )
    parts = " + ".join(map(str, sorted(peaks.values(), reverse=True)))
    report.claim(
        f"{len(metrics)} 条 Pod 记录覆盖 {count} 个时刻。各 Pod 扩容计数峰值之和为 {parts} = {sum(peaks.values())}。",
        f"{metrics[0]['ref']}-{metrics[-1]['line']}",
    )
    if view["id"] == "D06":
        report.missing.append("需逐笔关联决策与 API 写入回执，才能核实每次写入。")
    report.limits.append("累计决策与 spec 快照均不能证明每次写入成功。")
