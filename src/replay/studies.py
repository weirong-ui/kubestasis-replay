"""Build the offline study view from two shipped scorecards, never from local logs."""

from collections import Counter
from pathlib import Path
from statistics import median

from .ingest import load_cases
from .runners import METHODS, Config
from .scorecard import examples, read_scores

PUBLISHED = {
    "dev": ("全部开发题", Path("reports/qwen3-4b-dev")),
    "policy": ("策略题字段约束", Path("reports/qwen3-4b-fields")),
}
LEGEND = {
    "pass": "自动通过",
    "pending": "待复核",
    "decision": "决策或判断错误",
    "citation": "引用错误",
    "format": "输出异常",
    "timeout": "超时",
    "unrun": "未运行",
}
METHOD_NAMES = dict(zip(METHODS, ("直接阅读", "检索增强", "工具调用"), strict=True))
CASE_LABELS = {
    "D01": "节点异常与决策",
    "D02": "移除决策计数",
    "D03": "分区后的接管",
    "D04": "执行区间重叠",
    "D05": "HA 采样统计",
    "D06": "写入结果",
    "D07": "失败事件时序",
    "D08": "两轮遥测对照",
    "P01": "全弃权",
    "P02": "部分弃权",
    "P03": "多信号冲突",
    "P04": "低负载 59 秒",
    "P05": "低负载 60 秒",
    "E01": "迟滞",
    "E02": "冷却",
    "E03": "单步缩容",
    "E04": "回到下限",
    "E05": "最大副本",
}


def category(grade):
    if grade in ("wrong_verdict", "wrong_decision", "unsupported_or_incomplete"):
        return "decision"
    if grade in ("citation", "citation_not_observed"):
        return "citation"
    return grade if grade in LEGEND else "format"


def published_study(folder):
    meta, scores = read_scores(folder)
    views = {v["id"]: v for v in load_cases()}
    records = {r["id"]: r for r in scores}
    selected = examples(folder, meta, records, views)
    questions = {k: v["question"] for k, v in views.items() if any(r["case"] == k for r in scores)}
    predictions = [r for r in scores if r["case"].startswith("P") and r["grade"] != "unrun"]
    for r in scores:
        r["category"] = category(r["grade"])
        r["example"] = r["id"] in selected
    totals = Counter(r["category"] for r in scores)
    return {
        "config": Config(**meta["config"]),
        "records": records,
        "selected": selected,
        "questions": questions,
        "rounds": meta["rounds"],
        "digest": meta["batch_sha256"],
        "counts": {k: totals[k] for k in LEGEND if totals[k]},
        "matched": sum(r["decision_match"] for r in predictions),
        "predictions": len(predictions),
        "passing": sum(r["grade"] == "pass" for r in predictions),
        "median_seconds": round(median(r["latency_ms"] for r in scores) / 1000, 1),
    }
