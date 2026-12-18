"""Only these fields can enter a case view. No answer key or cross-case lookup."""

import re
from datetime import UTC, datetime
from decimal import Decimal

from . import BASE

RUNS = {
    "S1": ["D01", "D02"],
    "S3b": ["D03", "D04"],
    "HA": ["D05", "D06"],
    "P2": ["D07"],
    "P1/P3": ["D08"],
    "Decide": [f"{k}0{i}" for k in "PE" for i in range(1, 6)],
}
CASES = {k: r for r, ids in RUNS.items() for k in ids}
INPUT = [
    "current",
    "min",
    "max",
    "window_s",
    "cooldown_s",
    "hysteresis_pct",
    "step_pct",
    "below_s",
    "last_scale_s",
]
COLUMNS = {
    "nodes": "line time ready manager_pods",
    "lease": "line time holder_pod",
    "ha": "line time holder_pod replicas",
    "decisions": "line time pod decisions_total",
    "scaleup": "line time pod scaleup_total",
    "replicas": "line ts replicas",
    "failures": "line t kind",
}


def ns(s):
    """Parse UTC without discarding fractional seconds."""
    m = re.fullmatch(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d{1,9}))?Z", s)
    if not m:
        raise ValueError("expected UTC timestamp ending in Z")
    seconds = int(datetime.fromisoformat(m[1] + "+00:00").timestamp())
    return seconds * 10**9 + int((m[2] or "").ljust(9, "0"))


def utc(stamp):
    seconds, frac = divmod(stamp, 10**9)
    return datetime.fromtimestamp(seconds, UTC).strftime("%Y-%m-%dT%H:%M:%S") + f".{frac:09d}Z"


def pick(obj, names):
    result = {k: obj[k] for k in names}
    if any(isinstance(v, (dict, list)) for v in result.values()):
        raise ValueError("nested private field")
    return result


def validate_votes(votes):
    out = []
    for i, raw in enumerate(votes):
        v = pick(raw, ["index", "type", "target", "ok", "want"])
        if (
            type(v["index"]) is not int
            or i != v["index"]
            or type(v["ok"]) is not bool
            or not all(isinstance(v[k], str) and v[k] for k in ("type", "target"))
            or (v["ok"] and (type(v["want"]) is not int or not 0 <= v["want"] < 2**31))
            or (not v["ok"] and v["want"] is not None)
        ):
            raise ValueError(f"incomplete vote {i}")
        out.append(v)
    return out


def table(t, schema):
    cols = COLUMNS[schema].split()
    if len(set(t["columns"])) != len(t["columns"]):
        raise ValueError("duplicate column")
    rows = []
    last = 0
    for raw in t["rows"]:
        row = pick(dict(zip(t["columns"], raw, strict=True)), cols)
        if type(row["line"]) is not int or row["line"] <= last:
            raise ValueError("source lines must increase")
        last = row["line"]
        rows.append(list(row.values()))
    return {"columns": cols, "rows": rows}


def project(raw):
    view = pick(raw, ["id", "question", "task"])
    cid = view["id"]
    run = CASES[cid]
    src = raw["evidence"]
    e = view["evidence"] = {}
    if run == "Decide":
        e["policy"] = src["policy"]
        if not isinstance(e["policy"], str):
            raise ValueError("invalid policy")
        e["input"] = pick(src["input"], INPUT)
        e["votes"] = validate_votes(src["votes"])
        if cid.startswith("E"):
            e["known"] = pick(src["known"], ["action", "to"])
    elif run in ("S1", "S3b", "HA"):
        if run == "HA":
            e["definition"] = pick(src, ["definition"])["definition"]
        if run == "S1":
            e["window"] = src["window"]
            window(e)
            e["nodes"] = table(src["nodes"], "nodes")
        if cid == "D03":
            e["injection"] = pick(src["injection"], ["line", "t"])
        e["samples"] = table(src["samples"], "ha" if run == "HA" else "lease")
        if cid in ("D01", "D05", "D06"):
            e["metrics"] = table(src["metrics"], "decisions" if run == "S1" else "scaleup")
    else:
        e["definition"] = pick(src, ["definition"])["definition"]
        for key in run.split("/"):
            item = src[key]
            ns(item["starts_utc"])
            e[key] = {
                "starts_utc": item["starts_utc"],
                "replicas": table(item["replicas"], "replicas"),
            }
            if "failures" in item:
                e[key]["failures"] = table(item["failures"], "failures")
            if "failures_events" in item:
                count = item["failures_events"]
                if type(count) is not int or count < 0:
                    raise ValueError("invalid failures_events")
                e[key]["failures_events"] = count
    return view


def window(e):
    raw = e.get("window")
    if raw is None:
        return -(2**63), 2**63 - 1
    if not raw.startswith("[") or not raw.endswith(")"):
        raise ValueError("invalid window")
    start, end = map(ns, raw[1:-1].split(", "))
    if start >= end:
        raise ValueError("empty window")
    return start, end


def source(cid, key):
    run = CASES[cid]
    if run == "S1":
        return f"drill/artifacts/{key}.csv"
    if run == "S3b":
        return "drill/artifacts/s3b/" + ("injections.txt" if key == "injection" else "samples.csv")
    if run == "HA":
        return f"lab/ha-20261125-145018/{key}.csv"
    trial, kind = key.split(".")
    return (
        "benchmark/telemetry-pilot/run-"
        + trial
        + (".csv" if kind == "replicas" else ".failures.jsonl")
    )


def rows(view):
    e = view["evidence"]
    for key, t in e.items():
        if key == "injection":
            yield {"ref": f"injection:{t['line']}", "kind": key, "time": t["t"], "line": t["line"]}
        if not isinstance(t, dict):
            continue
        tables = (
            [(key, t)]
            if "rows" in t
            else [(f"{key}.{k}", t[k]) for k in ("replicas", "failures") if k in t]
        )
        for kind, data in tables:
            for raw in data["rows"]:
                row = dict(zip(data["columns"], raw, strict=True))
                if "kind" in row:
                    row["event"] = row.pop("kind")
                if "time" not in row:
                    offset = int(Decimal(str(raw[1])) * 10**9)
                    row["time"] = utc(ns(t["starts_utc"]) + offset)
                yield {"ref": f"{kind}:{raw[0]}", "kind": kind, **row}


def evidence_index(view):
    if view["id"].startswith("D"):
        index = {r["ref"]: r for r in rows(view)}
        e = view["evidence"]
        index.update({key: e[key] for key in ("definition", "window") if key in e})
        index.update({f"{k}.starts_utc": e[k]["starts_utc"] for k in ("P1", "P2", "P3") if k in e})
        for trial in ("P1", "P2", "P3"):
            if "failures_events" in e.get(trial, {}):
                index[f"{trial}.failures_events"] = e[trial]["failures_events"]
        return index
    e = view["evidence"]
    index = {"policy": e["policy"]}
    for name in ("input", "known"):
        index.update({f"{name}.{k}": v for k, v in e.get(name, {}).items()})
    for i, vote in enumerate(e["votes"]):
        index[f"votes[{i}]"] = vote
        index.update({f"votes[{i}].{k}": v for k, v in vote.items()})
    return index


def resolve(index, ref):
    if ref in index:
        return [index[ref]]
    match = re.fullmatch(r"([A-Za-z0-9.]+):([1-9][0-9]{0,8})-([1-9][0-9]{0,8})", ref)
    if match and 0 <= int(match[3]) - int(match[2]) < len(index):
        keys = [f"{match[1]}:{i}" for i in range(int(match[2]), int(match[3]) + 1)]
        if all(k in index for k in keys):
            return [index[k] for k in keys]
    return []


def link(cid, row):
    path = source(cid, row["kind"])
    return f"https://github.com/weirong-ui/kubestasis/blob/{BASE}/docs/{path}#L{row['line']}"
