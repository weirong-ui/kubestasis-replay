"""Case-local prompts and budgeted JSON conversations with a loopback model."""

import json
import time
from dataclasses import asdict, dataclass
from urllib.parse import urlsplit

import httpx

from .provenance import PROTOCOL, citation_status, compact, fingerprint, initial_refs, returned_refs
from .retrieval import overlap, retrieve
from .schema import response_format
from .tools import call
from .views import ns, project, rows

METHODS = ("direct", "retrieval", "tools")
SUITES = {"dev": "DPE", "policy": "PE", "history": "D"}
PROMPT = """你在复盘 Kubernetes 控制器。只依据本轮实际收到的数据，用中文输出单个 JSON 对象，不用 Markdown。
格式 {"case":"本题编号","verdict":"answer 或 insufficient","claims":[{"text":"一个可核验事实","refs":["表名:行号"]}],"missing":[],"limits":[]}。
只引用本轮收到的行号或字段。每条 claim 写一个事实，refs 填字符串数组。从 ref 列原样复制行标识，例如 ["samples:12","samples:15"]。只有连续可见的多行才可用 表名:首行-末行。策略题可引用 input.current、votes[0]、known.to 或 policy 等路径。
预测题另给 action (None/ScaleUp/ScaleDown) 和整数 to。先代入数字推算，给出简短依据。可答用 answer。无法确认时用 insufficient，仍报告已知事实并在 missing 中写明所缺观测。limits 写出结论边界。区分采样、决策、成功写入与因果。"""
TOOL_INFO = """可先返回 {"tool":"工具名","args":{...}}，每次一个，最多 4 次。只有收到工具结果后才能引用其中的行。
evidence(ids) 读取本题字段或行引用。"""
DRILL_TOOLS = """先选工具取证，证据足够就回答，不重复相同调用。timeline(start?,end?,kinds?) 按 UTC 左闭右开查询，kinds 是 tables 中的表名数组。
counter_delta(pod,field,start?,end?) 使用完整 Pod 名和计数字段。
events_near(trial,anchors,radius_s=30) 仅用于遥测。trial 如 P2，anchors 为该轮副本下降点的行引用数组。查询计数（包括零次）引用返回的 query_id，不能推定未返回的行。"""


@dataclass(frozen=True)
class Config:
    model: str = ""
    endpoint: str = "http://127.0.0.1:11434/v1/chat/completions"
    max_input: int = 16000
    max_output: int = 1200
    timeout: float = 60
    input_usd: float | None = None
    output_usd: float | None = None
    ranker: str = "overlap"
    model_sha256: str = ""
    backend: str = ""
    structured: bool = False
    field_refs: bool = False

    def __post_init__(self):
        if (
            type(self.structured) is not bool
            or any(type(n) is not int for n in (self.max_input, self.max_output))
            or type(self.timeout) not in (int, float)
            or not all(isinstance(s, str) for s in (self.model, self.backend, self.model_sha256))
        ):
            raise ValueError("invalid model configuration")
        if type(self.field_refs) is not bool or (self.field_refs and not self.structured):
            raise ValueError("field references require --structured")
        if self.ranker not in ("overlap", "bm25"):
            raise ValueError("invalid ranker")
        if self.model_sha256 and (
            len(self.model_sha256) != 64
            or any(c not in "0123456789abcdef" for c in self.model_sha256)
        ):
            raise ValueError("expected a lowercase SHA-256 digest")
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
            type(v) in (float, int) and 0 <= v < 1e6 for v in prices
        ):
            raise ValueError("supply both USD prices per million tokens")


def chunks(v):
    data = list(rows(v))
    if "input" in v["evidence"]:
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
            keys = [k for k in part[0] if k not in ("ref", "kind")] + ["ref"]
            out.append(
                (
                    ns(part[0]["time"]),
                    {"table": name, "columns": keys, "rows": [[r[k] for k in keys] for r in part]},
                )
            )
    return [item for _, item in sorted(out, key=lambda x: x[0])]


def size(messages):
    return len(compact(messages).encode("utf-8")) + 32 * len(messages)


def prepare(raw, method, limit, ranker="overlap"):
    if method not in METHODS:
        raise ValueError(method)
    v = project(raw)
    e = v["evidence"]
    context = {k: v[k] for k in ("id", "task", "question")}
    context.update({k: e[k] for k in ("window", "policy", "definition") if k in e})
    for trial in ("P1", "P2", "P3"):
        if trial in e:
            context[trial] = {
                k: e[trial][k] for k in ("starts_utc", "failures_events") if k in e[trial]
            }
    parts = chunks(v)
    system = PROMPT
    if "input" in e:
        system += "\ncurrent 是当前副本数，want 是建议副本数。below_s 是持续低负载秒数，last_scale_s 是距上次伸缩的秒数。所有规则以 policy 为准，保持时 action 为 None，to 等于 current。"
    if method == "retrieval":
        parts = {"bm25": retrieve, "overlap": overlap}[ranker](v, parts)
    if method == "tools":
        system += "\n" + TOOL_INFO
        if v["id"].startswith("D"):
            system += "\n" + DRILL_TOOLS
            context["tables"] = {p["table"]: p["columns"] for p in parts}
            if any(k.endswith(".replicas") for k in context["tables"]):
                system += '\n需要事件统计时使用 {"tool":"events_near","args":{"trial":"批次","anchors":["批次.replicas:行号"],"radius_s":30}}，每个批次一次。'
            else:
                system += "\n先用 timeline 查询相关表。可在 kinds 数组中一次选择多张表。"
            parts = [
                p for p in parts if p["table"].endswith(".replicas") or p["table"] == "injection"
            ]
    # Keep the change points for all trials even under a prefix budget.
    if len([p for p in parts if p.get("table", "").endswith(".replicas")]) > 1:
        parts.sort(key=lambda part: not part.get("table", "").endswith(".replicas"))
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


def validate(answer, v, observed=None, queries=None):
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
    return citation_status(answer, v, observed, queries)


def reject_constant(value):
    raise ValueError("non-finite JSON number: " + value)


def output_format(cfg, messages):
    return response_format(messages, cfg.field_refs) if cfg.structured else {"type": "json_object"}


def request(cfg, messages, remaining, timeout):
    with httpx.Client(trust_env=False, timeout=timeout) as client:
        response = client.post(
            cfg.endpoint,
            json={
                "model": cfg.model,
                "temperature": 0,
                "messages": messages,
                "max_tokens": remaining,
                "response_format": output_format(cfg, messages),
            },
        )
        response.raise_for_status()
        return response.json()


def attempt(raw, method, cfg, ask=request, *, clock=time.monotonic):
    view = project(raw)
    messages, removed = prepare(view, method, cfg.max_input, cfg.ranker)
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
        "protocol": PROTOCOL,
        "prompt_sha256": fingerprint(messages),
        "observed_refs": [],
        "queries": {},
        "initial_refs": sorted(initial_refs(messages)),
    }
    observed = set()
    pending = initial_refs(messages)
    started = clock()

    def run():
        if not cfg.model:
            return "not_configured"
        while True:
            elapsed = clock() - started
            remaining = cfg.max_output - result["output_tokens"]
            if size(messages) + result["input_tokens"] > cfg.max_input or remaining <= 0:
                return "budget"
            if elapsed >= cfg.timeout:
                return "timeout"
            request_hash = fingerprint(
                {
                    "messages": messages,
                    "format": output_format(cfg, messages),
                    "max_tokens": remaining,
                    "temperature": 0,
                }
            )
            response = ask(cfg, messages, remaining, cfg.timeout - elapsed)
            observed.update(pending)
            result["observed_refs"] = sorted(observed)
            if result["calls"]:
                previous = result["calls"][-1]
                previous["delivered"] = True
                if "query_id" in previous and not previous.get("truncated"):
                    result["queries"][previous["query_id"]] = previous["summary"]
            usage = response["usage"]
            inp, out = usage["prompt_tokens"], usage["completion_tokens"]
            if any(type(n) is not int or n < 0 for n in (inp, out)):
                return "invalid_usage"
            result["input_tokens"] += inp
            result["output_tokens"] += out
            result["turns"].append(
                {
                    "input": inp,
                    "output": out,
                    "model": response.get("model", cfg.model),
                    "request_sha256": request_hash,
                    "refs": sorted(pending),
                }
            )
            if clock() - started > cfg.timeout:
                return "timeout"
            if result["input_tokens"] > cfg.max_input or out > remaining:
                return "budget"
            content = response["choices"][0]["message"]["content"]
            result["turns"][-1]["content"] = content
            try:
                obj = json.loads(content, parse_constant=reject_constant)
            except (ValueError, TypeError):
                return "invalid_json"
            if not isinstance(obj, dict) or "tool" not in obj:
                result["answer"] = obj
                return validate(obj, view, observed, result["queries"])
            if method != "tools" or len(result["calls"]) >= 4:
                return "tool_budget"
            repeated = any(
                c["name"] == obj["tool"] and c["args"] == obj.get("args", {})
                for c in result["calls"]
            )
            if repeated:
                value = {
                    "status": "duplicate",
                    "reason": "已查询过相同参数，请根据已收到的证据作答。",
                    "final_required": True,
                }
            else:
                value = call(view, obj["tool"], obj.get("args", {}))
            if "rows" in value:
                # Send field names once. The ref column includes the source table and line.
                columns = list(
                    dict.fromkeys(k for r in value["rows"] for k in r if k not in ("line", "kind"))
                )
                value = {
                    "status": "ok",
                    "columns": columns,
                    "rows": [[r.get(k) for k in columns] for r in value["rows"]],
                }
            info = {"name": obj["tool"], "args": obj.get("args", {}), "status": value["status"]}
            info.update(delivered=False, result_sha256=fingerprint(value))
            if "query_id" in value:
                info.update(query_id=value["query_id"], summary=value["summary"])
            result["calls"].append(info)
            messages.append({"role": "assistant", "content": content})
            tables = set(json.loads(messages[1]["content"]).get("tables", {}))
            covered = {
                entry["summary"]["trial"]
                for entry in result["calls"]
                if entry.get("summary") and not entry.get("truncated")
            }
            trials = {table.split(".")[0] for table in tables if table.endswith(".replicas")}
            args = obj.get("args", {})
            all_tables = (
                obj["tool"] == "timeline"
                and value["status"] == "ok"
                and set(args.get("kinds") or []) == tables
                and not ({"start", "end"} & args.keys())
            )
            if len(result["calls"]) == 4 or all_tables or (trials and trials <= covered):
                value["final_required"] = True
            if value.get("final_required"):
                value["instruction"] = (
                    "现在给出最终回答。根据已收到的证据说明能确认的事实和缺口，不再重复提问。"
                )
            messages.append({"role": "user", "content": compact(value)})
            if size(messages) + result["input_tokens"] > cfg.max_input:
                info["truncated"] = True
                messages[-1]["content"] = compact(
                    {"status": "result_too_large", "final_required": len(result["calls"]) == 4}
                )

            sent = json.loads(messages[-1]["content"])
            info["sent_sha256"] = fingerprint(sent)
            pending.clear()
            pending.update(returned_refs(view, sent))
            info["refs"] = sorted(pending)

    try:
        result["status"] = run()
    except (httpx.TimeoutException, TimeoutError):
        result["status"] = "timeout"
    except httpx.HTTPError:
        result["status"] = "model_error"
    except (KeyError, ValueError, IndexError, TypeError, OverflowError):
        result["status"] = "invalid_response"
    result["latency_ms"] = round(1000 * (clock() - started), 2)
    if result["turns"] and cfg.input_usd is not None:
        result["cost_usd"] = (
            result["input_tokens"] * cfg.input_usd + result["output_tokens"] * cfg.output_usd
        ) / 1e6
    return result


def _check_prefix(data, jobs, cfg, manifest, suite, repeats):
    from .audit import verify_attempt
    from .records import decode_line

    lines = data.splitlines()
    if not lines or len(lines) >= len(jobs):
        raise ValueError("resume requires a non-empty unfinished batch")
    expected = asdict(cfg)
    expected.pop("endpoint")
    for i, line in enumerate(lines):
        item = decode_line(line)
        n, method, view = jobs[i]
        if i == 0:
            plan = {k: item[k] for k in ("suite", "planned_repeats") if k in item}
        if (
            item.get("suite", "dev") != suite
            or item.get("planned_repeats", repeats) != repeats
            or {k: item[k] for k in ("suite", "planned_repeats") if k in item} != plan
            or type(item.get("repeat")) is not int
            or item["repeat"] != n
            or item.get("method") != method
            or item.get("case") != view["id"]
            or item.get("manifest") != manifest
        ):
            raise ValueError(f"unexpected resume entry at line {i + 1}")
        # v0.2 batches before the optional field constraint omit this disabled flag.
        if i == 0 and not cfg.field_refs and "field_refs" not in item["config"]:
            expected.pop("field_refs")
        if item["config"] != expected:
            raise ValueError(f"resume configuration mismatch at line {i + 1}")
        messages, _ = prepare(view, method, cfg.max_input, cfg.ranker)
        if item.get("prompt_sha256") != fingerprint(messages) or verify_attempt(item, view) in (
            "untraceable",
            "trace_mismatch",
        ):
            raise ValueError(f"unverifiable resume entry at line {i + 1}")
    return len(lines), expected, plan


def batch(dest, views, cfg, repeats=1, resume_from=None, suite="dev"):
    from .ingest import KIT, digest

    if type(repeats) is not int or repeats not in (1, 3):
        raise ValueError("choose 1 or 3 repeats")
    if suite not in SUITES:
        raise ValueError("unknown suite")
    manifest = digest(KIT / "manifest.json")
    cases = [v for v in views if v["id"][0] in SUITES[suite]]
    jobs = [(n, m, v) for n in range(1, repeats + 1) for m in METHODS for v in cases]
    data = b""
    start, settings = 0, None
    plan = {"suite": suite, "planned_repeats": repeats}
    if resume_from is not None:
        data = resume_from.read_bytes()
        start, settings, plan = _check_prefix(data, jobs, cfg, manifest, suite, repeats)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open("xb") as f:
        if data:
            f.write(data)
            if not data.endswith(b"\n"):
                f.write(b"\n")
            f.flush()
        for n, method, view in jobs[start:]:
            item = attempt(view, method, cfg)
            if settings is not None:
                item["config"] = settings
            item.update(repeat=n, manifest=manifest, **plan)
            f.write(compact(item).encode("utf-8") + b"\n")
            f.flush()
    return {"records": len(jobs), "resumed": start}
