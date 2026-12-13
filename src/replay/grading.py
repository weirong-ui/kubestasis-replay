"""Separate offline grader. The API and model workers never load this module."""

import csv
import json
from collections import Counter
from itertools import combinations
from statistics import median

from . import KIT
from .ingest import digest, load_cases, read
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


def score(item, v, key, review):
    answer = item.get("answer")
    error = item["status"]
    if error == "ok":
        error = validate(answer, v)
    if error == "ok" and answer["verdict"] != key["verdict"]:
        error = "wrong_verdict"
    if (
        error == "ok"
        and v["id"].startswith("P")
        and any(answer[k] != key[k] for k in ("action", "to"))
    ):
        error = "wrong_decision"
    if error == "not_configured":
        return "unrun", None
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
    done = [r for r in rows if r["grade"] != "unrun"]
    pending = sum(r["grade"] == "pending" for r in done)
    needed = [r for r in done if r["expected"] == "insufficient"]
    answerable = [r for r in done if r["expected"] == "answer"]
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
    manual = read(reviews) if reviews else {}
    records = []
    seen = set()
    config = None
    manifest = digest(KIT / "manifest.json")
    for line in path.read_text("utf-8").splitlines():
        item = json.loads(line)
        cid = item["case"]
        key = f"{item['repeat']}/{item['method']}/{cid}"
        if key in seen or item["method"] not in METHODS or item["manifest"] != manifest:
            raise ValueError("invalid batch " + key)
        seen.add(key)
        if config is not None and config != item["config"]:
            raise ValueError("mixed configurations")
        config = item["config"]
        status, supported = score(item, views[cid], answers[cid], manual.get(key))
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
                "expected": answers[cid]["verdict"],
                "verdict": answer.get("verdict"),
                "claims": len(claims) if isinstance(claims, list) else 0,
                "supported": supported,
                "tools": len(item["calls"]),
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
        f"清单 SHA-256 `{manifest}`",
        "",
        "18 道相关开发题。未配置的任务排除出分母。语义审核完成前不对方法排名。累计用量仅含已回传的计数。",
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
    lines.extend(["", "## 同题配对", "", "仅统计双方均有最终判分的配对。每轮重复同一批题。", ""])
    for left, right in combinations(METHODS, 2):
        paired = {
            (r["repeat"], r["case"], r["method"]): r["grade"] == "pass"
            for r in records
            if r["grade"] not in ("unrun", "pending")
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
    lines.extend(["", "## 逐题状态", ""])
    for k, n in sorted(Counter(r["grade"] for r in records).items()):
        lines.append(f"- {k} × {n}")
    lines.extend(["", "[查看逐题 CSV](scores.csv)", ""])
    (out / "report.md").write_text("\n".join(lines), "utf-8")
    return dict(Counter(r["grade"] for r in records))
