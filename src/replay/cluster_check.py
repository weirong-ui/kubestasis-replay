"""Offline verification of the fixed kind pilot, without any Kubernetes access."""

import json
import math
from collections import Counter
from pathlib import Path

from .cluster_files import fingerprint
from .engine import inspect_trace
from .upstream import CAPTURE_OVERLAY, trace_checkout
from .views import ns

LABELS = ("before", "warmup", "load", "idle", "outage", "after")
FILES = {
    "preflight.json",
    "builds.json",
    "manager.build.txt",
    "demoapp.build.txt",
    "capture-reader.build.txt",
    "operator.yaml",
    "demo.yaml",
    "reader.yaml",
    "app.yaml",
    "api.jsonl",
    "metrics.jsonl",
    "decision.jsonl",
    "manager.log",
    "logs.stderr",
    *(f"api-{name}.json" for name in LABELS),
}


def read(path):
    return json.loads(path.read_bytes())


def lines(path):
    data = path.read_bytes()
    if not data.endswith(b"\n"):
        raise ValueError(f"empty or truncated {path.name}")
    return [json.loads(line) for line in data.splitlines()]


def receipt(log, count):
    stats = []
    for line in log.splitlines():
        # client-go also writes plain text leader election messages.
        if not line.startswith("{"):
            continue
        entry = json.loads(line)
        if entry.get("msg") in ("decision capture incomplete", "decision capture stopped writing"):
            raise ValueError("manager reported a capture error")
        if entry.get("msg") == "decision capture closed" and entry.get("logger") == "setup":
            stats.append(entry["stats"])
    expected = {"Submitted": count, "Written": count, "Dropped": 0, "TrailingDrops": 0, "Failed": 0}
    if not count or stats != [expected] or any(type(n) is not int for n in stats[0].values()):
        raise ValueError(f"missing or inconsistent shutdown receipt for {count} rows: {stats}")
    return stats[0]


def api_index(events, snapshots):
    index = {}
    uid = snapshots["before"]["uid"]
    if not uid or not events:
        raise ValueError("missing App evidence")
    for i, event in enumerate(events):
        app = event["app"]
        rv = app["version"]
        if (
            event["type"] != ("MODIFIED" if i else "ADDED")
            or not rv
            or rv in index
            or (app["uid"], app["namespace"], app["name"]) != (uid, "demo", "scaledemo")
        ):
            raise ValueError("invalid API watch identity, order or version")
        index[rv] = (i, app)
    previous = -1
    for label in LABELS:
        app = snapshots[label]
        pos, seen = index.get(app["version"], (-1, None))
        if app != seen or pos < previous:
            raise ValueError(f"API snapshot differs from watch: {label}")
        previous = pos
    if previous != len(events) - 1:
        raise ValueError("unobserved App change after shutdown")
    return index


def compare_versions(rows, index, meta):
    """Compare values, not just the presence of RVs. No numeric ordering of RVs."""
    receipts = Counter()
    written = set()
    problems = []
    last_write = -1
    instance = rows[0]["instance"]
    for i, row in enumerate(rows, 1):

        def issue(reason, line=i):
            problems.append(f"line {line}: {reason}")

        if (
            row["instance"] != instance
            or instance.partition("/")[0] != meta["manager"]["uid"]
            or row["run"] != meta["run"]
            or row["build"] != CAPTURE_OVERLAY
            or row["seq"] != i
            or row["dropped"] != 0
        ):
            issue("batch, process or sequence mismatch")
        if row["returned_error"] or "failed" in row["result"].values():
            issue("controller or write failure")
        pos, before = index.get(row.get("resource_version"), (-1, None))
        if not before:
            issue("input version missing from API watch")
            continue
        if any(row.get(k) != before[k] for k in ("namespace", "name", "uid")):
            issue("App identity mismatch")
        if not row["evaluated"]:
            if row["path"] != "finalizer":
                issue("unexpected skipped path")
            continue
        data = row["input"]
        expected = {k: before[k] for k in ("current", "last_scaling_at", "below_target_since")}
        expected.update(before["policy"], has_policy=True, has_source=True)
        if data != expected:
            issue("API input mismatch")
        decision = row["decision"]
        for step in ("timer", "prewrite", "spec", "status"):
            if row["result"][step] != "ok":
                continue
            version = row["write_versions"][step]
            order, app = index.get(version, (-1, None))
            if app is None:
                issue(f"{step} version missing from API watch")
                continue
            if order < max(pos, last_write):
                issue(f"{step} version out of order")
            last_write = order
            written.add(version)
            receipts[step] += 1
            if step == "timer":
                timer = row["at"][:19] + "Z" if decision["timer_op"] == "set" else None
                if app["below_target_since"] != timer:
                    issue("timer mismatch")
            elif step == "prewrite":
                stamp = app["last_scaling_at"]
                if not stamp or not (
                    ns(row["at"]) // 10**9 <= ns(stamp) // 10**9 <= ns(row["finished_at"]) // 10**9
                ):
                    issue("prewrite time mismatch")
            elif step == "spec" and app["current"] != decision["to"]:
                issue("spec mismatch")
            elif step == "status" and (
                app["desired"] != decision["to"] or app["current"] != decision["to"]
            ):
                issue("status mismatch")
    if last_write != len(index) - 1:
        problems.append("final write does not match last API version")
    if problems:
        raise ValueError(" | ".join(problems))
    return {
        "reads_verified": len(rows),
        "receipts": dict(receipts),
        "distinct_write_versions": len(written),
        "watch_versions": len(index),
    }


def metrics_summary(samples, phases, end):
    labels = LABELS[1:-1]
    if [p["phase"] for p in phases] != list(labels):
        raise ValueError("incomplete pilot phases")
    boundaries = [ns(p["at"]) for p in phases] + [ns(end)]
    previous = -1
    counts = {label: Counter() for label in labels}
    for sample in samples:
        label = sample["phase"]
        i = labels.index(label)
        stamp = ns(sample["at"])
        if stamp < previous or not boundaries[i] <= stamp < boundaries[i + 1]:
            raise ValueError("metric sample outside its phase")
        previous = stamp
        state = sample["state"]
        if state == "value":
            qps = sample["qps"]
            if type(qps) not in (int, float) or not math.isfinite(qps) or qps < 0:
                raise ValueError("invalid QPS")
        elif state not in ("empty", "unavailable") or "qps" in sample:
            raise ValueError("invalid missing QPS observation")
        counts[label][state] += 1
    if not all(counts.values()):
        raise ValueError("incomplete pilot phases")
    return {
        "samples": dict(Counter(s["state"] for s in samples)),
        "phase_samples": {label: dict(count) for label, count in counts.items()},
        "zero_qps_samples": sum(s.get("qps") == 0 for s in samples),
        "peak_qps": max((s["qps"] for s in samples if s["state"] == "value"), default=None),
    }


def check_batch(folder, upstream):
    root, build = trace_checkout(upstream)
    folder = Path(folder)
    meta = read(folder / "metadata.json")
    if build != CAPTURE_OVERLAY or build != meta["build"] or meta["state"] != "exported":
        raise ValueError("incomplete export or incorrect upstream build")
    if set(meta["sha256"]) != FILES:
        raise ValueError("incomplete evidence inventory")
    for name in sorted(FILES):
        if fingerprint(folder / name) != meta["sha256"][name]:
            raise ValueError(f"checksum mismatch: {name}")
    preflight = read(folder / "preflight.json")
    if (
        meta["run"] != preflight["run"]
        or preflight["build"] != build
        or meta["manager_config"] != meta["manager"]["image"]
        or meta["log_exit"] != 0
        or (folder / "logs.stderr").stat().st_size
    ):
        raise ValueError("manager, build or log stream mismatch")
    for name in ("manager", "demoapp", "capture-reader"):
        info = (folder / f"{name}.build.txt").read_text("utf8")
        if f"vcs.revision={build}" not in info or "vcs.modified=false" not in info:
            raise ValueError(f"incorrect {name} build provenance")
    path = folder / "decision.jsonl"
    rows = lines(path)
    stats = receipt((folder / "manager.log").read_text("utf8"), len(rows))
    report = inspect_trace(path, root)
    if report["issues"]:
        raise ValueError(f"trace validation failed: {report['issues']}")
    records = report["records"]
    decisions = [row for row in records if row["status"] != "skipped"]
    if not decisions or any(
        row["decision_match"] is not True
        or row["write_sequence_valid"] is not True
        or row["replayed_build"] != build
        for row in decisions
    ):
        raise ValueError("missing decisions, Go mismatch or unverifiable writes")
    snapshots = {name: read(folder / f"api-{name}.json")["app"] for name in LABELS}
    index = api_index(lines(folder / "api.jsonl"), snapshots)
    verification = compare_versions(rows, index, meta)
    samples = lines(folder / "metrics.jsonl")
    metrics = metrics_summary(samples, meta["phases"], meta["exported_at"])
    reasons = Counter(r["recorded"]["reason_code"] for r in decisions)
    actions = Counter(r["recorded"]["action"] for r in decisions)
    return {
        "run": meta["run"],
        "build": build,
        "trace_sha256": meta["sha256"]["decision.jsonl"],
        "shutdown": stats,
        "decisions_matched": len(decisions),
        "skipped": len(rows) - len(decisions),
        "actions": dict(actions),
        "reasons": dict(reasons),
        **verification,
        "transitions": [
            [r["replayed"]["from"], r["replayed"]["to"]]
            for r in decisions
            if r["recorded"]["action"] != "None"
        ],
        **metrics,
        "final_spec": snapshots["after"]["current"],
    }
