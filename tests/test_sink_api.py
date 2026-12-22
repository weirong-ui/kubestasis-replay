"""Optional integration with an isolated envtest API server, never an existing cluster."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from replay.engine import inspect_trace, pinned_checkout
from replay.upstream import DECISION_SINK


def _windows_envtest(root, folder):
    """controller-runtime 0.19 sends SIGTERM, which leaves both child processes running on Windows."""
    module = "sigs.k8s.io/controller-runtime"
    env = dict(os.environ, GOWORK="off")
    source = subprocess.check_output(
        ["go", "list", "-mod=readonly", "-m", "-f", "{{.Dir}}", module],
        cwd=root,
        env=env,
        text=True,
    ).strip()
    assert source and Path(source).name == "controller-runtime@v0.19.0"
    # Keep the module cache and the pinned checkout untouched. Only replace the
    # signal sent to the two processes started by this test's envtest library.
    local = folder / "controller-runtime"
    shutil.copytree(source, local, copy_function=shutil.copyfile)
    process = local / "pkg/internal/testing/process/process.go"
    code = process.read_text("utf-8")
    stop = "ps.Cmd.Process.Signal(syscall.SIGTERM)"
    assert code.count(stop) == 2
    process.write_text(code.replace(stop, "ps.Cmd.Process.Kill()"), "utf-8")
    mod = folder / "test.mod"
    shutil.copyfile(root / "go.mod", mod)
    shutil.copyfile(root / "go.sum", folder / "test.sum")
    subprocess.run(
        ["go", "mod", "edit", f"-modfile={mod}", f"-replace={module}={local}"],
        cwd=root,
        env=env,
        check=True,
    )
    return [f"-modfile={mod}"]


def test_sink_api_readback(tmp_path):
    if not os.environ.get("KUBEBUILDER_ASSETS") or not (
        source := os.environ.get("KUBESTASIS_SOURCE_SINK")
    ):
        pytest.skip("requires envtest binaries and DecisionSink checkout")
    root = pinned_checkout(source, build=DECISION_SINK)
    extra = root / "internal/controller/offline_sink_api_test.go"
    assert not extra.exists()
    test = Path("src/replay/bridge/sink_api_test.go").resolve()
    overlay = tmp_path / "overlay.json"
    overlay.write_text(json.dumps({"Replace": {str(extra): str(test)}}), "utf-8")
    trace = tmp_path / "envtest.jsonl"
    flags = _windows_envtest(root, tmp_path) if os.name == "nt" else []
    subprocess.run(
        [
            "go",
            "test",
            *flags,
            "-overlay=" + str(overlay),
            "-count=1",
            "-mod=readonly",
            "-run",
            "^TestReplaySinkAPI$",
            "./internal/controller",
        ],
        cwd=root,
        env=dict(
            os.environ,
            GOWORK="off",
            REPLAY_SINK=str(trace),
            REPLAY_BUILD=DECISION_SINK,
            USE_EXISTING_CLUSTER="false",
        ),
        check=True,
        timeout=300,
    )
    report = inspect_trace(trace, root)
    assert report["issues"] == []
    (row,) = report["records"]
    assert row["status"] == "match" and row["write_sequence_valid"] is True
    assert row["replayed"]["from"] == 4 and row["replayed"]["to"] == 6
    assert set(row["sink"]["write_versions"]) == {"prewrite", "spec", "status"}
