"""Convert controlled fixtures or UTC snapshots to Go inputs, without implementing Decide."""

import json
import os
import subprocess
import tempfile
from pathlib import Path

from . import BASE
from .upstream import NATIVE_BUILDS, TRACE_BUILDS, trace_checkout, trace_sources
from .views import ns, pick, utc, validate_votes
from .writes import check_writes

NOW = "2026-12-13T12:00:00Z"
REASON_CODES = {
    "no_policy",
    "no_metrics_source",
    "no_metrics_data",
    "hysteresis",
    "stabilizing",
    "cooldown",
    "scale_up",
    "scale_down",
    "within_bounds",
}
FIELDS = {
    "current": "current",
    "min": "min",
    "max": "max",
    "window": "window_s",
    "cooldown": "cooldown_s",
    "step": "step_pct",
    "hysteresis": "hysteresis_pct",
}


def snapshot(key, e, at=None):
    data = e["input"]
    controlled = at is None
    now = NOW if controlled else at
    stamp = ns(now)
    policy = True if controlled else data["has_policy"]
    source = True if controlled else data["has_source"]
    if type(policy) is not bool or type(source) is not bool:
        raise ValueError("policy/source flags required")
    values = {}
    for name, field in FIELDS.items():
        if policy or field == "current":
            value = data[field]
            if type(value) is not int or not 0 <= value < 2**31:
                raise ValueError(field)
            values[name] = value
    if policy and not (
        1 <= values["min"] <= values["max"]
        and 1 <= values["step"] <= 100
        and values["hysteresis"] <= 50
    ):
        raise ValueError("invalid effective policy")
    votes = validate_votes(e["votes"])
    if not (policy and source) and votes:
        raise ValueError("unexpected votes without policy/source")
    # The native collector explicitly serializes an omitted metrics policy as [].
    native = e.get("build") in NATIVE_BUILDS
    empty_policy = not controlled and native and data.get("metrics") == []
    if policy and source and not votes and not empty_policy:
        raise ValueError("missing votes")
    targets = [pick(v, ["type", "target"]) for v in votes]
    if not controlled and policy and source:
        expected = [pick(v, ["type", "target"]) for v in data["metrics"]]
        if targets != expected:
            raise ValueError("metric sequence mismatch")

    def instant(relative, absolute):
        if controlled:
            delay = data[relative]
            if delay is None:
                return None
            if type(delay) is not int or delay < 0:
                raise ValueError("invalid elapsed time")
            return utc(stamp - delay * 10**9)
        value = data[absolute] if policy else None
        if value is not None and ns(value) > stamp:
            raise ValueError("timestamp after decision")
        return value

    return dict(
        id=key,
        now=now,
        source=source,
        policy=policy,
        **values,
        metrics=targets,
        votes=votes,
        below=instant("below_s", "below_target_since"),
        last=instant("last_scale_s", "last_scaling_at"),
    )


def pinned_checkout(root, *, build=BASE):
    root, actual = trace_checkout(root)
    if actual != build:
        raise ValueError(f"Expected upstream {build}, got {actual}")
    return root


def replay(root, batch, *, build=BASE):
    root = pinned_checkout(root, build=build)
    if len({r["id"] for r in batch}) != len(batch):
        raise ValueError("duplicate replay IDs")
    extra = root / "internal/scaler/offline_batch_test.go"
    if extra.exists():
        raise FileExistsError(extra)
    with tempfile.TemporaryDirectory() as tmp:
        overlay = Path(tmp) / "overlay.json"
        bridge = Path(__file__).resolve().parent / "bridge/replay_test.go"
        overlay.write_text(json.dumps({"Replace": {str(extra): str(bridge)}}), "utf-8")
        inputs = Path(tmp) / "input.json"
        inputs.write_text(json.dumps(batch), "utf-8")
        out = Path(tmp) / "output.json"
        subprocess.run(
            [
                "go",
                "test",
                "-overlay=" + str(overlay),
                "-count=1",
                "-mod=readonly",
                "-run",
                "^TestOfflineBatch$",
                "./internal/scaler",
            ],
            cwd=root,
            check=True,
            env=dict(os.environ, REPLAY_BATCH=str(inputs), REPLAY_OUTPUT=str(out), GOWORK="off"),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=300,
        )
        results = json.loads(out.read_text("utf-8"))
        if set(results) != {r["id"] for r in batch}:
            raise ValueError("incomplete engine output")
        return results


def _unique_fields(pairs):
    fields = {}
    for name, value in pairs:
        if name in fields:
            raise ValueError(f"duplicate JSON field: {name}")
        fields[name] = value
    return fields


def _invalid_constant(value):
    raise ValueError(f"invalid JSON constant: {value}")


def _sink_metadata(record, stages, stamp):
    """Check fields guaranteed only by the native collector. Versions are opaque."""
    path = record["path"]
    if path not in {
        "get",
        "not_found",
        "deletion",
        "finalizer",
        "deployment",
        "service",
        "canary",
        "inspect",
        "heal",
        "scaler",
    } or record["evaluated"] is not (path == "scaler"):
        raise ValueError("invalid sink path")
    fields = ["namespace", "name"]
    if path not in ("get", "not_found"):
        fields.extend(["uid", "resource_version"])
    if not all(isinstance(record[k], str) and record[k] for k in fields):
        raise ValueError("invalid object identity")
    pod, _, process = record["instance"].partition("/")
    if not pod or len(process) != 32 or any(c not in "0123456789abcdef" for c in process):
        raise ValueError("invalid sink instance")
    if "dropped" not in record or record["seq"] <= record["dropped"]:
        raise ValueError("invalid sink sequence")
    if ns(record["finished_at"]) < stamp or type(record["returned_error"]) is not bool:
        raise ValueError("invalid sink completion")
    versions = record["write_versions"]
    if (
        "timer" not in stages
        or not isinstance(versions, dict)
        or set(versions) != {k for k, status in stages.items() if status == "ok"}
        or not all(isinstance(v, str) and v for v in versions.values())
    ):
        raise ValueError("invalid write_versions")
    if not isinstance(record["votes"], list):
        raise TypeError("invalid sink votes")
    if path == "scaler":
        data = record["input"]
        if "signals" not in record["decision"]:
            raise ValueError("missing sink signals")
        if data["has_policy"] and (
            not isinstance(data["metrics"], list)
            or not all(
                isinstance(m[k], str) and m[k] for m in data["metrics"] for k in ("type", "target")
            )
        ):
            raise ValueError("invalid sink metrics")
    elif (
        "decision" in record
        or "input" in record
        or record["votes"]
        or any(
            v != "not_attempted"
            for k, v in stages.items()
            if k != "status" or path not in ("canary", "heal")
        )
    ):
        raise ValueError("unexpected decision or write on skipped path")
    metadata = pick(
        record,
        [
            *fields,
            "run",
            "instance",
            "seq",
            "dropped",
            "path",
            "at",
            "finished_at",
            "returned_error",
        ],
    )
    metadata["write_versions"] = versions
    return metadata


def inspect_trace(path, root=None):
    """Keep diagnostics by physical line. Invalid records never become model evidence."""
    report = {"issues": [], "records": []}
    seen = set()
    last = {}
    batches = {}
    for line, raw in enumerate(Path(path).read_bytes().splitlines(), 1):
        row = {
            "line": line,
            "build": None,
            "replayed_build": None,
            "status": "incomplete",
            "decision_match": None,
            "write_sequence_valid": None,
            "write_issues": [],
        }
        report["records"].append(row)
        try:
            r = json.loads(
                raw.decode("utf-8"),
                object_pairs_hook=_unique_fields,
                parse_constant=_invalid_constant,
            )
            build = r["build"]
            if not isinstance(build, str):
                raise TypeError("version")
            row["build"] = build
            if type(r["v"]) is not int or r["v"] != 1 or build not in TRACE_BUILDS:
                raise ValueError("version")
            instance = (r["run"], r["instance"])
            seq = r["seq"]
            dropped = r.get("dropped", 0)
            if type(dropped) is not int or dropped < 0:
                raise ValueError("invalid dropped count")
            if (
                not all(isinstance(i, str) and i for i in instance)
                or type(seq) is not int
                or seq < 0
            ):
                raise ValueError("identity")
            if (*instance, seq) in seen:
                raise ValueError("duplicate")
            seen.add((*instance, seq))
            stamp = ns(r["at"])
            native = build in NATIVE_BUILDS
            if native and instance not in last and seq > 1:
                report["issues"].append({"to": line, "reason": "sequence_gap"})
            if instance in last:
                old, prev, prevline = last[instance]
                if seq != old + 1 or stamp < prev:
                    report["issues"].append(
                        {
                            "from": prevline,
                            "to": line,
                            "reason": "out_of_order"
                            if seq <= old or stamp < prev
                            else "sequence_gap",
                        }
                    )
            last[instance] = seq, stamp, line
            if r.get("dropped", 0):
                report["issues"].append(
                    {"to": line, "reason": "queue_drops", "count": r["dropped"]}
                )
            stages = pick(r["result"], ["prewrite", "spec", "status"])
            if "timer" in r["result"]:
                stages["timer"] = r["result"]["timer"]
            if set(stages.values()) - {"not_attempted", "ok", "failed", "unknown"}:
                raise ValueError("write status")
            row["writes"] = stages
            row["failed"] = [k for k, v in stages.items() if v == "failed"]
            if native:
                row["sink"] = _sink_metadata(r, stages, stamp)
            if r["evaluated"] is False:
                row["status"] = "skipped"
                continue
            if r["evaluated"] is not True:
                raise ValueError("evaluated")
            decision = pick(r["decision"], ["action", "to", "reason_code", "timer_op"])
            if type(decision["to"]) is not int or not 0 <= decision["to"] < 2**31:
                raise ValueError("invalid decision.to")
            for field, allowed in {
                "action": {"ScaleUp", "ScaleDown", "None"},
                "reason_code": REASON_CODES,
                "timer_op": {"keep", "clear", "set"},
            }.items():
                if decision[field] not in allowed:
                    raise ValueError("invalid decision." + field)
            if "signals" in r["decision"]:
                signals = r["decision"]["signals"]
                if not isinstance(signals, dict) or not all(
                    k and type(v) is int and 0 <= v < 2**31 for k, v in signals.items()
                ):
                    raise ValueError("invalid decision.signals")
                decision["signals"] = signals
            row["recorded"] = decision
            item = snapshot(str(line), r, r["at"])
            valid, issues = check_writes(stages, decision, item)
            row["write_sequence_valid"] = valid
            row["write_issues"] = issues
            report["issues"].extend({"line": line, "reason": reason} for reason in issues)
            batches.setdefault(build, []).append(item)
            row["status"] = "validated"
        except (ValueError, KeyError, TypeError, OverflowError, AttributeError) as exc:
            report["issues"].append({"line": line, "reason": str(exc)})
    if root is None or not batches:
        return report
    sources = trace_sources(root, batches)
    for build, batch in batches.items():
        actual = replay(sources[build], batch, build=build)
        for item in batch:
            row = report["records"][int(item["id"]) - 1]
            row["replayed_build"] = build
            row["replayed"] = actual[item["id"]]
            row["diff"] = [k for k, val in row["recorded"].items() if row["replayed"][k] != val]
            row["decision_match"] = not row["diff"]
            row["status"] = "mismatch" if row["diff"] else "match"
    return report
