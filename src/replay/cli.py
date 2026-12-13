import argparse
import json
import subprocess
import sys
from pathlib import Path

from . import BASE, LOCAL
from .engine import inspect_trace, replay, snapshot
from .facts import describe
from .ingest import get_case, import_cases, load_cases, read, verify_sources
from .runners import Config, batch
from .views import CASES


def verify(root):
    from .grading import verify_engine

    checks = verify_sources(root)
    results = replay(
        root, [snapshot(v["id"], v["evidence"]) for v in load_cases() if v["id"][0] in "PE"]
    )
    verify_engine(results)
    return {"base": BASE, **checks, "results": results}


def execute(a):
    if a.command == "import":
        return import_cases()
    if a.command == "trace":
        return inspect_trace(a.path, a.upstream)
    if a.command == "verify":
        result = verify(a.upstream)
        if a.save:
            a.save.parent.mkdir(exist_ok=True, parents=True)
            a.save.write_text(
                json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n", "utf-8"
            )
        return result
    if a.command == "grade":
        from .grading import grade

        return grade(a.path, a.out, a.reviews)
    if a.command == "batch":
        cfg = Config(
            a.model, a.endpoint, timeout=a.timeout, input_usd=a.input_usd, output_usd=a.output_usd
        )
        batch(a.out, load_cases(), cfg, a.repeat)
        return {
            "output": str(a.out),
            "records": 54 * a.repeat,
            "model": cfg.model or "not_configured",
        }
    if a.command == "show":
        import_cases()
        view = get_case(a.case)
        if a.raw:
            return view
        if a.case.startswith("D"):
            return describe(view)
        return read(Path("reports/go.json"))["results"][a.case]
    if a.command == "serve":
        import uvicorn

        from .api import create_app

        uvicorn.run(create_app(Config(a.model, a.endpoint)), host="127.0.0.1", port=a.port)


def main():
    parser = argparse.ArgumentParser(prog="replay")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("import", help="verify and import the development cases into SQLite")
    show = sub.add_parser("show")
    show.add_argument("case", choices=CASES)
    show.add_argument("--raw", action="store_true")
    check = sub.add_parser("verify")
    check.add_argument("upstream", type=Path)
    check.add_argument("--save", type=Path)
    trace = sub.add_parser("trace")
    trace.add_argument("path", type=Path)
    trace.add_argument("--upstream", type=Path)
    app = sub.add_parser("serve")
    app.add_argument("--port", type=int, default=8765)
    run = sub.add_parser("batch")
    for command in (run, app):
        command.add_argument("--model", default="")
        command.add_argument("--endpoint", default=Config.endpoint)
    run.add_argument("--timeout", type=float, default=60)
    run.add_argument("--input-usd", type=float)
    run.add_argument("--output-usd", type=float)
    run.add_argument("--repeat", type=int, choices=(1, 3), default=1)
    run.add_argument("--out", type=Path, default=LOCAL / "attempts.jsonl")
    grade = sub.add_parser("grade")
    grade.add_argument("path", type=Path)
    grade.add_argument("--reviews", type=Path)
    grade.add_argument("--out", type=Path, default=LOCAL / "report")
    try:
        result = execute(parser.parse_args())
        if result is not None:
            print(json.dumps(result, ensure_ascii=False, indent=2))
    except subprocess.CalledProcessError as exc:
        sys.exit(exc.stdout or str(exc))
    except (ValueError, OSError, KeyError) as exc:
        sys.exit(str(exc))
