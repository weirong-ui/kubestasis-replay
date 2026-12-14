"""Optional local decoder constraint. Only structure is constrained, never answers or sources."""

import json


def obj(**fields):
    return {
        "type": "object",
        "properties": fields,
        "required": list(fields),
        "additionalProperties": False,
    }


def array(t, limit=6):
    return {"type": "array", "items": t, "maxItems": limit}


def response_format(messages):
    context = json.loads(messages[1]["content"])
    case = context["id"]
    text = {"type": "string", "minLength": 1}
    strings = array(text, 3)
    prediction = (
        {"action": {"enum": ["None", "ScaleUp", "ScaleDown"]}, "to": {"type": "integer"}}
        if case.startswith("P")
        else {}
    )
    answer = obj(
        case={"const": case},
        verdict={"enum": ["answer", "insufficient"]},
        claims={**array(obj(text=text, refs={**array(text, 10), "minItems": 1})), "minItems": 1},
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
            tool(
                "timeline", obj(kinds={**array({"enum": list(tables)}, len(tables)), "minItems": 1})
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
