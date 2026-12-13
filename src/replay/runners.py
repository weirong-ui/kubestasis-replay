"""Case-local prompts and budgeted JSON conversations with a loopback model."""

import hashlib
import json
import re
import time
from dataclasses import asdict, dataclass
from urllib.parse import urlsplit

import httpx

from .tools import call
from .views import evidence_index, ns, project, resolve, rows

METHODS = ("direct", "retrieval", "tools")
PROMPT = """你在复盘 Kubernetes 控制器。只依据本题数据，用中文输出单个 JSON 对象，不用 Markdown。
格式 {"case":"本题编号","verdict":"answer 或 insufficient","claims":[{"text":"一个可核验事实","refs":["表名:行号"]}],"missing":[],"limits":[]}。
每个事实都需证据，连续行可用 表名:起行-止行，策略题可引用 input.current、votes[0]、known.to 或 policy 等路径。
预测题另给 action (None/ScaleUp/ScaleDown) 和整数 to。证据不足时仍报告已知事实并列出缺失观测。区分采样、决策、成功写入与因果。"""
TOOL_INFO = """可先返回 {"tool":"工具名","args":{...}}，每次一个，最多 4 次，也可直接给最终答案。
evidence(ids) 读取本题字段或行引用。"""
DRILL_TOOLS = """timeline(start?,end?,kinds?) 按 UTC 左闭右开查询，kinds 是表名数组。
counter_delta(pod,field,start?,end?) 使用完整 Pod 名和计数字段。
events_near(trial,anchors,radius_s=30) 仅用于遥测。trial 如 P2，anchors 为该轮副本行引用数组。"""


@dataclass(frozen=True)
class Config:
    model: str = ""
    endpoint: str = "http://127.0.0.1:11434/v1/chat/completions"
    max_input: int = 16000
    max_output: int = 1200
    timeout: float = 60
    input_usd: float | None = None
    output_usd: float | None = None

    def __post_init__(self):
        url = urlsplit(self.endpoint)
        if (
            url.scheme != "http"
            or url.hostname not in {"127.0.0.1", "::1"}
            or url.username
            or url.password
            or url.query
            or url.fragment
        ):
            raise ValueError("only loopback chat completion URLs are supported")
        if (
            not 0 < self.max_input <= 16000
            or not 0 < self.max_output <= 1200
            or not 0 < self.timeout <= 600
        ):
            raise ValueError("invalid budget")
        prices = (self.input_usd, self.output_usd)
        if any(v is not None for v in prices) and not all(
            v is not None and 0 <= v < 1e6 for v in prices
        ):
            raise ValueError("supply both USD prices per million tokens")


def compact(x):
    return json.dumps(x, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def terms(text):
    tokens = set(re.findall(r"[a-zA-Z0-9_]+|[\u4e00-\u9fff]", text.lower()))
    for w, alias in {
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
        if w in tokens:
            tokens.add(alias)
    return tokens


def chunks(v):
    data = list(rows(v))
    if not data:
        e = v["evidence"]
        inputs = e["input"]
        groups = [
            ("current", "min", "max"),
            ("window_s", "cooldown_s", "below_s", "last_scale_s"),
            ("hysteresis_pct", "step_pct"),
        ]
        return (
            [{"input": {k: inputs[k] for k in group}} for group in groups]
            + [{"ref": f"votes[{n}]", "value": vote} for n, vote in enumerate(e["votes"])]
            + ([{"known": e["known"]}] if "known" in e else [])
        )
    groups = {}
    for r in data:
        groups.setdefault(r["kind"], []).append(r)
    out = []
    for name, records in groups.items():
        for i in range(0, len(records), 10):
            part = records[i : i + 10]
            keys = [k for k in part[0] if k not in ("ref", "kind")]
            out.append(
                (
                    ns(part[0]["time"]),
                    {"table": name, "columns": keys, "rows": [[r[k] for k in keys] for r in part]},
                )
            )
    return [item for _, item in sorted(out, key=lambda x: x[0])]


def retrieve(v, parts):
    query = terms(v["question"])
    ranked = sorted(range(len(parts)), key=lambda i: -len(query & terms(compact(parts[i]))))
    return [parts[i] for i in sorted(ranked[:6])]


def size(messages):
    return len(compact(messages).encode("utf-8")) + 32 * len(messages)


def prepare(raw, method, limit):
    if method not in METHODS:
        raise ValueError(method)
    v = project(raw)
    e = v["evidence"]
    context = {k: v[k] for k in ("id", "task", "question")}
    context.update({k: e[k] for k in ("window", "policy", "definition") if k in e})
    context.update({k: {"starts_utc": e[k]["starts_utc"]} for k in ("P1", "P2", "P3") if k in e})
    parts = chunks(v)
    system = PROMPT
    if method == "retrieval":
        parts = retrieve(v, parts)
    if method == "tools":
        system += "\n" + TOOL_INFO
        if v["id"].startswith("D"):
            system += "\n" + DRILL_TOOLS
            context["tables"] = {p["table"]: p["columns"] for p in parts}
            parts = [
                p for p in parts if p["table"].endswith(".replicas") or p["table"] == "injection"
            ]
    context["evidence"] = parts
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": compact(context)},
    ]
    removed = 0
    while size(messages) > limit and parts:
        parts.pop()
        removed += 1
        messages[-1]["content"] = compact(context)
    return messages, removed


def validate(answer, v):
    if (
        not isinstance(answer, dict)
        or answer.get("case") != v["id"]
        or answer.get("verdict") not in ("answer", "insufficient")
    ):
        return "schema"
    if not all(isinstance(answer.get(k), list) for k in ("claims", "limits", "missing")):
        return "schema"
    if not all(isinstance(s, str) and s.strip() for s in answer["limits"] + answer["missing"]):
        return "schema"
    if answer["verdict"] == "insufficient" and not answer["missing"]:
        return "missing_gap"
    if v["id"].startswith("P") and (
        answer.get("action") not in ("None", "ScaleUp", "ScaleDown")
        or type(answer.get("to")) is not int
    ):
        return "schema"
    index = evidence_index(v)
    if not answer["claims"]:
        return "empty"
    for c in answer["claims"]:
        if (
            not isinstance(c, dict)
            or not isinstance(c.get("text"), str)
            or not c["text"].strip()
            or not isinstance(c.get("refs"), list)
        ):
            return "schema"
        if not c["refs"] or not all(isinstance(r, str) and resolve(index, r) for r in c["refs"]):
            return "citation"
    return "ok"


def request(cfg, messages, remaining, timeout):
    with httpx.Client(trust_env=False, timeout=timeout) as client:
        response = client.post(
            cfg.endpoint,
            json={
                "model": cfg.model,
                "temperature": 0,
                "messages": messages,
                "max_tokens": remaining,
                "response_format": {"type": "json_object"},
            },
        )
        response.raise_for_status()
        return response.json()


def attempt(raw, method, cfg, ask=request):
    view = project(raw)
    messages, removed = prepare(view, method, cfg.max_input)
    settings = asdict(cfg)
    settings.pop("endpoint")
    result = {
        "case": view["id"],
        "method": method,
        "config": settings,
        "truncated_chunks": removed,
        "input_tokens": 0,
        "output_tokens": 0,
        "calls": [],
        "turns": [],
        "cost_usd": None,
        "prompt_sha256": hashlib.sha256(compact(messages).encode()).hexdigest(),
    }
    started = time.monotonic()

    def run():
        if not cfg.model:
            return "not_configured"
        while True:
            elapsed = time.monotonic() - started
            remaining = cfg.max_output - result["output_tokens"]
            if size(messages) + result["input_tokens"] > cfg.max_input or remaining <= 0:
                return "budget"
            if elapsed >= cfg.timeout:
                return "timeout"
            response = ask(cfg, messages, remaining, cfg.timeout - elapsed)
            usage = response["usage"]
            inp, out = usage["prompt_tokens"], usage["completion_tokens"]
            if any(type(n) is not int or n < 0 for n in (inp, out)):
                return "invalid_usage"
            result["input_tokens"] += inp
            result["output_tokens"] += out
            result["turns"].append(
                {"input": inp, "output": out, "model": response.get("model", cfg.model)}
            )
            if time.monotonic() - started > cfg.timeout:
                return "timeout"
            if result["input_tokens"] > cfg.max_input or out > remaining:
                return "budget"
            content = response["choices"][0]["message"]["content"]
            try:
                obj = json.loads(content)
            except (json.JSONDecodeError, TypeError):
                return "invalid_json"
            if not isinstance(obj, dict) or "tool" not in obj:
                result["answer"] = obj
                return validate(obj, view)
            if method != "tools" or len(result["calls"]) >= 4:
                return "tool_budget"
            value = call(view, obj["tool"], obj.get("args", {}))
            info = {"name": obj["tool"], "args": obj.get("args", {}), "status": value["status"]}
            result["calls"].append(info)
            messages.append({"role": "assistant", "content": content})
            if len(result["calls"]) == 4:
                value["final_required"] = True
            messages.append({"role": "user", "content": compact(value)})
            if size(messages) + result["input_tokens"] > cfg.max_input:
                info["truncated"] = True
                messages[-1]["content"] = compact(
                    {"status": "result_too_large", "final_required": len(result["calls"]) == 4}
                )

    try:
        result["status"] = run()
    except (httpx.TimeoutException, TimeoutError):
        result["status"] = "timeout"
    except httpx.HTTPError:
        result["status"] = "model_error"
    except (KeyError, ValueError, IndexError, TypeError, OverflowError):
        result["status"] = "invalid_response"
    result["latency_ms"] = round(1000 * (time.monotonic() - started), 2)
    if result["turns"] and cfg.input_usd is not None:
        result["cost_usd"] = (
            result["input_tokens"] * cfg.input_usd + result["output_tokens"] * cfg.output_usd
        ) / 1e6
    return result


def batch(dest, views, cfg, repeats=1):
    from .ingest import KIT, digest

    if repeats not in (1, 3):
        raise ValueError("choose 1 or 3 repeats")
    manifest = digest(KIT / "manifest.json")
    cases = list(views)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open("x", encoding="utf-8") as f:
        for n in range(1, repeats + 1):
            for method in METHODS:
                for v in cases:
                    item = attempt(v, method, cfg)
                    item.update(repeat=n, manifest=manifest)
                    print(compact(item), file=f, flush=True)
