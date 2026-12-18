"""Local read-only replay and model API. Only pre-bound development cases are exposed."""

import subprocess
import sys
from collections import OrderedDict
from pathlib import Path
from typing import Literal
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, ConfigDict, Field

from . import BASE, KIT, LOCAL
from .audit import load_archive
from .facts import describe, event_windows
from .ingest import digest, get_case, import_cases, read
from .provenance import initial_refs
from .runners import METHODS, Config, attempt, prepare
from .studies import CASE_LABELS, LEGEND, METHOD_NAMES, PUBLISHED, published_study
from .views import CASES, RUNS, evidence_index, link, ns, rows, window

WEB = Path(__file__).parent / "web"
TEMPLATES = Jinja2Templates(directory=WEB)
TITLES = [
    "节点状态与决策",
    "节点状态与决策",
    "分区后的接管",
    "执行区间重叠",
    "HA 采样统计",
    "写入结果",
    "HPA 失败事件",
    "两轮遥测对照",
]
LABELS = {k: t for k, t in zip(list(CASES)[:8], TITLES, strict=True)}
LABELS.update({k: ("决策预测" if k[0] == "P" else "策略解释") for k in RUNS["Decide"]})


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ImportRequest(Body):
    package: Literal["dev-v0.1"] = "dev-v0.1"


class AnswerRequest(Body):
    case_id: str
    method: Literal["direct", "retrieval", "tools"]
    max_input: int = Field(16000, gt=0, le=16000)
    max_output: int = Field(1200, gt=0, le=1200)


class EvalRequest(Body):
    batch_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    manifest: str


def trace(view):
    records = sorted(rows(view), key=lambda r: ns(r["time"]))
    lo, hi = window(view["evidence"])
    for r in records:
        r["link"] = link(view["id"], r)
        r["inside"] = lo <= ns(r["time"]) < hi
        r["display"] = " · ".join(
            f"{key}={val}"
            for key, val in r.items()
            if key not in {"ref", "line", "kind", "time", "inside", "link"}
        )
    return records


def chart(records):
    series = [r for r in records if "decisions_total" in r and r["inside"]]
    if not series:
        return None
    lo, hi = [ns(r["time"]) for r in (series[0], series[-1])]
    vals = [int(r["decisions_total"]) for r in series]
    points = []
    for r, val in zip(series, vals, strict=True):
        x = 44 + 632 * (ns(r["time"]) - lo) / max(hi - lo, 1)
        y = 126 - 104 * (val - min(vals)) / max(max(vals) - min(vals), 1)
        points.append(
            {
                "x": round(x, 2),
                "y": round(y, 2),
                "value": val,
                "ref": r["ref"],
                "time": r["time"][11:-1],
            }
        )
    return {
        "points": points,
        "levels": range(min(vals), max(vals) + 1),
        "pod": series[0]["pod"].split("-")[-1],
    }


def coverage(view, config):
    available = {r["ref"] for r in rows(view)}
    groups = []
    for method, label in zip(METHODS, ("直接阅读", "检索增强", "工具调用"), strict=True):
        messages, removed = prepare(view, method, config.max_input, config.ranker)
        refs = available & initial_refs(messages)
        groups.append({"method": method, "label": label, "refs": sorted(refs), "removed": removed})
    return groups


def create_app(config=None, db=LOCAL / "views.sqlite", archive=None):
    config = config or Config()
    if archive and config.model:
        raise ValueError("use --attempts for offline playback or --model for live inference")
    preview, past = load_archive(archive) if archive else (config, {})
    published = {
        name: label
        for name, (label, folder) in PUBLISHED.items()
        if not archive and not config.model and (folder / "metadata.json").is_file()
    }
    import_cases(db)
    app = FastAPI(title="KubeStasis Replay", version="0.3.0")
    app.mount("/static", StaticFiles(directory=WEB), name="assets")
    answers = OrderedDict()
    go = read(Path("reports/go.json"))
    if go["base"] != BASE:
        raise ValueError("unexpected Go baseline")

    def lookup(cid):
        if cid not in CASES:
            raise HTTPException(404, "unknown case")
        return get_case(cid, db)

    def study_data(name):
        if name not in published:
            raise HTTPException(404, "unknown study")
        return published_study(PUBLISHED[name][1])

    @app.get("/study")
    def study_page(request: Request, study: str = "dev", record: str = ""):
        data = study_data(study)
        if record and record not in data["records"]:
            raise HTTPException(404, "unknown study record")
        return TEMPLATES.TemplateResponse(
            request=request,
            name="study.html",
            context={
                **data,
                "study": study,
                "studies": published,
                "legend": LEGEND,
                "methods": METHOD_NAMES,
                "titles": CASE_LABELS,
                "current": record or next(iter(data["selected"]), next(iter(data["records"]))),
                "counterpart": next((key for key in published if key != study), None),
                "decisions": {
                    cid: go["results"][cid] for cid in data["questions"] if cid.startswith("P")
                },
            },
        )

    @app.get("/")
    def index(request: Request, case: str = "D01", attempt: str = "", study: str = ""):
        view = lookup(case)
        records = trace(view)
        choices = past.get(case, {})
        plan = preview
        if study:
            data = study_data(study)
            plan = data["config"]
            choices = {
                k.rsplit("/", 1)[0]: v
                for k, v in data["selected"].items()
                if k.endswith("/" + case)
            }
            if not choices:
                raise HTTPException(404, "no published example for this case")
        if attempt and attempt not in choices:
            raise HTTPException(404, "unknown attempt for this case")
        selected = attempt or next(iter(choices), "")
        saved = choices.get(selected)
        if saved and "observed" in saved:
            available = {r["ref"] for r in records}
            saved = {
                **saved,
                "observed_rows": sorted(available.intersection(saved["observed"])),
            }
        return TEMPLATES.TemplateResponse(
            request=request,
            name="index.html",
            context={
                "v": view,
                "cid": case,
                "run": CASES[case],
                "runs": RUNS,
                "labels": LABELS,
                "report": describe(view) if case.startswith("D") else None,
                "go": go["results"].get(case),
                "records": records,
                "chart": chart(records),
                "windows": event_windows(view),
                "base": BASE[:7],
                "model": config.model,
                "coverage": coverage(view, plan) if records else [],
                "ranker": "BM25" if plan.ranker == "bm25" else "词项重合",
                "archive": bool(archive or study),
                "archive_model": plan.model,
                "studies": published,
                "study": study,
                "choices": choices,
                "saved": saved,
                "selected": selected,
                "sources": list(dict.fromkeys(r["kind"] for r in records)),
                "fields": evidence_index(view) if not records else {},
            },
        )

    @app.get("/cases/{cid}")
    def case_view(cid: str):
        return lookup(cid)

    @app.post("/runs/import")
    def ingest(data: ImportRequest):
        return import_cases(db)

    @app.post("/answers")
    def answer(data: AnswerRequest):
        from dataclasses import replace

        view = lookup(data.case_id)
        result = attempt(
            view, data.method, replace(config, max_input=data.max_input, max_output=data.max_output)
        )
        result["answer_id"] = uuid4().hex
        if result["status"] == "ok":
            refs = list(dict.fromkeys(ref for c in result["answer"]["claims"] for ref in c["refs"]))
            answers[result["answer_id"]] = (data.case_id, refs, result.get("queries", {}))
            while len(answers) > 100:
                answers.popitem(last=False)
        return result

    @app.get("/answers/{key}/evidence")
    def cited(key: str):
        if key not in answers:
            raise HTTPException(404, "unknown or expired answer")
        cid, refs, queries = answers[key]
        index = evidence_index(lookup(cid))
        index.update(queries)
        from .views import resolve

        return {"case": cid, "data": {ref: resolve(index, ref) for ref in refs}}

    @app.post("/evaluations")
    def evaluate(request: Request, data: EvalRequest):
        if not request.client or request.client.host not in ("127.0.0.1", "::1"):
            raise HTTPException(403, "loopback only")
        if data.manifest != digest(KIT / "manifest.json"):
            raise HTTPException(409, "manifest mismatch")
        path = LOCAL / (data.batch_id + ".jsonl")
        if not path.is_file():
            raise HTTPException(404, "unknown batch")
        out = LOCAL / "reports" / data.batch_id
        proc = subprocess.run(
            [sys.executable, "-m", "replay", "grade", str(path), "--out", str(out)],
            capture_output=True,
            timeout=90,
            check=False,
        )
        if proc.returncode:
            raise HTTPException(422, "invalid batch")
        return {"batch_id": data.batch_id, "report": (out / "report.md").read_text("utf-8")}

    return app
