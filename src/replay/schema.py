"""Optional decoder constraints derived exclusively from messages sent to the model."""

import json

from .provenance import initial_refs


def obj(**fields):
    return {
        "type": "object",
        "properties": fields,
        "required": list(fields),
        "additionalProperties": False,
    }


def array(t, limit=6):
    return {"type": "array", "items": t, "maxItems": limit}


def policy_refs(messages):
    """Collect policy fields from the initial view and delivered evidence responses."""
    refs = initial_refs(messages)
    for message in messages[2:]:
        if message["role"] != "user":
            continue
        value = json.loads(message["content"])
        if value.get("status") != "ok":
            continue
        for name, entries in value.get("data", {}).items():
            refs.add(name)
            if name.startswith("votes[") and name.endswith("]"):
                refs.update(f"{name}.{k}" for k in entries[0])
    return sorted(refs)


def response_format(messages, field_refs=False):
    context = json.loads(messages[1]["content"])
    case = context["id"]
    text = {"type": "string", "minLength": 1}
    strings = array(text, 3)
    ref = {"enum": policy_refs(messages)} if field_refs and case[0] in "PE" else text
    prediction = (
        {"action": {"enum": ["None", "ScaleUp", "ScaleDown"]}, "to": {"type": "integer"}}
        if case.startswith("P")
        else {}
    )
    answer = obj(
        case={"const": case},
        verdict={"enum": ["answer", "insufficient"]},
        claims={**array(obj(text=text, refs={**array(ref, 10), "minItems": 1})), "minItems": 1},
        **prediction,
        missing=strings,
        limits=strings,
    )
    variants = [answer]
    if (
        "工具名" in messages[0]["content"]
        and len(messages) < 10
        and not json.loads(messages[-1]["content"]).get("final_required")
    ):

        def tool(name, args):
            variants.append(obj(tool={"const": name}, args=args))

        tool("evidence", obj(ids=array(text, 10)))
        if case.startswith("D"):
            tables = context["tables"]
            if tables:
                tool(
                    "timeline",
                    obj(kinds={**array({"enum": list(tables)}, len(tables)), "minItems": 1}),
                )
            if "metrics" in tables:
                tool("counter_delta", obj(pod=text, field=text))
            for p in context["evidence"]:
                if p["table"].endswith(".replicas"):
                    refs = [r[p["columns"].index("ref")] for r in p["rows"]]
                    trial = p["table"].split(".")[0]
                    tool(
                        "events_near",
                        obj(
                            trial={"const": trial},
                            anchors={**array({"enum": refs}, len(refs)), "minItems": 1},
                            radius_s={"type": "integer"},
                        ),
                    )
    schema = {"anyOf": variants} if len(variants) > 1 else answer
    return {
        "type": "json_schema",
        "json_schema": {"name": "replay", "strict": True, "schema": schema},
    }
