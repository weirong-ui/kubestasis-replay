"""Read-only checks of narrow, machine-verifiable propositions. No model or answer key."""

import json

from .views import ns


def _unique(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate field")
    return fields


def parse_answer(content):
    """Keep typed assertions, including wrong values, separate from abstentions."""
    if not isinstance(content, str):
        return None
    try:
        answer = json.loads(content, object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        return None
    if (
        type(answer) is not dict
        or set(answer) != {"verdict", "first_line", "elapsed_ms"}
        or answer["verdict"] not in ("answer", "insufficient")
        or type(answer["first_line"]) is not int
        or type(answer["elapsed_ms"]) is not int
    ):
        return None
    if answer["verdict"] == "insufficient" and (answer["first_line"], answer["elapsed_ms"]) != (
        -1,
        -1,
    ):
        return None
    return answer


def _read_prefix(source, result, target=None):
    """Compare the delivered prefix with a separately supplied trusted source."""
    if (
        not isinstance(source, dict)
        or not all(isinstance(source.get(k), str) and source[k] for k in ("run", "original"))
        or not isinstance(source.get("samples"), list)
        or not source["samples"]
    ):
        return None, "missing_source"
    if not isinstance(result, dict) or result.get("status") != "ok":
        return None, "tool_unavailable"
    if result.get("run") != source["run"]:
        return None, "wrong_run"
    samples = result.get("samples")
    if not isinstance(samples, list) or not samples:
        return None, "no_rows"
    try:
        start = ns(source.get("injection"))
    except (TypeError, ValueError):
        return None, "invalid_clock"
    expected = source["samples"]
    first = None
    previous = None
    for i, row in enumerate(samples):
        if (
            not isinstance(row, list)
            or len(row) != 3
            or type(row[0]) is not int
            or row[0] <= 0
            or not isinstance(row[2], str)
            or not row[2]
        ):
            return None, "invalid_row"
        if i >= len(expected) or (i and row[0] != expected[0][0] + i):
            return None, "non_contiguous"
        if row != expected[i]:
            return None, "source_conflict"
        line, time, holder = row
        try:
            stamp = ns(time)
        except (TypeError, ValueError):
            return None, "invalid_clock"
        if previous is not None and stamp <= previous:
            return None, "invalid_clock"
        previous = stamp
        if first is None and stamp >= start and holder != source["original"]:
            delta, remainder = divmod(stamp - start, 1_000_000)
            if remainder:
                return None, "sub_ms_precision"
            first = (line, delta)
        if target == line or (target is None and first is not None):
            return first, None
    return None, "row_not_found" if target is not None else "handoff_unobserved"


def solve(source, result):
    """Return a bounded fact from the tool prefix, or no answer if it cannot be checked."""
    value, _ = _read_prefix(source, result)
    return value


def verified_locator(source, result, content):
    """Post-hoc alternative: a model may suggest a line, never supply the arithmetic."""
    answer = parse_answer(content)
    if not answer or answer["verdict"] != "answer":
        return None
    value = solve(source, result)
    return value if value and answer["first_line"] == value[0] else None


def check_handoff(source, result, content):
    """Only verify the two reported integers. Missing evidence never grants permission."""
    answer = parse_answer(content)
    if not answer:
        return "invalid"
    if answer["verdict"] == "insufficient":
        return "abstained"
    value, issue = _read_prefix(source, result, answer["first_line"])
    if issue:
        return issue
    if value is None or answer["first_line"] != value[0]:
        return "wrong_first_line"
    if answer["elapsed_ms"] != value[1]:
        return "wrong_elapsed"
    return "verified"


def policy_conflicts(evidence, action, to):
    """Necessary conditions only. Do not reproduce the complete Go policy here."""
    x = evidence["input"]
    current = x["current"]
    valid = [v["want"] for v in evidence["votes"] if v["ok"]]
    if type(to) is not int or action not in ("ScaleDown", "ScaleUp", "None"):
        return ["invalid_prediction"]
    conflicts = []
    direction = "ScaleUp" if to > current else "ScaleDown" if to < current else "None"
    if action != direction:
        conflicts.append("direction")
    if to != current and not x["min"] <= to <= x["max"]:
        conflicts.append("limits")
    if not valid:
        if to != current:
            conflicts.append("abstained_signals")
        return conflicts
    desired = min(x["max"], max(x["min"], max(valid)))
    if not min(current, desired) <= to <= max(current, desired):
        conflicts.append("demand")
    if to < current:
        if x["window_s"] and (x["below_s"] is None or x["below_s"] < x["window_s"]):
            conflicts.append("window")
        if x["last_scale_s"] is not None and x["last_scale_s"] < x["cooldown_s"]:
            conflicts.append("cooldown")
        if current - to > max(1, (current * x["step_pct"] + 99) // 100):
            conflicts.append("step")
    return conflicts
