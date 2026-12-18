"""Read-only operations over a single pre-projected view."""

import hashlib
import itertools
import json

from .views import evidence_index, ns, resolve, rows, window


def unavailable(reason="no_data"):
    return {"status": "unavailable", "reason": reason}


def timeline(view, start=None, end=None, kinds=None):
    if kinds is not None and (
        not isinstance(kinds, list) or not all(isinstance(k, str) for k in kinds)
    ):
        raise ValueError("kinds must be an array of strings")
    lo, hi = window(view["evidence"])
    if start is not None:
        lo = max(lo, ns(start))
    if end is not None:
        hi = min(hi, ns(end))
    records = []
    previous = {}
    for row in rows(view):
        key = row["kind"]
        if kinds is not None and key not in kinds:
            continue
        stamp = ns(row["time"])
        if lo <= stamp < hi:
            stream = (key, row.get("pod"))
            prev = previous.get(stream)
            row["interval_s"] = None if prev is None else (stamp - prev) / 1e9
            previous[stream] = stamp
            records.append(row)
    if not records:
        return unavailable()
    return {"status": "ok", "rows": sorted(records, key=lambda r: ns(r["time"]))}


def counter_delta(view, pod, field, start=None, end=None, max_gap_s=None):
    if field not in {"decisions_total", "scaleup_total"}:
        return unavailable("field")
    series = timeline(view, start, end, ["metrics"]).get("rows", [])
    series = [r for r in series if r["pod"] == pod and field in r]
    if len(series) < 2:
        return unavailable("insufficient_samples")
    gaps = [r["interval_s"] for r in series if r["interval_s"] is not None]
    result = {
        "first": series[0],
        "last": series[-1],
        "count": len(series),
        "max_interval_s": max(gaps),
    }
    if min(gaps) <= 0:
        return {**result, **unavailable("out_of_order")}
    if any(int(a[field]) > int(b[field]) for a, b in itertools.pairwise(series)):
        return {**result, **unavailable("reset")}
    if max_gap_s is not None and max(gaps) > max_gap_s:
        return {**result, **unavailable("gap")}
    return {**result, "status": "ok", "delta": int(series[-1][field]) - int(series[0][field])}


def nearby_offsets(stamp_ns, anchors_ns, radius_s):
    """Keep signed offsets to every matching anchor, including both endpoints."""
    return {
        key: delta / 1e9
        for key, at in anchors_ns.items()
        if abs(delta := stamp_ns - at) <= radius_s * 1e9
    }


def failure_gap(stream):
    """An empty file is evidence of zero only with an explicit matching source count."""
    if "failures" not in stream:
        return "missing_failures"
    rows = stream["failures"]["rows"]
    count = stream.get("failures_events")
    if count is not None and count != len(rows):
        return "failure_count_mismatch"
    if not rows and count is None:
        return "unconfirmed_empty"
    return None


def events_near(view, trial, anchors, radius_s=30):
    if trial not in ("P1", "P2", "P3") or trial not in view["evidence"]:
        return unavailable()
    if (
        not isinstance(anchors, list)
        or not anchors
        or type(radius_s) not in (int, float)
        or not 0 <= radius_s <= 3600
    ):
        raise ValueError("invalid event window")
    if reason := failure_gap(view["evidence"][trial]):
        return unavailable(reason)
    index = {r["ref"]: r for r in rows(view)}
    if any(k not in index or index[k]["kind"] != trial + ".replicas" for k in anchors):
        return unavailable("anchor")
    anchors_ns = {key: ns(index[key]["time"]) for key in anchors}
    matches = []
    for r in index.values():
        if r["kind"] != trial + ".failures":
            continue
        near = nearby_offsets(ns(r["time"]), anchors_ns, radius_s)
        if near:
            matches.append({**r, "offset_s": near})
    checked = sum(r["kind"] == trial + ".failures" for r in index.values())
    summary = {
        "case": view["id"],
        "trial": trial,
        "anchors": sorted(set(anchors)),
        "radius_s": radius_s,
        "checked": checked,
        "count": len(matches),
        "hits": [r["ref"] for r in matches],
    }
    source_rows = [r for r in index.values() if r["kind"] == trial + ".failures"]
    fingerprint = json.dumps(
        [summary, matches, source_rows], sort_keys=True, separators=(",", ":")
    ).encode()
    query_id = "query:" + hashlib.sha256(fingerprint).hexdigest()[:16]
    return {
        "status": "ok",
        "events": matches,
        "count": len(matches),
        "query_id": query_id,
        "summary": summary,
    }


def evidence(view, ids):
    index = evidence_index(view)
    if not isinstance(ids, list) or not 1 <= len(ids) <= 32:
        return unavailable("ids")
    data = {k: resolve(index, k) for k in ids}
    return {"status": "ok", "data": data} if all(data.values()) else unavailable()


def call(view, name, args):
    allowed = {"evidence": evidence}
    if view["id"].startswith("D"):
        allowed.update(timeline=timeline, counter_delta=counter_delta, events_near=events_near)
    if not isinstance(name, str) or name not in allowed or not isinstance(args, dict):
        return unavailable("operation")
    try:
        return allowed[name](view, **args)
    except (TypeError, ValueError, KeyError, OverflowError, AttributeError):
        return {"status": "invalid_arguments"}
