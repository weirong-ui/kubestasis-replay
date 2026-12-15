"""Matched comparison of the two policy citation settings from verified public tables."""

from collections import Counter

from .ingest import read
from .report_check import load_report
from .runners import METHODS
from .tables import ratio


def _transition(pairs, predicate):
    counts = Counter((predicate(a), predicate(b)) for a, b in pairs)
    return [counts[True, True], counts[True, False], counts[False, True], counts[False, False]]


def _row(values):
    return "| " + " | ".join(map(str, values)) + " |"


def _environment_note(original, constrained):
    paths = [folder / "environment.json" for folder in (original, constrained)]
    if not all(path.is_file() for path in paths):
        return "未同时提供两份环境记录，无法核对实际后端和启动参数。"
    left, right = map(read, paths)
    for key in ("binary_sha256", "version", "args"):
        value = left["backend"].get(key)
        if not isinstance(value, str) or not value.strip() or value != right["backend"].get(key):
            raise ValueError(f"backend environment missing or different: {key}")
    return "两份环境记录中的推理后端版本、程序摘要和启动参数一致。"


def compare_fields(original, constrained):
    a, left = load_report(original)
    b, right = load_report(constrained)
    base, changed = a["config"].copy(), b["config"].copy()
    if (
        base.pop("field_refs", False)
        or not changed.pop("field_refs", False)
        or not base["model"]
        or base != changed
        or a["rounds"] != b["rounds"]
        or b["suite"] != "policy"
        or a["review_count"]
        or b["review_count"]
    ):
        raise ValueError("expected matching model runs with only field_refs changed, before review")
    if not right.keys() <= left.keys():
        raise ValueError("missing policy counterparts")
    pairs = [(left[key], r) for key, r in right.items()]
    if any(r["prompt_sha256"] != s["prompt_sha256"] for r, s in pairs):
        raise ValueError("paired prompts differ")
    n = len(pairs)
    predictions = [(r, s) for r, s in pairs if r["case"].startswith("P")]
    lines = [
        "# 策略题字段引用对照",
        "",
        f"共 {n} 对，包含 {len(predictions)} 对预测。按轮次、方法和题号配对，首轮消息摘要全部一致。只比较自动检查结果。",
        "",
        _environment_note(original, constrained),
        "",
        f"原批次 `{a['batch_sha256']}`",
        "",
        f"约束批次 `{b['batch_sha256']}`",
        "",
        "## 每种设置",
        "",
        "两组均保留超时、无效输出和引用错误。P 匹配只比较动作和整数目标，P 通过还要求判断、格式与引用通过。",
        "",
        _row(
            [
                "方法",
                "字段约束",
                "P/E 格式与引用通过",
                "引用错误",
                "无效 JSON",
                "超时",
                "工具次数",
                "P 匹配",
                "P 通过",
            ]
        ),
        _row(["---"] * 9),
    ]
    for method in (*METHODS, "合计"):
        for index, setting in enumerate(["关闭", "开启"]):
            group = [p[index] for p in pairs if method == "合计" or p[0]["method"] == method]
            pred = [r for r in group if r["case"].startswith("P")]
            count = Counter(r["status"] for r in group)
            lines.append(
                _row(
                    [
                        method,
                        setting,
                        ratio(count["ok"], len(group)),
                        count["citation"] + count["citation_not_observed"],
                        count["invalid_json"],
                        count["timeout"],
                        sum(r["tools"] for r in group),
                        ratio(sum(r["decision_match"] for r in pred), len(pred)),
                        ratio(sum(r["grade"] == "pass" for r in pred), len(pred)),
                    ]
                )
            )
    lines.extend(
        [
            "",
            "## 同题变化",
            "",
            _row(["检查项", "两边通过", "仅原批次通过", "仅约束组通过", "两边未通过"]),
            _row(["---"] * 5),
            _row(["P/E 格式与引用", *_transition(pairs, lambda r: r["status"] == "ok")]),
            _row(["P 动作与目标", *_transition(predictions, lambda r: r["decision_match"])]),
            _row(["P 自动判分", *_transition(predictions, lambda r: r["grade"] == "pass")]),
            "",
            "## 每道预测题",
            "",
            "每格为动作与目标匹配次数，左侧为原批次，右侧为字段约束组。",
            "",
            _row(["题目", *METHODS]),
            _row(["---"] * 4),
        ]
    )
    for cid in sorted({r["case"] for r, _ in predictions}):
        values = [cid]
        for method in METHODS:
            sample = [p for p in predictions if p[0]["case"] == cid and p[0]["method"] == method]
            values.append(
                " → ".join(
                    f"{sum(p[i]['decision_match'] for p in sample)}/{len(sample)}" for i in (0, 1)
                )
            )
        lines.append(_row(values))
    lines.extend(
        [
            "",
            "字段可选范围会影响后续文字生成。合法引用可能与陈述无关，推理是否完整仍需复核。重复运行同一开发题不能增加独立样本量。",
            "",
        ]
    )
    return "\n".join(lines)
