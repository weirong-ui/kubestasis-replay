"""The offline test suite never creates a cluster or touches a user's kubeconfig."""

import json
import os
import subprocess

import pytest

from replay import cluster_capture as pilot
from replay import cluster_check as check
from replay.capture import capture
from replay.cluster_files import save
from replay.upstream import CAPTURE_OVERLAY, DECISION_SINK


def test_explicit_apply_and_run_boundaries(tmp_path):
    with pytest.raises(ValueError, match="--apply"):
        pilot.capture_cluster(tmp_path, "test", tmp_path / "out")
    for run in ("Bad", "-test", "bad\n---", "a" * 33):
        with pytest.raises(ValueError, match="--run"):
            pilot.render(tmp_path, run)
    assert not list(tmp_path.iterdir())


def test_preflight_only_local(monkeypatch, tmp_path):
    monkeypatch.setattr(pilot, "trace_checkout", lambda _: (tmp_path, DECISION_SINK))
    out = tmp_path / "out"
    with pytest.raises(ValueError, match="requires"):
        pilot.preflight_cluster(tmp_path, "test", out)
    monkeypatch.setattr(pilot, "trace_checkout", lambda _: (tmp_path, CAPTURE_OVERLAY))
    monkeypatch.setattr(pilot, "render", lambda *_: {"app": [{"kind": "App"}]})

    def command(tool, *args):
        if tool == "kubectl":
            assert args == ("version", "--client", "-o", "json")
            return b'{"clientVersion":{"gitVersion":"test"}}'
        assert args[0] == "version" or args[:2] == ("image", "inspect")
        return b"linux/amd64 test"

    monkeypatch.setattr(pilot, "run_cmd", command)
    assert pilot.preflight_cluster(tmp_path, "test", out)["local_only"]
    assert check.read(out / "preflight.json")["build"] == CAPTURE_OVERLAY
    with pytest.raises(FileExistsError):
        pilot.preflight_cluster(tmp_path, "test", out)


def test_pinned_resources_and_native_collector(tmp_path):
    if not (root := os.environ.get("KUBESTASIS_SOURCE_CAPTURE")):
        pytest.skip("requires capture checkout and kubectl")
    root, build = pilot.trace_checkout(root)
    assert build == CAPTURE_OVERLAY
    docs = pilot.render(root, "test-run")
    assert not any(obj["kind"] == "Pod" for obj in docs["operator"])
    (manager,) = [obj for obj in docs["operator"] if obj["kind"] == "Deployment"]
    pod = manager["spec"]["template"]["spec"]
    assert pod["securityContext"]["fsGroup"] == 65532
    (container,) = pod["containers"]
    assert container["env"][0]["valueFrom"]["fieldRef"]["fieldPath"] == "metadata.uid"
    assert "--decision-run=test-run" in container["args"]
    assert "--prometheus-url=http://prometheus.demo.svc:9090" in container["args"]
    assert container["image"] == pilot.IMAGES["manager"]
    reader = docs["reader"][0]["spec"]
    assert reader["volumes"][0]["persistentVolumeClaim"]["readOnly"]
    assert reader["automountServiceAccountToken"] is False
    assert reader["containers"][0]["volumeMounts"][0]["readOnly"]
    assert "PLACEHOLDER" not in str(docs)
    assert docs["app"][0]["spec"]["scaling"]["maxReplicas"] == 4
    trace = tmp_path / "test.jsonl"
    assert len(capture(root, trace, inspect_failure=True)) == 12
    assert {r["build"] for r in check.lines(trace)} == {CAPTURE_OVERLAY}


@pytest.mark.parametrize("failure", ["collision", "create", "identity", "import"])
def test_cleanup_owned_cluster_only(monkeypatch, tmp_path, failure):
    monkeypatch.setattr(pilot.secrets, "token_hex", lambda _: "random")
    calls = []

    def command(*cmd, **kwargs):
        calls.append(cmd)
        if cmd[:2] == ("kind", "get"):
            return b"replay-test-random" if failure == "collision" else b""
        if cmd[:2] == ("kind", "create") and failure == "create":
            raise ValueError("create failed")
        if cmd[0] == "kubectl":
            assert cmd[1:5] == (
                "--kubeconfig",
                str(tmp_path / "kubeconfig"),
                "--context",
                "kind-replay-test-random",
            )
            node = "wrong" if failure == "identity" else "replay-test-random-control-plane"
            return json.dumps(
                {
                    "items": [
                        {
                            "metadata": {"name": node, "uid": "a"},
                            "status": {"nodeInfo": {"kubeletVersion": "v1"}},
                        }
                    ]
                }
            ).encode()
        if cmd[0] == "docker":
            raise ValueError("import failed")

    monkeypatch.setattr(pilot, "run_cmd", command)
    with pytest.raises(ValueError), pilot.isolated(tmp_path, "test", {}):
        pytest.fail("unexpected capture")
    deleted = [c for c in calls if c[:2] == ("kind", "delete")]
    assert len(deleted) == int(failure in ("identity", "import"))
    if deleted:
        assert deleted[0][3:] == (
            "--name",
            "replay-test-random",
            "--kubeconfig",
            str(tmp_path / "kubeconfig"),
        )


def test_receipt_requires_complete_drain():
    stats = {"Submitted": 1, "Written": 1, "Dropped": 0, "TrailingDrops": 0, "Failed": 0}

    def log(**change):
        return json.dumps(
            {"logger": "setup", "msg": "decision capture closed", "stats": stats | change}
        )

    assert check.receipt("client-go\n" + log(), 1) == stats
    for invalid in (
        "",
        log() + "\n" + log(),
        log(Written=0),
        log(Submitted=2),
        log(Dropped=1),
        log(TrailingDrops=1),
        log(Failed=1),
        log(Submitted=True),
        log() + '\n{"msg":"decision capture incomplete"}',
    ):
        with pytest.raises(ValueError):
            check.receipt(invalid, 1)


def test_empty_truncated_and_incomplete_batches(monkeypatch, tmp_path):
    file = tmp_path / "decision.jsonl"
    for data in (b"", b"{}", b'{"v":1'):
        file.write_bytes(data)
        with pytest.raises(ValueError, match="empty or truncated"):
            check.lines(file)
    monkeypatch.setattr(check, "trace_checkout", lambda _: (tmp_path, CAPTURE_OVERLAY))
    meta = {"build": CAPTURE_OVERLAY, "state": "incomplete"}
    save(tmp_path / "metadata.json", meta)
    with pytest.raises(ValueError, match="incomplete export"):
        check.check_batch(tmp_path, tmp_path)
    save(tmp_path / "metadata.json", dict(meta, state="exported", sha256={}))
    with pytest.raises(ValueError, match="inventory"):
        check.check_batch(tmp_path, tmp_path)


def test_monitoring_errors_are_not_zero():
    phases = [
        {"phase": label, "at": f"2026-01-01T00:00:0{i}Z"}
        for i, label in enumerate(check.LABELS[1:-1])
    ]
    samples = [dict(p, state="empty") for p in phases]
    samples[2].update(state="value", qps=0)
    samples[3].update(state="unavailable")
    end = "2026-01-01T00:00:05Z"
    assert check.metrics_summary(samples, phases, end)["zero_qps_samples"] == 1
    with pytest.raises(ValueError, match="incomplete"):
        check.metrics_summary(samples[:-1], phases, end)
    samples[3]["qps"] = 0
    with pytest.raises(ValueError, match="missing QPS"):
        check.metrics_summary(samples, phases, end)


def test_no_restart_and_allowlist():
    pod = {
        "metadata": {"name": "manager", "uid": "uid"},
        "status": {
            "containerStatuses": [
                {
                    "name": "manager",
                    "ready": True,
                    "restartCount": 0,
                    "imageID": "image",
                    "containerID": "id",
                    "state": {"running": {}},
                }
            ]
        },
    }
    assert pilot.manager_identity(pod)["container"] == "id"
    pod["status"]["containerStatuses"][0]["restartCount"] = 1
    with pytest.raises(ValueError, match="restarted"):
        pilot.manager_identity(pod)
    policy = {
        "minReplicas": 1,
        "maxReplicas": 4,
        "cooldownSeconds": 5,
        "scaleDownStepPercent": 100,
        "scaleDownStabilizationSeconds": 15,
        "hysteresisPercent": 0,
        "metrics": [],
    }
    obj = pilot.project_app(
        {
            "metadata": {
                "uid": "app",
                "resourceVersion": "v1",
                "name": "scaledemo",
                "namespace": "demo",
                "annotations": {"note": "private"},
            },
            "spec": {"replicas": 1, "scaling": policy, "env": ["private"]},
            "status": {"conditions": ["private"]},
        }
    )
    assert "private" not in str(obj)
    assert obj["ready"] is None


def test_timeout(monkeypatch):
    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired("kubectl", 1)

    monkeypatch.setattr(subprocess, "run", timeout)
    with pytest.raises(ValueError, match="timed out"):
        pilot.run_cmd("kubectl", "get")


@pytest.fixture
def scale():
    identity = {"namespace": "demo", "name": "scaledemo", "uid": "app"}
    app = dict(
        identity,
        version="z",
        current=1,
        desired=1,
        last_scaling_at=None,
        below_target_since=None,
        policy={"min": 1},
    )
    at = "2026-01-01T00:00:00Z"
    pre = dict(app, version="b", last_scaling_at=at)
    spec = dict(pre, version="a", current=4)
    status = dict(spec, version="c", desired=4)
    events = [
        {"type": "MODIFIED" if i else "ADDED", "app": x}
        for i, x in enumerate([app, pre, spec, status])
    ]
    snapshots = {key: dict(app if key == "before" else status) for key in check.LABELS}
    row = dict(
        identity,
        instance="pod/" + 32 * "a",
        seq=1,
        dropped=0,
        run="test",
        build=CAPTURE_OVERLAY,
        returned_error=False,
        evaluated=True,
        resource_version="z",
        at=at,
        finished_at=at,
        input={
            "has_policy": True,
            "has_source": True,
            "current": 1,
            "last_scaling_at": None,
            "below_target_since": None,
            "min": 1,
        },
        decision={"to": 4},
        result={"timer": "not_attempted", "prewrite": "ok", "spec": "ok", "status": "ok"},
        write_versions={"prewrite": "b", "spec": "a", "status": "c"},
    )
    return row, events, snapshots, {"manager": {"uid": "pod"}, "run": "test"}


def test_watch_order_and_repeated_receipt(scale):
    row, events, snapshots, meta = scale
    index = check.api_index(events, snapshots)
    hold = dict(
        row,
        seq=2,
        resource_version="c",
        input=dict(row["input"], current=4, last_scaling_at=row["at"]),
        result=dict(row["result"], spec="not_attempted", prewrite="not_attempted"),
        write_versions={"status": "c"},
    )
    result = check.compare_versions([row, hold], index, meta)
    assert result["distinct_write_versions"] == 3
    assert result["receipts"] == {"status": 2, "spec": 1, "prewrite": 1}


@pytest.mark.parametrize(
    "field,value",
    [
        ("uid", "other"),
        ("run", "wrong"),
        ("instance", "other/" + 32 * "a"),
        ("seq", 2),
        ("dropped", 1),
        ("build", DECISION_SINK),
        ("resource_version", "missing"),
        ("returned_error", True),
    ],
)
def test_conflicting_identity_and_loss(scale, field, value):
    row, events, snapshots, meta = scale
    row[field] = value
    with pytest.raises(ValueError, match="line 1"):
        check.compare_versions([row], check.api_index(events, snapshots), meta)


@pytest.mark.parametrize(
    "problem",
    [
        "missing",
        "replicas",
        "timer",
        "order",
        "status",
        "input",
        "prewrite",
        "snapshot",
        "duplicate",
    ],
)
def test_api_must_support_each_step(scale, problem):
    row, events, snapshots, meta = scale
    if problem == "missing":
        events.pop(2)
    elif problem == "replicas":
        events[2]["app"]["current"] = 3
    elif problem == "timer":
        row["result"]["timer"] = "ok"
        row["write_versions"]["timer"] = "b"
        row["decision"]["timer_op"] = "set"
    elif problem == "order":
        events[1], events[2] = events[2], events[1]
    elif problem == "status":
        row["write_versions"]["status"] = "a"
    elif problem == "input":
        row["input"]["min"] = 2
    elif problem == "prewrite":
        events[1]["app"]["last_scaling_at"] = None
    elif problem == "snapshot":
        snapshots["after"]["current"] = 2
    else:
        events.append(events[-1])
    with pytest.raises(ValueError):
        check.compare_versions([row], check.api_index(events, snapshots), meta)
