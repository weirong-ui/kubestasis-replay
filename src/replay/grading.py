"""Separate offline grader. The API and model workers never load this module."""

import csv
import json
from collections import Counter
from itertools import combinations
from statistics import median

from . import KIT
from .audit import INTERRUPTED, verify_attempt
from .ingest import digest, load_cases, read
from .provenance import PROTOCOL, fingerprint
from .review import decision, read_decisions
from .runners import METHODS, validate


def keys():
    path = KIT / "grading/answers.json"
    if digest(path) != read(KIT / "manifest.json")["files"]["grading/answers.json"]:
        raise ValueError("grading key changed")
    return {r["id"]: r for r in read(path)}


def verify_engine(results):
    expected = keys()
    if set(results) != {k for k in expected if k[0] in "PE"}:
        raise ValueError("missing controlled case")
    for cid, item in results.items():
        for k in ("action", "to", "reason_code"):
            if item[k] != expected[cid][k]:
                raise ValueError(f"{cid}: {k} mismatch")


def ratio(n, d):
    return f"{n}/{d} ({n / d:.1%})" if d else "N/A"


def decision_match(answer, key):
    """Compare the two prediction fields alone, even for rejected citations."""
    return (
        isinstance(answer, dict)
        and answer.get("case") == key["id"]
        and type(answer.get("to")) is int
        and answer["to"] == key["to"]
        and answer.get("action") == key["action"]
    )


def diagnostics(item):
    """Keep hashes and counts for paired checks without exporting response text."""
    calls = item["calls"]
    responses = [turn["content"] for turn in item["turns"] if "content" in turn]
    return {
        "status": item["status"],
        "turns": len(item["turns"]),
        "delivered_calls": sum(c["delivered"] for c in calls),
        "truncated_calls": sum(bool(c.get("truncated")) for c in calls),
        "unavailable_calls": sum(c["status"] == "unavailable" for c in calls),
        "duplicate_calls": sum(c["status"] == "duplicate" for c in calls),
        "response_sha256": fingerprint(responses)
        if responses and item["status"] not in INTERRUPTED
        else None,
    }


def consistency(indexed, identical, rounds):
    """Equal first messages form a control. Compare raw outputs, not correctness."""
    same = eligible = 0
    for n in rounds:
        for cid in identical:
            a, b = (indexed[n, cid, m]["response_sha256"] for m in METHODS[:2])
            if a and b:
                eligible += 1
                same += a == b
    return (
        f"相同输入组共有 {len(identical) * len(rounds)} 对。"
        f"在双方均有完整回复记录的配对中，原文完全相同的比例为 {ratio(same, eligible)}。"
        "逐字一致只反映复现情况，不能证明答案正确。"
    )


def score(item, v, key, review):
    answer = item.get("answer")
    error = verify_attempt(item, v)
    if error == "ok":
        error = validate(answer, v, item["observed_refs"], item["queries"])
    if error == "ok" and answer["verdict"] != key["verdict"]:
        error = "wrong_verdict"
    if error == "ok" and v["id"].startswith("P") and not decision_match(answer, key):
        error = "wrong_decision"
    if error in ("unrun", "untraceable", "trace_mismatch"):
        return error, None
    count = (
        len(answer["claims"])
        if isinstance(answer, dict) and isinstance(answer.get("claims"), list)
        else 0
    )
    supported = None
    if review:
        supported = review["supported"]
        if (
            type(supported) is not int
            or not 0 <= supported <= count
            or type(review["pass"]) is not bool
        ):
            raise ValueError("invalid review")
        if error == "ok" and (not review["pass"] or supported != count):
            error = "unsupported_or_incomplete"
    if error != "ok":
        return error, supported
    if not v["id"].startswith("P") and not review:
        return "pending", None
    return "pass", supported


def table(rows):
    done = [r for r in rows if r["grade"] not in ("unrun", "untraceable", "trace_mismatch")]
    pending = sum(r["grade"] == "pending" for r in done)
    needed = [r for r in done if r["expected"] == "insufficient"]
    answerable = [r for r in done if r["expected"] == "answer"]
    predictions = [r for r in done if r["case"].startswith("P")]
    cost = [r["cost_usd"] for r in done]
    rates = []
    for kind in "PED":
        group = [r for r in done if r["case"][0] == kind]
        rates.append(
            "待审"
            if any(r["grade"] == "pending" for r in group)
            else ratio(sum(r["grade"] == "pass" for r in group), len(group))
        )
    support = (
        "待审"
        if any(r["claims"] and r["supported"] is None for r in done)
        else ratio(sum(r["supported"] or 0 for r in done), sum(r["claims"] for r in done))
    )
    elapsed = [r["latency_ms"] for r in done]
    return [
        len(done),
        pending,
        ratio(sum(r["decision_match"] for r in predictions), len(predictions)),
        *rates,
        support,
        "待审"
        if any(r["grade"] == "pending" for r in needed)
        else ratio(sum(r["grade"] == "pass" for r in needed), len(needed)),
        ratio(sum(r["verdict"] == "insufficient" for r in answerable), len(answerable)),
        round(sum(elapsed), 2) if elapsed else "N/A",
        round(median(elapsed), 2) if elapsed else "N/A",
        sum(r["input_tokens"] for r in done),
        sum(r["output_tokens"] for r in done),
        sum(r["tools"] for r in done),
        sum(r["grade"] == "timeout" for r in done),
        sum(r["grade"] not in ("pass", "pending") for r in done),
        round(sum(cost), 8) if cost and None not in cost else "N/A",
    ]


def grade(path, out, reviews=None):
    views = {v["id"]: v for v in load_cases()}
    answers = keys()
    manual = read_decisions(path, reviews) if reviews else {}
    records = []
    seen = set()
    config = None
    manifest = digest(KIT / "manifest.json")
    for line in path.read_text("utf-8").splitlines():
        item = json.loads(line)
        if item.get("protocol") != PROTOCOL:
            raise ValueError("untraceable: use the matching protocol to grade legacy records")
        cid = item["case"]
        key = f"{item['repeat']}/{item['method']}/{cid}"
        if (
            cid not in views
            or type(item["repeat"]) is not int
            or key in seen
            or item["method"] not in METHODS
            or item["manifest"] != manifest
        ):
            raise ValueError("invalid batch " + key)
        seen.add(key)
        if config is not None and config != item["config"]:
            raise ValueError("mixed configurations")
        config = item["config"]
        review = None
        if key in manual:
            answer = item.get("answer")
            if not isinstance(answer, dict) or not isinstance(answer.get("claims"), list):
                raise ValueError("no claims to review")
            review = decision(manual[key], len(answer["claims"]))
        status, supported = score(item, views[cid], answers[cid], review)
        if status in ("trace_mismatch", "untraceable"):
            raise ValueError(f"{key}: {status}")
        answer = item.get("answer")
        answer = answer if isinstance(answer, dict) else {}
        claims = answer.get("claims")
        records.append(
            {
                "id": key,
                "case": cid,
                "method": item["method"],
                "repeat": item["repeat"],
                "model": config["model"],
                "grade": status,
                "decision_match": decision_match(answer, answers[cid])
                if cid.startswith("P") and status != "unrun"
                else None,
                "expected": answers[cid]["verdict"],
                "verdict": answer.get("verdict"),
                "claims": len(claims) if isinstance(claims, list) else 0,
                "supported": supported,
                "tools": len(item["calls"]),
                "prompt_sha256": item.get("prompt_sha256"),
                "initial_rows": sum(":" in r for r in item.get("initial_refs", [])),
                "observed_rows": sum(
                    ":" in r and not r.startswith("query:") for r in item.get("observed_refs", [])
                ),
                "query_count": len(item.get("queries", {})),
                **diagnostics(item),
                **{
                    k: item[k]
                    for k in (
                        "input_tokens",
                        "output_tokens",
                        "cost_usd",
                        "latency_ms",
                        "truncated_chunks",
                    )
                },
            }
        )
    rounds = sorted({r["repeat"] for r in records})
    if (
        rounds not in ([1], [1, 2, 3])
        or len(seen) != len(views) * len(rounds) * len(METHODS)
        or set(manual) - seen
    ):
        raise ValueError("incomplete batch or invalid reviews")
    out.mkdir(exist_ok=True, parents=True)
    with (out / "scores.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(records[0]))
        writer.writeheader()
        writer.writerows(records)

    def mdrow(values):
        return "| " + " | ".join(map(str, values)) + " |"

    headers = [
        "方法",
        "轮次",
        "已运行",
        "待审",
        "P动作和目标",
        "P通过",
        "E通过",
        "D通过",
        "证据支持",
        "拒答召回",
        "误拒",
        "总ms",
        "中位ms",
        "输入",
        "输出",
        "调用",
        "超时",
        "失败",
        "USD",
    ]
    lines = [
        "# 公开开发题评测",
        "",
        f"协议 {PROTOCOL} · 检索 {config['ranker']} · 模型 {config['model'] or '未配置'}",
        "",
        f"推理后端 {config['backend'] or '未登记'} · JSON Schema {'开启' if config['structured'] else '关闭'}",
        "",
        f"策略题引用字段约束 {'开启' if config.get('field_refs') else '关闭'}",
        "",
        f"模型 SHA-256 `{config['model_sha256'] or '未登记'}`",
        "",
        f"清单 SHA-256 `{manifest}`",
        "",
        f"批次 SHA-256 `{digest(path)}`",
        "",
        f"单题上限为输入 {config['max_input']}、输出 {config['max_output']} tokens、{config['timeout']:g} 秒。",
        "",
        "18 道相关开发题。未配置的任务排除出分母。语义审核完成前不对方法排名。累计用量仅含已回传的计数。",
        "",
        "P 动作和目标只核对题号、动作和整数目标，分母包含全部已运行预测题。P 通过还要求格式、引用和判断正确。解释是否得到支持另需人工复核。",
        "",
        mdrow(headers),
        mdrow(["---"] * len(headers)),
    ]
    for method in METHODS:
        group = [r for r in records if r["method"] == method]
        for n in rounds:
            lines.append(mdrow([method, n, *table([r for r in group if r["repeat"] == n])]))
        if len(rounds) > 1:
            lines.append(mdrow([method, "汇总", *table(group)]))
    if interrupted := [r for r in records if r["status"] in INTERRUPTED]:
        lines.extend(
            [
                "",
                "## 中断记录",
                "",
                "保留中断前的用量。总耗时包含等待和可能的系统挂起，不能直接当作模型推理时间。零用量表示没有可用计数。",
                "",
                "| 记录 | 状态 | 经过秒数 | 输入 tokens | 输出 tokens | 已收到用量的轮数 |",
                "| --- | --- | --- | --- | --- | --- |",
            ]
        )
        for r in interrupted:
            lines.append(
                mdrow(
                    [
                        r["id"],
                        r["status"],
                        round(r["latency_ms"] / 1000, 3),
                        r["input_tokens"],
                        r["output_tokens"],
                        r["turns"],
                    ]
                )
            )
    indexed = {(r["repeat"], r["case"], r["method"]): r for r in records}
    lines.extend(
        [
            "",
            "## 初始输入与证据覆盖",
            "",
            "按首轮请求的消息摘要比较。每格为首轮计划提供的原始行数 / 实际有模型响应的累计原始行数。策略题按字段核验，查询摘要单列。",
            "",
            "| 题号 | 直接阅读 | 检索 | 工具 | 直接与检索首轮 | 查询摘要 |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
    )
    identical = set()
    for cid in views:
        current = [indexed[1, cid, m] for m in METHODS]
        matched = current[0]["prompt_sha256"] == current[1]["prompt_sha256"]
        if matched:
            identical.add(cid)
        lines.append(
            mdrow(
                [
                    cid,
                    *[
                        f"{r['initial_rows']} / {r['observed_rows']}"
                        if cid.startswith("D")
                        else "字段"
                        for r in current
                    ],
                    "相同" if matched else "不同",
                    current[2]["query_count"],
                ]
            )
        )
    lines.extend(
        [
            "",
            f"首轮消息完全相同的题目共 {len(identical)}/{len(views)}。上表展示第一轮，各轮详见 CSV。",
            "",
            consistency(indexed, identical, rounds),
            "",
            "## 工具调用",
            "",
            "工具组可以直接作答。下表按实际尝试统计，已回传表示后端对携带工具结果或其替代消息的请求作出了响应。各计数可能重叠。",
            "",
            "| 轮次 | 已运行 | 未调工具 | 调用 | 已回传 | 超长替换 | 无数据 | 重复 | 可引用查询摘要 |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
    )
    for n in rounds:
        group = [
            r
            for r in records
            if r["method"] == "tools" and r["repeat"] == n and r["grade"] != "unrun"
        ]
        lines.append(
            mdrow(
                [
                    n,
                    len(group),
                    sum(r["tools"] == 0 for r in group),
                    *(
                        sum(r[k] for r in group)
                        for k in (
                            "tools",
                            "delivered_calls",
                            "truncated_calls",
                            "unavailable_calls",
                            "duplicate_calls",
                            "query_count",
                        )
                    ),
                ]
            )
        )
    lines.extend(
        [
            "",
            "## 同题配对",
            "",
            "仅统计双方均有最终判分的配对。待审题被排除可能引入偏差，平局包括双方均失败。每轮重复同一批题。",
            "",
        ]
    )
    for left, right in combinations(METHODS, 2):
        paired = {
            (r["repeat"], r["case"], r["method"]): r["grade"] == "pass"
            for r in records
            if r["grade"] not in ("unrun", "pending", "trace_mismatch", "untraceable")
        }
        tally = Counter(
            paired[n, c, left] - paired[n, c, right]
            for n in rounds
            for c in views
            if (n, c, left) in paired and (n, c, right) in paired
        )
        lines.append(
            f"- {left} 对 {right} 共 {sum(tally.values())} 对，胜 {tally[1]} / 平 {tally[0]} / 负 {tally[-1]}"
        )
        if (left, right) == ("direct", "retrieval"):
            for label, group in (("相同输入", identical), ("不同输入", set(views) - identical)):
                by_group = Counter(
                    paired[n, c, left] - paired[n, c, right]
                    for n in rounds
                    for c in group
                    if (n, c, left) in paired and (n, c, right) in paired
                )
                lines.append(
                    f"  - {label}共 {sum(by_group.values())} 对，胜 {by_group[1]} / 平 {by_group[0]} / 负 {by_group[-1]}"
                )
    lines.extend(["", "## 逐题状态", ""])
    lines.extend([mdrow(["主判分", *METHODS, "合计"]), mdrow(["---"] * (len(METHODS) + 2))])
    for k, n in sorted(Counter(r["grade"] for r in records).items()):
        counts = Counter(r["method"] for r in records if r["grade"] == k)
        lines.append(mdrow([k, *(counts[m] for m in METHODS), n]))
    lines.extend(["", "[查看逐题 CSV](scores.csv)", ""])
    (out / "report.md").write_text("\n".join(lines), "utf-8")
    return dict(Counter(r["grade"] for r in records))
