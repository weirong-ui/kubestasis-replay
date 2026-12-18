"""Track evidence in the actual wire payload, never in text written by the model."""

import hashlib
import json

from .views import evidence_index, resolve

PROTOCOL = "replay-v0.2"


def compact(x):
    return json.dumps(x, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def fingerprint(obj):
    return hashlib.sha256(compact(obj).encode()).hexdigest()


def initial_refs(messages):
    context = json.loads(messages[1]["content"])
    seen = {key for key in ("policy", "definition", "window") if key in context}
    for trial in ("P1", "P2", "P3"):
        if trial in context:
            seen.add(trial + ".starts_utc")
            if "failures_events" in context[trial]:
                seen.add(trial + ".failures_events")
    for chunk in context["evidence"]:
        if "table" in chunk:
            i = chunk["columns"].index("line")
            seen.update(f"{chunk['table']}:{r[i]}" for r in chunk["rows"])
        elif "ref" in chunk:
            name = chunk["ref"]
            seen.add(name)
            seen.update(f"{name}.{k}" for k in chunk["value"])
        else:
            for field, values in chunk.items():
                seen.update(f"{field}.{k}" for k in values)
    return seen


def returned_refs(view, value):
    """Only count rows and fields carried in the returned object, not its arguments."""
    seen = set()
    if value["status"] != "ok":
        return seen
    if "columns" in value:
        return {row[value["columns"].index("ref")] for row in value["rows"]}
    for key in ("rows", "events"):
        seen.update(r["ref"] for r in value.get(key, []))
    for key in ("first", "last"):
        if key in value:
            seen.add(value[key]["ref"])
    if "query_id" in value:
        seen.add(value["query_id"])
    if "data" in value:
        index = evidence_index(view)
        for name, entries in value["data"].items():
            if name in index:
                seen.add(name)
                if name.startswith("votes[") and name.endswith("]"):
                    seen.update(f"{name}.{k}" for k in entries[0])
            else:
                seen.update(entry["ref"] for entry in entries)
    return seen


def citation_status(answer, view, observed=None, queries=None):
    all_refs = evidence_index(view)
    if queries:
        all_refs.update(queries)
    visible = all_refs if observed is None else {k: all_refs[k] for k in observed if k in all_refs}
    for c in answer["claims"]:
        if not c["refs"] or not all(isinstance(r, str) and resolve(all_refs, r) for r in c["refs"]):
            return "citation"
        if any(not resolve(visible, r) for r in c["refs"]):
            return "citation_not_observed"
    return "ok"
