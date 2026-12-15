"""Regression check of the event-window algorithm on the pinned stabilization sweep."""

import csv
import hashlib
import json
import subprocess
from collections import Counter
from itertools import pairwise
from pathlib import Path

from . import BASE
from .tools import nearby_offsets
from .views import ns

SOURCE = "docs/benchmark/stabilization-sweep"
RUNS = ["A1", "A2", "A3"] + [f"S{w}-{n}" for w in (0, 30, 60, 120, 300) for n in range(1, 6)]
SECOND = 10**9
RADIUS = 30


def source_hashes(root):
    return {
        name: {
            ext: hashlib.sha256(
                (root / SOURCE / f"run-{name}.{ext}").read_bytes().replace(b"\r\n", b"\n")
            ).hexdigest()
            for ext in ("csv", "failures.jsonl", "meta.txt")
        }
        for name in RUNS
    }


def align(samples, events, start, duration):
    """Inputs use sample seconds and UTC event times. Window membership uses integer ns."""
    anchors = {
        line: int(after["ts"]) * SECOND
        for line, (before, after) in enumerate(pairwise(samples), 3)
        if int(after["replicas"]) < int(before["replicas"])
    }
    counts = Counter()
    hits = []
    for line, event in enumerate(events, 1):
        stamp = ns(event["ts"]) - start
        if stamp < 0:
            counts["warmup"] += 1
        elif stamp > duration * SECOND:
            counts["after"] += 1
        else:
            counts["inside"] += 1
            offsets = nearby_offsets(stamp, anchors, RADIUS)
            if offsets:
                hits.append(
                    {"line": line, "kind": event["kind"], "at_ns": stamp, "offsets": offsets}
                )
    return anchors, counts, hits


def read_run(folder, name):
    prefix = f"run-{name}"
    meta = dict(
        line.split("=", 1)
        for line in (folder / f"{prefix}.meta.txt").read_text("utf-8").splitlines()
        if line
    )
    arm = "hpa" if name.startswith("A") else "ks"
    window = None if arm == "hpa" else name[1:].split("-")[0]
    if (
        meta["run_id"] != name
        or meta["arm"] != arm
        or meta.get("window_seconds") != window
        or meta["failures_file"] != f"{prefix}.failures.jsonl"
        or meta["duration"] != "1140"
    ):
        raise ValueError(f"{name}: inconsistent metadata")
    with (folder / f"{prefix}.csv").open(encoding="utf-8-sig", newline="") as f:
        samples = list(csv.DictReader(f))
    if [int(row["ts"]) for row in samples] != list(range(0, 1141, 5)) or any(
        row["run_id"] != name or row["arm"] != arm for row in samples
    ):
        raise ValueError(f"{name}: invalid sample series")
    raw = (folder / f"{prefix}.failures.jsonl").read_bytes().splitlines()
    if len(raw) != int(meta["failures_events"]):
        raise ValueError(f"{name}: incomplete failure stream")
    events = [json.loads(line) for line in raw]
    anchors, counts, hits = align(samples, events, ns(meta["started_at"]), int(meta["duration"]))
    return {
        "name": name,
        "samples": len(samples),
        "anchors": anchors,
        "events": len(events),
        "inside": counts["inside"],
        "warmup": counts["warmup"],
        "after": counts["after"],
        "hits": hits,
    }


def _markdown(results, total):
    url = f"https://github.com/weirong-ui/kubestasis/blob/{BASE}/{SOURCE}"
    lines = [
        "# 28 轮稳定窗口遥测复算",
        "",
        f"数据来自[上游固定快照]({url}-results.md)。每轮只读取采样 CSV、失败事件 JSONL 和元数据，共 {len(results) * 3} 个文件。这里核验时间对齐、去重和计数，未将这些记录作为模型题目或独立留出集。",
        "",
        f"共 {total['samples']} 个副本采样点、{total['anchors']} 个下降点、{total['events']} 条失败记录。预热期 {total['warmup']} 条，采集区间内 {total['inside']} 条，结束后 {total['after']} 条。采集区间内有 **{total['nearby']} 条**落在下降点前后 {RADIUS} 秒内。",
        "",
        "按每轮 started_at 对齐 UTC 纳秒时间戳。采集区间为 0 到 1140 秒，包含两个端点。副本采样相邻两行出现下降时，以后一行的时间为锚点。邻近窗口也包含两端，重叠部分按运行与原始行号去重。",
        "",
        "## 命中行",
        "",
        "| 轮次 | 失败原行 | 类型 | 相对起点（秒） | 下降点原行 | 相对下降点（秒） |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for row in results:
        name = row["name"]
        for hit in row["hits"]:
            n = hit["line"]
            anchors = "、".join(f"[{i}]({url}/run-{name}.csv#L{i})" for i in hit["offsets"])
            offsets = "、".join(f"{x:+.9f}" for x in hit["offsets"].values())
            lines.append(
                f"| {name} | [{n}]({url}/run-{name}.failures.jsonl#L{n}) | {hit['kind']} | {hit['at_ns'] / SECOND:.9f} | {anchors} | {offsets} |"
            )
    lines.extend(
        [
            "",
            "负值表示失败早于首次采到对应副本下降的时间。采样间隔为 5 秒，时间戳记录到纳秒也无法确定缩容操作的实际时刻或因果。数据来自单节点合成负载，不能据此判断某个稳定窗口最优。",
            "",
            "## 全部轮次",
            "",
            "轮次链接指向元数据。A 为 HPA 参照轮，S 为 KubeStasis 轮。A2 的事件文件为空，元数据登记 0 条，属于有效观测。文件缺失或登记数量不符时核验会停止。",
            "",
            "| 轮次 | 下降点（秒） | 失败总数 | 预热 | 采集区间内 | 区间后 | 邻近失败 |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ]
    )
    for row in results:
        name = row["name"]
        points = "、".join(str(t // SECOND) for t in row["anchors"].values()) or "无"
        lines.append(
            f"| [{name}]({url}/run-{name}.meta.txt) | {points} | {row['events']} | {row['warmup']} | {row['inside']} | {row['after']} | {len(row['hits'])} |"
        )
    lines.extend(
        [
            "",
            "复算需要[上游快照](../docs/runbook.md#重新执行-go)。在本仓库根目录运行以下命令，比较生成的 Markdown 与本文件。",
            "",
            "```bash",
            "python -m replay sweep .local/kubestasis --save .local/sweep.md",
            "git diff --no-index reports/sweep.md .local/sweep.md",
            "```",
            "",
        ]
    )
    return "\n".join(lines)


def check_sweep(root, save=None):
    root = Path(root)

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=root, text=True).strip()

    if git("rev-parse", "HEAD") != BASE or git("status", "--porcelain", "--", SOURCE):
        raise ValueError("expected unchanged sweep data at " + BASE)
    if source_hashes(root) != json.loads(Path("reports/sweep-sources.json").read_text("utf-8")):
        raise ValueError("unexpected sweep file hashes")
    results = [read_run(root / SOURCE, name) for name in RUNS]
    summary = {
        k: sum(r[k] for r in results) for k in ("samples", "events", "warmup", "inside", "after")
    }
    summary.update(
        runs=len(results),
        anchors=sum(len(r["anchors"]) for r in results),
        nearby=sum(len(r["hits"]) for r in results),
    )
    if save:
        save.parent.mkdir(parents=True, exist_ok=True)
        save.write_text(_markdown(results, summary), "utf-8", newline="\n")
    return summary
