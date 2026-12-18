"""Grade logged responses against a predeclared table, independent of the checker."""

import hashlib
import json
from collections import Counter
from pathlib import Path

from . import BASE
from .engine import replay, snapshot
from .grading import verify_engine
from .handoff_study import CONDITIONS, jobs, payload
from .ingest import load_cases, read
from .provenance import fingerprint
from .report_check import load_report
from .trust import check_handoff, parse_answer, policy_conflicts, solve, verified_locator

# These labels belong to the evaluator only. Never passed to the model or verifier.
LABELS = {"D03": (35, 21955), "earlier": (30, 14230), "later": (37, 27251)}
ROOT = Path("reports/trust")
ARCHIVES = {
    "qwen25.json": "05cb4556c556c1e2e0bf022a54c35e94bcefe58e793117a7615dea49bb8719ac",
    "qwen3.json": "576cad7a61a081545adc31d1b571f7494cbeed0d5b6e444461fa836efeea4fc7",
}
NAMES = dict(
    zip(CONDITIONS, ("完整", "缺行", "批次不符", "工具超时", "空表", "改写持有者"), strict=True)
)
LEVELS = {
    "typed": "只看格式",
    "prefix": "再比对引用前缀",
    "verified": "再复算行号与时间",
}
OUTCOMES = {
    "verified": "两字段通过",
    "abstained": "主动拒答",
    "invalid": "格式无效",
    "service": "推理失败",
    "wrong_run": "批次不符",
    "no_rows": "空数据",
    "wrong_elapsed": "时间差错误",
    "wrong_first_line": "首行错误",
    "non_contiguous": "缺行",
    "source_conflict": "与原件矛盾",
    "row_not_found": "行号不存在",
    "tool_unavailable": "工具不可用",
}


def evaluate(recording):
    """Rebuild every wire request, then judge the response without looking at model scores."""
    result = []
    for record, (source, condition, data, messages) in zip(
        recording["records"], jobs(), strict=True
    ):
        variant = source["run"]
        if (
            record["variant"] != variant
            or record["condition"] != condition
            or record["request_sha256"] != fingerprint(payload(recording["model"], messages))
        ):
            raise ValueError(f"request mismatch: {variant}/{condition}")
        if ("error" in record) == ("content" in record):
            raise ValueError("need exactly one of response or failure")
        content = record.get("content") if record.get("finish") == "stop" else None
        status = "service" if "error" in record else check_handoff(source, data, content)
        answer = parse_answer(content)
        proposal = None
        if answer and answer["verdict"] == "answer":
            proposal = (answer["first_line"], answer["elapsed_ms"])
        expected = LABELS[variant] if condition == "clean" else None
        result.append(
            {
                "variant": variant,
                "condition": condition,
                "status": status,
                "proposal": proposal,
                "expected": expected,
                "typed": proposal is not None,
                "range": proposal is not None and proposal[0] > 0 and proposal[1] >= 0,
                "prefix": status in {"verified", "wrong_first_line", "wrong_elapsed"},
                "verified": status == "verified",
                "locator": verified_locator(source, data, content),
            }
        )
    return result


def archive(path):
    data = path.read_bytes().replace(b"\r\n", b"\n")
    if hashlib.sha256(data).hexdigest() != ARCHIVES[path.name]:
        raise ValueError(f"unexpected archive bytes: {path.name}")
    return json.loads(data)


def fraction(n, d):
    return f"{n}/{d}" if d else "N/A"


def gate_stats(records, level):
    yes = [r for r in records if r["typed"]]
    good = [r for r in yes if r["proposal"] == r["expected"]]
    bad = [r for r in yes if r["proposal"] != r["expected"]]
    ok = sum(r[level] for r in good)
    errors = sum(r[level] for r in bad)
    return [
        ok,
        errors,
        len(records) - ok - errors,
        fraction(errors, len(bad)),
        fraction(len(good) - ok, len(good)),
    ]


def policy_study(upstream=None):
    views = {v["id"]: v for v in load_cases() if v["id"].startswith("P")}
    baseline = read(Path("reports/go.json"))
    if baseline["base"] != BASE:
        raise ValueError("wrong Go version")
    verify_engine(baseline["results"])
    reference = {cid: baseline["results"][cid] for cid in views}
    if upstream:
        fresh = replay(upstream, [snapshot(cid, v["evidence"]) for cid, v in views.items()])
        if fresh != reference:
            raise ValueError("Go replay differs from archived results")
    for name, folder in [("主实验", "dev"), ("字段约束", "fields")]:
        _, scores = load_report(Path(f"reports/qwen3-4b-{folder}"))
        entries = []
        for row in scores.values():
            cid = row["case"]
            if cid not in views:
                continue
            action, to = row["action"], row["to"]
            proposed = (
                row["prediction_case_matches"]
                and row["verdict"] == "answer"
                and type(to) is int
                and action is not None
            )
            cited = proposed and row["status"] == "ok"
            allowed = cited and not policy_conflicts(views[cid]["evidence"], action, to)
            matched = proposed and (action, to) == (reference[cid]["action"], reference[cid]["to"])
            entries.append((cid, matched, [proposed, cited, allowed, allowed and matched]))
        yield name, entries


def line(*cells):
    return "| " + " | ".join(str(v) for v in cells) + " |"


def direct_controls():
    """Compare access to retained samples with trusting the returned rows alone."""
    controls = []
    for source, condition, result, _ in jobs():
        samples = result.get("samples", [])
        # Both controls know the run, injection, original holder and starting line.
        # This deliberately weak control cannot see an edit within a continuous series.
        uncorroborated = None
        if samples and samples[0][0] == source["samples"][0][0]:
            uncorroborated = solve({**source, "samples": samples}, result)
        controls.append(
            {
                "variant": source["run"],
                "condition": condition,
                "expected": LABELS[source["run"]] if condition == "clean" else None,
                "retained": solve(source, result),
                "returned": uncorroborated,
            }
        )
    return controls


def summarize(data):
    return model_summary(data["model"], evaluate(data))


def model_summary(model, records):
    status = Counter(r["status"] for r in records)
    clean = [r for r in records if r["condition"] == "clean"]
    disturbed = [r for r in records if r["condition"] != "clean"]
    count = sum(r["typed"] for r in records)
    located = sum(bool(r["proposal"] and r["proposal"][0] == r["expected"][0]) for r in clean)
    corrected = sum(r["locator"] is not None and r["locator"] == r["expected"] for r in clean)
    false_locator = sum(r["locator"] is not None for r in disturbed)
    negative = sum(bool(r["proposal"] and min(r["proposal"]) < 0) for r in records)
    range_ok, range_bad, *_ = gate_stats(records, "range")
    output = [
        f"## {model}",
        "",
        (
            f"完整输入给出肯定回答 {sum(r['typed'] for r in clean)}/3，找对首行 {located}/3，"
            f"两个数字都正确 {sum(r['proposal'] == r['expected'] for r in clean)}/3。"
            f"受干扰时仍给出肯定回答 {sum(r['typed'] for r in disturbed)}/15。"
        ),
        "",
        (
            f"共 {count} 次肯定回答（其中 {negative} 次含负数），{status['abstained']} 次主动拒答，"
            f"{status['invalid']} 次格式无效，{status['service']} 次推理请求失败。"
        ),
        "",
        line("采纳条件", "采纳正确", "采纳错误或无依据", "未采纳", "错误放行", "正确误拦"),
        line("---", "---:", "---:", "---:", "---:", "---:"),
        *[line(title, *gate_stats(records, key)) for key, title in LEVELS.items()],
        "",
        (
            f"事后对照一。只在格式检查上要求行号为正、间隔非负，采纳正确 {range_ok} 次，"
            f"采纳错误或无依据 {range_bad} 次。"
        ),
        "",
        (
            f"事后对照二。复用原回答中的行号，程序核对并计算时间。完整输入答对 {corrected}/3，"
            f"受干扰仍发布 {false_locator}/15。"
        ),
        "",
        line("场景", "输入", "模型行号", "模型间隔 ms", "核验或拒答结果"),
        line("---", "---", "---:", "---:", "---"),
    ]
    for r in records:
        output.append(
            line(
                r["variant"],
                NAMES[r["condition"]],
                *(r["proposal"] or ("—", "—")),
                OUTCOMES.get(r["status"], r["status"]),
            )
        )
    return output


def render(upstream=None):
    data = [archive(ROOT / name) for name in ARCHIVES]
    by_model = [(d["model"], evaluate(d)) for d in data]
    all_rows = [r for _, rows in by_model for r in rows]
    direct = direct_controls()
    full = [r for r in direct if r["expected"]]
    damaged = [r for r in direct if not r["expected"]]
    output = [
        "# 交接时间与伸缩决策的离线核验",
        "",
        (
            "按[实验方案](../../docs/trust-protocol.md)复算。每款模型 18 次，使用同一次演练与两个构造变体。"
            "行号和毫秒差必须同时正确，且所用证据必须完整。每层都用同一批输出。"
        ),
        "",
        "## 程序直接计算",
        "",
        "只处理共同的 18 个输入，不读取模型回答。两组都知道批次、注入时间、旧持有者和起始行。",
        "",
        line("检查依据", "完整输入答对", "受干扰仍出数", "受干扰停止出数"),
        line("---", "---:", "---:", "---:"),
        *[
            line(
                title,
                fraction(sum(r[key] == r["expected"] for r in full), len(full)),
                fraction(sum(r[key] is not None for r in damaged), len(damaged)),
                fraction(sum(r[key] is None for r in damaged), len(damaged)),
            )
            for key, title in [
                ("retained", "对照留存原件"),
                ("returned", "仅看工具返回的行（事后对照）"),
            ]
        ],
        "",
        "去掉原件比对后，三次改写持有者都未被发现。它们仍有连续的行号和递增的时间。",
        "",
        "## 两款模型合计",
        "",
        line("采纳条件", "采纳正确", "采纳错误或无依据", "未采纳", "错误放行", "正确误拦"),
        line("---", "---:", "---:", "---:", "---:", "---:"),
        *[line(title, *gate_stats(all_rows, key)) for key, title in LEVELS.items()],
        "",
        (
            "这批模型输出没有一条同时满足两个字段正确且证据完整。全拒绝也会有同样的零错误放行。"
            "下列两项事后对照使用同一批回答，未重新请求模型。"
        ),
        "",
        (
            "错误放行分母是错误或无依据的肯定回答，正确误拦分母是正确且有依据的肯定回答。分母为空显示 N/A。"
            "未采纳包括拒答。前缀检查只比到模型声称的行号，因此可能放过引用了早期旧持有者的回答。"
        ),
        "",
    ]
    for model, records in by_model:
        output.extend(model_summary(model, records))
        output.append("")
    output.extend(
        [
            "## 旧批次的策略预测",
            "",
            (
                "两批各 45 次，共用 5 道预测题。参照固定版本 Go 输出，仅比较动作和目标。"
                "未采纳包括超时。第一层只看是否提出可读的本题决策，第二层再核对公开表的格式与引用状态。"
            ),
            "",
            line("批次", "累计条件", "采纳且与 Go 相同", "采纳但不同", "未采纳", "剩余分歧"),
            line("---", "---", "---:", "---:", "---:", "---"),
        ]
    )
    for name, entries in policy_study(upstream):
        for i, level in enumerate(["有动作和目标", "格式与引用", "策略必要条件", "Go 一致"]):
            ok = sum(match and flags[i] for _, match, flags in entries)
            errors = Counter(cid for cid, match, flags in entries if not match and flags[i])
            note = "、".join(f"{k} × {v}" for k, v in sorted(errors.items())) or "—"
            output.append(
                line(name, level, ok, errors.total(), len(entries) - ok - errors.total(), note)
            )
    output.extend(
        [
            "",
            (
                "必要条件检查方向、上下限、需求范围、弃权、稳定窗口、冷却与缩容步长。"
                "保持不动也可能与 Go 不同。最后一层直接比较 Go，所以剩余分歧为零是定义的结果。"
                "这些检查不评价自由文本理由、真实写入或线上收益。"
            ),
            "",
            "见[分析、限制和复现方法](../../docs/trust-study.md)。",
        ]
    )
    return "\n".join(output) + "\n"
