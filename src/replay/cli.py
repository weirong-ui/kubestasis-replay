import argparse
import json
import subprocess
import sys
from pathlib import Path

from . import BASE, LOCAL
from .engine import inspect_trace, replay, snapshot
from .facts import describe
from .ingest import get_case, import_cases, load_cases, read, verify_sources
from .runners import SUITES, Config, batch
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
    if a.command == "check-handoff":
        from .handoff_study import sources, tool_result
        from .trust import check_handoff, solve

        source = next(sources())
        result = tool_result(source, a.condition)
        claim = {"verdict": "answer", "first_line": a.line, "elapsed_ms": a.ms}
        status = check_handoff(source, result, json.dumps(claim))
        fact = solve(source, result)
        return {
            "case": source["run"],
            "claim": claim,
            "status": status,
            "computed": {"first_line": fact[0], "elapsed_ms": fact[1]} if fact else None,
        }
    if a.command == "trust-study":
        from .trust_study import render

        report = render(a.upstream)
        if a.out:
            a.out.parent.mkdir(parents=True, exist_ok=True)
            a.out.write_text(report, "utf-8", newline="\n")
            return {"output": str(a.out)}
        print(report, end="")
        return None
    if a.command == "handoff-run":
        from .handoff_study import collect
        from .trust_study import summarize

        if a.out.exists():
            raise FileExistsError(a.out)
        a.out.parent.mkdir(parents=True, exist_ok=True)
        recording = collect(a.model, a.endpoint)
        with a.out.open("x", encoding="utf-8", newline="\n") as stream:
            print(json.dumps(recording, ensure_ascii=False, indent=2), file=stream)
        print("\n".join(summarize(recording)))
        return None
    if a.command == "check-split":
        from .splits import check_split

        return check_split(a.candidate, a.save_dev)
    if a.command == "capture-demo":
        from .capture import capture

        return capture(a.upstream, a.save, inspect_failure=a.inspect_failure)
    if a.command == "cluster-check":
        from .cluster_check import check_batch

        return check_batch(a.folder, a.upstream)
    if a.command in ("cluster-preflight", "cluster-capture"):
        from .cluster_capture import capture_cluster, preflight_cluster

        if a.command == "cluster-preflight":
            return preflight_cluster(a.upstream, a.run, a.out)
        return capture_cluster(a.upstream, a.run, a.out, apply=a.apply)
    if a.command == "sweep":
        from .sweep import check_sweep

        return check_sweep(a.upstream, a.save)
    if a.command == "compare-fields":
        from .comparison import compare_fields

        markdown = compare_fields(a.original, a.constrained)
        if a.out:
            a.out.parent.mkdir(parents=True, exist_ok=True)
            a.out.write_text(markdown, "utf-8", newline="\n")
            return {"output": str(a.out)}
        print(markdown, end="")
        return None
    if a.command == "check-report":
        from .report_check import check_report

        return check_report(a.folder)
    if a.command == "audit":
        from .audit import inspect_attempt

        return inspect_attempt(a.path, a.key, a.messages)
    if a.command == "review":
        from .review import create_packets, reconcile

        if a.merge:
            return reconcile(a.path, a.out, a.adjudications)
        if a.adjudications:
            raise ValueError("--adjudications requires --merge")
        return create_packets(a.path, a.out, group_identical=a.group_identical)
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
            a.model,
            a.endpoint,
            timeout=a.timeout,
            input_usd=a.input_usd,
            output_usd=a.output_usd,
            ranker=a.ranker,
            model_sha256=a.model_sha256,
            backend=a.backend,
            structured=a.structured,
            field_refs=a.field_refs,
        )
        stats = batch(a.out, load_cases(), cfg, a.repeat, a.resume_from, a.suite)
        return {
            "output": str(a.out),
            **stats,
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

        uvicorn.run(
            create_app(
                Config(
                    a.model,
                    a.endpoint,
                    ranker=a.ranker,
                    structured=a.structured,
                    timeout=a.timeout,
                    field_refs=a.field_refs,
                ),
                archive=a.attempts,
            ),
            host="127.0.0.1",
            port=a.port,
        )


def main():
    from .handoff_study import CONDITIONS

    parser = argparse.ArgumentParser(prog="replay")
    sub = parser.add_subparsers(dest="command", required=True)
    claim = sub.add_parser("check-handoff", help="check a proposed line and interval on D03")
    claim.add_argument("line", type=int)
    claim.add_argument("ms", type=int)
    claim.add_argument("--condition", choices=CONDITIONS, default="clean")
    study = sub.add_parser("trust-study", help="recompute the offline handoff and policy study")
    study.add_argument("--upstream", type=Path)
    study.add_argument("--out", type=Path)
    handoff = sub.add_parser("handoff-run", help="run 18 handoff requests against a local model")
    handoff.add_argument("--model", required=True)
    handoff.add_argument("--endpoint", default=Config.endpoint)
    handoff.add_argument("--out", required=True, type=Path)
    sub.add_parser("import", help="verify and import the development cases into SQLite")
    split = sub.add_parser(
        "check-split", help="check candidate metadata for overlap with development cases"
    )
    split.add_argument("candidate", nargs="?", type=Path)
    split.add_argument(
        "--save-dev", type=Path, help="write only the development index to a new file"
    )
    public = sub.add_parser("check-report", help="verify a published scorecard offline")
    public.add_argument("folder", type=Path)
    compare = sub.add_parser("compare-fields", help="compare two graded policy citation settings")
    compare.add_argument("original", type=Path)
    compare.add_argument("constrained", type=Path)
    compare.add_argument("--out", type=Path)
    show = sub.add_parser("show")
    show.add_argument("case", choices=CASES)
    show.add_argument("--raw", action="store_true")
    check = sub.add_parser("verify")
    check.add_argument("upstream", type=Path)
    check.add_argument("--save", type=Path)
    sweep = sub.add_parser("sweep", help="audit the additional 28 historical telemetry runs")
    sweep.add_argument("upstream", type=Path)
    sweep.add_argument("--save", type=Path)
    capture = sub.add_parser(
        "capture-demo", help="exercise the Go controller against a fake client"
    )
    capture.add_argument("upstream", type=Path)
    capture.add_argument("--save", type=Path)
    capture.add_argument(
        "--inspect-failure", action="store_true", help="also simulate a failed Pod list in Inspect"
    )
    preflight = sub.add_parser(
        "cluster-preflight", help="check local tools and render the kind pilot"
    )
    cluster = sub.add_parser(
        "cluster-capture", help="run the fixed pilot in a new disposable kind cluster"
    )
    for cmd in (preflight, cluster):
        cmd.add_argument("upstream", type=Path)
        cmd.add_argument("--run", required=True)
        cmd.add_argument("--out", type=Path, required=True)
    cluster.add_argument(
        "--apply", action="store_true", help="create a temporary cluster and run load"
    )
    audit_cluster = sub.add_parser("cluster-check", help="check the exported batch offline")
    audit_cluster.add_argument("folder", type=Path)
    audit_cluster.add_argument("--upstream", type=Path, required=True)
    trace = sub.add_parser("trace")
    trace.add_argument("path", type=Path)
    trace.add_argument(
        "--upstream",
        type=Path,
        action="append",
        help="clean KubeStasis checkout for Go replay (repeat for each recorded build)",
    )
    app = sub.add_parser("serve")
    app.add_argument("--port", type=int, default=8765)
    app.add_argument("--attempts", type=Path, help="inspect a saved local batch without inference")
    run = sub.add_parser("batch")
    for command in (run, app):
        command.add_argument("--model", default="")
        command.add_argument("--endpoint", default=Config.endpoint)
        command.add_argument("--timeout", type=float, default=60)
        command.add_argument("--ranker", choices=["bm25", "overlap"], default="overlap")
        command.add_argument(
            "--structured", action="store_true", help="use JSON Schema constrained decoding"
        )
        command.add_argument(
            "--field-refs",
            action="store_true",
            help="limit P/E citations to visible field names (requires --structured)",
        )
    run.add_argument("--model-sha256", default="")
    run.add_argument("--backend", default="")
    run.add_argument("--input-usd", type=float)
    run.add_argument("--output-usd", type=float)
    run.add_argument("--repeat", type=int, choices=(1, 3), default=1)
    run.add_argument("--suite", choices=SUITES, default="dev", help="run all cases, P/E, or D")
    run.add_argument(
        "--resume-from",
        type=Path,
        help="copy a verified interrupted prefix and finish in a new file",
    )
    run.add_argument("--out", type=Path, default=LOCAL / "attempts.jsonl")
    audit = sub.add_parser("audit", help="replay a local model attempt and verify citations")
    audit.add_argument("path", type=Path)
    audit.add_argument("key", help="repeat/method/case, e.g. 1/tools/D01")
    audit.add_argument("--messages", action="store_true")
    review = sub.add_parser("review", help="prepare or reconcile two blind review packets")
    review.add_argument("path", type=Path)
    review.add_argument("--out", type=Path, required=True)
    mode = review.add_mutually_exclusive_group()
    mode.add_argument("--merge", action="store_true")
    mode.add_argument(
        "--group-identical",
        action="store_true",
        help="review identical verified exchanges once and retain their attempt mapping",
    )
    review.add_argument("--adjudications", type=Path)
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
    except (ValueError, OSError, KeyError, TypeError) as exc:
        sys.exit(str(exc))
