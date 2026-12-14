"""Deterministic per-case BM25 over table metadata and projected content."""

import math
import re
from collections import Counter

from .provenance import compact

# Fixed vocabulary mapping from question terms to table/column names.
ALIASES = {
    "租约": "samples holder_pod",
    "持有者": "holder_pod",
    "leader": "holder_pod",
    "决策": "decisions_total",
    "扩容": "scaleup_total",
    "计数": "metrics",
    "下降": "replicas",
    "缩容": "replicas",
    "副本": "replicas",
    "失败": "failures",
    "节点": "nodes ready",
    "注入": "injection",
    "采样": "samples",
    "指标": "metrics",
    "spec": "replicas",
    "写入": "scaleup_total",
    "切换": "holder_pod",
}


def tokens(text):
    words = []
    for seq in re.findall(r"[a-z0-9_]+|[\u4e00-\u9fff]+", text.lower()):
        if seq.isascii() or len(seq) == 1:
            words.append(seq)
        else:
            words.extend(seq[i : i + 2] for i in range(len(seq) - 1))
    return words


def overlap(v, parts, limit=6):
    """Keep the original term-overlap ranker as a control."""

    def terms(text):
        keys = set(re.findall(r"[a-zA-Z0-9_]+|[\u4e00-\u9fff]", text.lower()))
        for token, alias in {
            "租": "holder_pod",
            "决": "decisions_total",
            "扩": "scaleup_total",
            "降": "replicas",
            "缩": "replicas",
            "副": "replicas",
            "败": "failures",
            "节": "ready",
            "接": "injection",
            "leader": "holder_pod",
        }.items():
            if token in keys:
                keys.add(alias)
        return keys

    query = terms(v["question"])
    order = sorted(range(len(parts)), key=lambda i: -len(query & terms(compact(parts[i]))))
    order.sort(key=lambda i: not parts[i].get("table", "").endswith(".replicas"))
    return [parts[i] for i in sorted(order[:limit])]


def retrieve(v, parts, limit=6):
    if len(parts) <= limit:
        return list(parts)
    query = v["question"].lower()
    expanded = " ".join(value for term, value in ALIASES.items() if term in query)
    terms = sorted(set(tokens(query + " " + expanded)))
    docs = [Counter(tokens(compact(p))) for p in parts]
    n = len(docs)
    avg = sum(d.total() for d in docs) / n
    weight = {term: math.log((n + 1) / (sum(term in d for d in docs) + 0.5)) for term in terms}

    def score(i):
        doc = docs[i]
        norm = 1.2 * (0.25 + 0.75 * doc.total() / avg)
        return sum(weight[t] * doc[t] * 2.2 / (doc[t] + norm) for t in terms)

    order = sorted(range(n), key=lambda i: -score(i))
    # Reserve the highest-ranked chunk from each source before spending remaining slots.
    first = {}
    for i in order:
        first.setdefault(parts[i].get("table", "policy"), i)
    selected = list(first.values())[:limit]
    for i in order:
        if len(selected) == limit:
            break
        if i not in selected:
            selected.append(i)
    return [parts[i] for i in sorted(selected)]
