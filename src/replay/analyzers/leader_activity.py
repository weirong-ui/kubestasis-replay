from ..tools import counter_delta, timeline
from ..views import ns, rows


def analyze(view, report):
    nodes = [r for r in rows(view) if r["kind"] == "nodes"]
    start = next((r for r in nodes if r["ready"] == "Unknown"), None)
    if not start:
        report.missing.append("未采到节点状态为 Unknown 的起点。")
        return
    end = next((r for r in nodes if r["ready"] == "True" and r["line"] > start["line"]), None)
    if not end:
        report.missing.append("未采到节点恢复为 True 的终点。")
        return
    report.claim(
        f"节点在 {start['time'][11:-1]} 首次采到 Unknown，{end['time'][11:-1]} 恢复为 True。",
        start["ref"],
        end["ref"],
    )
    held = timeline(view, kinds=["samples"]).get("rows", [])
    holders = {r["holder_pod"] for r in held}
    pod = start["manager_pods"]
    if holders == {pod}:
        report.claim(
            f"{len(held)} 条 Lease 采样均指向 {pod.split('-')[-1]}。",
            f"{held[0]['ref']}-{held[-1]['line']}",
        )
    else:
        report.missing.append("租约采样不足或持有者发生变化，无法确认原 Leader 的身份。")
        return
    change = counter_delta(view, pod, "decisions_total", max_gap_s=10)
    if change["status"] == "ok":
        a, b = change["first"], change["last"]
        report.claim(
            f"原 Leader 的决策计数从 {a['decisions_total']} 增至 {b['decisions_total']}，两次采样之间增加 {change['delta']} 次。",
            a["ref"],
            b["ref"],
        )
        report.summary = {"决策增量": f"+{change['delta']}", "计数采样": change["count"]}
    else:
        report.missing.append(
            "缺少可比较的逐 Pod 决策计数或逐轮决策记录。无法确认原 Leader 是否继续决策。"
        )
    report.summary["租约采样"] = len(held)
    report.summary["窗口时长"] = f"{(ns(end['time']) - ns(start['time'])) / 1e9:g} s"
    report.limits.append(
        "租约采样不能逐次验证续约或证明连续运行。决策包含无动作分支，不能推断扩容或成功写入次数。"
    )
