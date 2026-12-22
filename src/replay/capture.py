"""Exercise a pinned Reconcile in isolation. No kubeconfig or running cluster is used."""

import json
import os
import subprocess
import tempfile
from pathlib import Path

from . import BASE
from .engine import inspect_trace
from .upstream import DECISION_SINK, trace_checkout

ORIGINAL = "r.Scaler.Decide(ctx, &app, time.Now)"
HOOK = """func() scaler.Decision {
        f, ok := ctx.Value("replay-decide").(func(context.Context, *scaler.Engine, *appsv1alpha1.App) scaler.Decision)
        if !ok { return r.Scaler.Decide(ctx, &app, time.Now) }
        return f(ctx, r.Scaler, &app)
    }()"""


def capture(root, save=None, *, inspect_failure=False):
    if save and save.exists():
        raise FileExistsError(save)
    root, build = trace_checkout(root)
    controller = root / "internal/controller"
    native = build == DECISION_SINK
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        bridge = Path(__file__).parent.resolve() / "bridge"
        replace = {}
        tests = ["capture_test.go"]
        if native:
            tests.append("sink_test.go")
        for filename in tests:
            extra = controller / ("offline_" + filename)
            if extra.exists():
                raise FileExistsError(extra)
            replace[str(extra)] = str(bridge / filename)
        if not native:
            source = controller / "app_controller.go"
            code = source.read_text("utf-8")
            if code.count(ORIGINAL) != 1:
                raise ValueError("unexpected controller source")
            patched = folder / source.name
            patched.write_text(code.replace(ORIGINAL, HOOK), "utf-8")
            replace[str(source)] = str(patched)
        overlay = folder / "overlay.json"
        overlay.write_text(json.dumps({"Replace": replace}), "utf-8")
        path = folder / "rounds.jsonl"
        observations = folder / "observations.jsonl" if native else path
        subprocess.run(
            [
                "go",
                "test",
                "-overlay=" + str(overlay),
                "-count=1",
                "-mod=readonly",
                "-run",
                "^TestReplaySink$" if native else "^TestReplayCapture$",
                "./internal/controller",
            ],
            cwd=root,
            check=True,
            env=dict(
                os.environ,
                REPLAY_BUILD=build,
                REPLAY_RUN="fake-client" if build == BASE else f"fake-client-{build}",
                REPLAY_INSPECT_FAILURE="1" if inspect_failure else "0",
                REPLAY_OUTPUT=str(observations),
                REPLAY_SINK=str(path),
                GOWORK="off",
            ),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=480,
        )
        data = path.read_bytes()
        observed = (observations.read_bytes() if native else data).splitlines()
        report = inspect_trace(path, root)
    result = {}
    for raw, independent, replayed in zip(
        data.splitlines(), observed, report["records"], strict=True
    ):
        record = json.loads(raw)
        client = json.loads(independent) if native else record
        name = client["scenario"]
        if native:
            for field in ("result", "votes", "write_versions", "returned_error"):
                if record.get(field) != client[field]:
                    raise ValueError(f"{name}: sink differs from fake client on {field}")
        if record["build"] != build:
            raise ValueError(f"{name}: unexpected controller build")
        skipped = name == "finalizer" or (name == "inspect-failure" and build != BASE)
        if replayed["status"] != ("skipped" if skipped else "match") or (
            not skipped and replayed["write_sequence_valid"] is not True
        ):
            raise ValueError(
                f"{name}: replay failed at line {replayed['line']}: {report['issues']}"
            )
        result[name] = {
            "build": build,
            "replay": replayed["status"],
            "write_sequence_valid": replayed["write_sequence_valid"],
            "writes": record["result"],
            "decision": record.get("decision"),
            "persisted": client["persisted"],
            "reported": client["reported"],
            "queries": client["queries"],
            "returned_error": record["returned_error"],
            "last_scaling_at_present": client["last_scaling_at_present"],
            "below_target_since_present": client["below_target_since_present"],
        }
    if report["issues"] or len(result) != 11 + int(inspect_failure):
        raise ValueError("incomplete controller exercise")
    if save:
        save.parent.mkdir(parents=True, exist_ok=True)
        with save.open("xb") as output:
            output.write(data)
    return result
