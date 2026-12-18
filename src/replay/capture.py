"""Exercise a pinned Reconcile in isolation. No kubeconfig or running cluster is used."""

import json
import os
import subprocess
import tempfile
from pathlib import Path

from . import BASE
from .engine import inspect_trace, pinned_checkout

ORIGINAL = "r.Scaler.Decide(ctx, &app, time.Now)"
HOOK = """func() scaler.Decision {
        f, ok := ctx.Value("replay-decide").(func(context.Context, *scaler.Engine, *appsv1alpha1.App) scaler.Decision)
        if !ok { return r.Scaler.Decide(ctx, &app, time.Now) }
        return f(ctx, r.Scaler, &app)
    }()"""


def capture(root, save=None):
    if save and save.exists():
        raise FileExistsError(save)
    root = pinned_checkout(root)
    controller = root / "internal/controller"
    source = controller / "app_controller.go"
    code = source.read_text("utf-8")
    if code.count(ORIGINAL) != 1:
        raise ValueError("unexpected controller source")
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        patched = folder / source.name
        patched.write_text(code.replace(ORIGINAL, HOOK), "utf-8")
        test = Path(__file__).parent.resolve() / "bridge/capture_test.go"
        extra = controller / "offline_capture_test.go"
        if extra.exists():
            raise FileExistsError(extra)
        overlay = folder / "overlay.json"
        overlay.write_text(
            json.dumps({"Replace": {str(source): str(patched), str(extra): str(test)}}), "utf-8"
        )
        path = folder / "rounds.jsonl"
        subprocess.run(
            [
                "go",
                "test",
                "-overlay=" + str(overlay),
                "-count=1",
                "-mod=readonly",
                "-run",
                "^TestReplayCapture$",
                "./internal/controller",
            ],
            cwd=root,
            check=True,
            env=dict(os.environ, REPLAY_BUILD=BASE, REPLAY_OUTPUT=str(path), GOWORK="off"),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=480,
        )
        data = path.read_bytes()
        report = inspect_trace(path, root)
    result = {}
    for raw, replayed in zip(data.splitlines(), report["records"], strict=True):
        record = json.loads(raw)
        name = record["scenario"]
        if replayed["status"] != ("skipped" if name == "finalizer" else "match"):
            raise ValueError(f"{name}: replay failed")
        result[name] = {
            "replay": replayed["status"],
            "write_sequence_valid": replayed["write_sequence_valid"],
            "writes": record["result"],
            "decision": record["decision"],
            "persisted": record["persisted"],
            "reported": record["reported"],
            "queries": record["queries"],
            "returned_error": record["returned_error"],
            "last_scaling_at_present": record["last_scaling_at_present"],
            "below_target_since_present": record["below_target_since_present"],
        }
    if report["issues"] or len(result) != 11:
        raise ValueError("incomplete controller exercise")
    if save:
        save.parent.mkdir(parents=True, exist_ok=True)
        with save.open("xb") as output:
            output.write(data)
    return result
