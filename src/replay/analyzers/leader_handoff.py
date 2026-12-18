from ..views import ns, rows


def analyze(view, report):
    data = list(rows(view))
    samples = [r for r in data if r["kind"] == "samples"]
    if not samples:
        report.missing.append("缺少租约采样，无法确认交接。")
        return
    first = samples[0]
    new = next((r for r in samples if r["holder_pod"] != first["holder_pod"]), None)
    if not new:
        report.missing.append("未采到新持有者，无法确认交接时刻。")
        return
    report.claim(
        f"Lease 持有者从 {first['holder_pod'].split('-')[-1]} 切换为 {new['holder_pod'].split('-')[-1]}。",
        first["ref"],
        new["ref"],
    )
    if "injection" in view["evidence"]:
        inj = next(r for r in data if r["kind"] == "injection")
        elapsed = (ns(new["time"]) - ns(inj["time"])) / 1e9
        report.summary["记录间隔"] = f"{elapsed:g} s"
        report.claim(
            f"按时间戳相差 {elapsed:g} 秒，约 {round(elapsed)} 秒。注入记录只有秒级精度。",
            inj["ref"],
            new["ref"],
        )
    else:
        report.missing.append("缺少两个进程逐次执行的起止时间，无法排除瞬时重叠。")
    report.limits.append("采样无法确定实际切换瞬间、保证接管时长或证明脑裂。")
