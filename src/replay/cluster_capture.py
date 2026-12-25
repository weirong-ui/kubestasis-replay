"""One bounded, reproducible DecisionSink pilot. Never select an existing cluster."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import secrets
import subprocess
import tarfile
import tempfile
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

import yaml

from .cluster_check import check_batch
from .cluster_files import fingerprint, save
from .upstream import CAPTURE_OVERLAY, trace_checkout

NODE = "kindest/node:v1.36.1"
PROM = "prom/prometheus:v2.54.1"
IMAGES = {
    "manager": f"replay-manager:{CAPTURE_OVERLAY[:12]}",
    "demoapp": f"replay-demoapp:{CAPTURE_OVERLAY[:12]}",
    "capture-reader": f"replay-reader:{CAPTURE_OVERLAY[:12]}",
}
NS = "kubestasis-system"
MANAGER = "kubestasis-controller-manager"
APPS = "/apis/kubestasis.io/v1alpha1/namespaces/demo/apps"
QUERY = 'sum(rate(http_requests_total{app="scaledemo",namespace="demo"}[20s]))'
PHASES = [("warmup", 25), ("load", 50), ("idle", 80), ("outage", 25)]


def now():
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def run_cmd(*cmd, data=None, timeout=120, **kwargs):
    """Use bytes for kubectl exec, including on Windows."""
    try:
        proc = subprocess.run(
            cmd,
            input=data,
            stderr=subprocess.PIPE,
            stdout=kwargs.pop("stdout", subprocess.PIPE),
            timeout=timeout,
            check=True,
            **kwargs,
        )
    except subprocess.TimeoutExpired as exc:
        raise ValueError(f"{cmd[0]} timed out after {timeout}s") from exc
    except subprocess.CalledProcessError as exc:
        raise ValueError(
            f"{cmd[0]} failed: {exc.stderr.decode('utf8', 'replace')[-1500:]}"
        ) from exc
    return proc.stdout


def render(root, run):
    """Use only reviewed resources from the exact upstream tree."""
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,30}[a-z0-9]", run):
        raise ValueError("--run must be a 2-32 character lowercase DNS label")
    config = root / "config/decision-capture"
    operator = list(yaml.safe_load_all(run_cmd("kubectl", "kustomize", str(config))))
    demo = list(yaml.safe_load_all((root / "deploy/demo/demo.yaml").read_text("utf8")))
    reader = yaml.safe_load((config / "reader.yaml").read_text("utf8"))

    def select(resources, kind, name):
        (obj,) = [r for r in resources if r["kind"] == kind and r["metadata"]["name"] == name]
        return obj

    select(operator, "Namespace", NS)
    binding = select(operator, "ClusterRoleBinding", "manager-rolebinding")
    manager = select(operator, "Deployment", MANAGER)
    pod = manager["spec"]["template"]["spec"]
    (container,) = pod["containers"]
    args = container["args"]
    if (
        binding["subjects"][0]["namespace"] != NS
        or manager["metadata"]["namespace"] != NS
        or pod["securityContext"]["fsGroup"] != 65532
        or any(o["kind"] == "Pod" for o in operator)
        or "--decision-file=/var/lib/kubestasis/decision.jsonl" not in args
        or "--zap-encoder=json" not in args
    ):
        raise ValueError("unexpected DecisionSink overlay")
    args[args.index("--decision-run=capture-run")] = "--decision-run=" + run
    args.extend(["--prometheus-url=http://prometheus.demo.svc:9090", "--prometheus-window=20s"])
    container.update(image=IMAGES["manager"], imagePullPolicy="Never")
    reader["metadata"]["namespace"] = NS
    spec = reader["spec"]
    (rc,) = spec["containers"]
    if (
        spec["automountServiceAccountToken"] is not False
        or spec["securityContext"]["runAsUser"] != 65532
        or not rc["volumeMounts"][0]["readOnly"]
        or not spec["volumes"][0]["persistentVolumeClaim"]["readOnly"]
    ):
        raise ValueError("unexpected reader permissions")
    rc.update(image=IMAGES["capture-reader"], imagePullPolicy="Never")

    app = select(demo, "App", "scaledemo")
    demo.remove(app)
    app["spec"].update(
        image=IMAGES["demoapp"], resources={"limits": {"cpu": "250m", "memory": "64Mi"}}
    )
    app["spec"]["scaling"].update(
        maxReplicas=4,
        cooldownSeconds=5,
        scaleDownStepPercent=100,
        scaleDownStabilizationSeconds=15,
        hysteresisPercent=0,
    )
    for name, image, mem in (("prometheus", PROM, "384Mi"), ("loadgen", IMAGES["demoapp"], "96Mi")):
        deploy = select(demo, "Deployment", name)
        spec = deploy["spec"]["template"]["spec"]
        spec["terminationGracePeriodSeconds"] = 5
        (c,) = spec["containers"]
        c.update(
            image=image,
            imagePullPolicy="Never",
            resources={"limits": {"cpu": "500m", "memory": mem}},
        )
        if name == "loadgen":
            c["args"][-1] = "350"
    return {"operator": operator, "demo": demo, "app": [app], "reader": [reader]}


def preflight_cluster(upstream, run, output):
    root, build = trace_checkout(upstream)
    if build != CAPTURE_OVERLAY:
        raise ValueError(f"cluster pilot requires {CAPTURE_OVERLAY}")
    if output.exists():
        raise FileExistsError(output)
    manifests = render(root, run)
    info = {
        "build": build,
        "run": run,
        "local_only": True,
        "images": IMAGES,
        "kind": run_cmd("kind", "version").decode().strip(),
        "go": run_cmd("go", "version").decode().strip(),
        "kubectl": json.loads(run_cmd("kubectl", "version", "--client", "-o", "json"))[
            "clientVersion"
        ]["gitVersion"],
        "docker": run_cmd("docker", "version", "--format", "{{.Server.Version}}").decode().strip(),
    }
    for image in (NODE, PROM):
        info[image] = (
            run_cmd(
                "docker", "image", "inspect", image, "--format", "{{.Os}}/{{.Architecture}} {{.Id}}"
            )
            .decode()
            .strip()
        )
        if not info[image].startswith("linux/amd64 "):
            raise ValueError("pilot needs Linux amd64 images")
    output.mkdir(parents=True)
    for name, docs in manifests.items():
        (output / f"{name}.yaml").write_text(
            yaml.safe_dump_all(docs, allow_unicode=True, sort_keys=False), "utf8", newline="\n"
        )
    save(output / "preflight.json", info)
    return info


def build_images(root, tmp, output):
    env = dict(os.environ, GOOS="linux", GOARCH="amd64", CGO_ENABLED="0", GOWORK="off")
    builds = {}
    for name, image in IMAGES.items():
        folder = tmp / name
        folder.mkdir()
        binary = "kubestasis" if name == "manager" else name
        target = folder / binary
        run_cmd(
            "go",
            "build",
            "-mod=readonly",
            "-trimpath",
            "-buildvcs=true",
            "-ldflags=-s -w",
            "-o",
            str(target),
            "./cmd" if name == "manager" else "./cmd/" + name,
            env=env,
            cwd=root,
            timeout=600,
        )
        info = run_cmd("go", "version", "-m", str(target)).decode()
        if "vcs.revision=" + CAPTURE_OVERLAY not in info or "vcs.modified=false" not in info:
            raise ValueError("missing clean build provenance")
        (output / (name + ".build.txt")).write_text(info, "utf8")
        (folder / "Dockerfile").write_text(
            f'FROM scratch\nCOPY --chmod=755 {binary} /{binary}\nUSER 65532:65532\nENTRYPOINT ["/{binary}"]\n',
            "ascii",
        )
        run_cmd("docker", "build", "--provenance=false", "-t", image, str(folder), timeout=300)
        builds[name] = {
            "binary_sha256": fingerprint(target),
            "image": image,
            "id": run_cmd("docker", "image", "inspect", image, "--format", "{{.Id}}")
            .decode()
            .strip(),
        }
    save(output / "builds.json", builds)


@contextmanager
def isolated(tmp, run, meta):
    name = f"replay-{run}-{secrets.token_hex(5)}"
    config = str(tmp / "kubeconfig")
    flags = ["--name", name, "--kubeconfig", config]
    node = name + "-control-plane"
    if name in run_cmd("kind", "get", "clusters").decode().splitlines():
        raise ValueError("cluster already exists")
    # Only a successful, exclusive kind create grants cleanup ownership.
    run_cmd("kind", "create", "cluster", *flags, "--image", NODE, "--wait", "120s", timeout=240)
    meta.update(cluster=name, cleaned=False)
    try:
        client = ["kubectl", "--kubeconfig", config, "--context", "kind-" + name]
        identity = json.loads(run_cmd(*client, "get", "nodes", "-o", "json"))["items"]
        if [n["metadata"]["name"] for n in identity] != [node]:
            raise ValueError("unexpected kind node")
        meta.update(
            node_uid=identity[0]["metadata"]["uid"],
            kubernetes=identity[0]["status"]["nodeInfo"]["kubeletVersion"],
        )
        for image in [*IMAGES.values(), PROM]:
            # Docker Desktop can export partial multi-platform indexes. Only import amd64.
            with tempfile.TemporaryFile(dir=tmp) as archive:
                run_cmd(
                    "docker",
                    "image",
                    "save",
                    "--platform",
                    "linux/amd64",
                    image,
                    stdout=archive,
                    timeout=180,
                )
                archive.seek(0)
                if image == IMAGES["manager"]:
                    with tarfile.open(fileobj=archive, mode="r:") as tar:
                        (entry,) = json.load(tar.extractfile("manifest.json"))
                        config_digest = hashlib.sha256(
                            tar.extractfile(entry["Config"]).read()
                        ).hexdigest()
                        meta["manager_config"] = "sha256:" + config_digest
                    archive.seek(0)
                run_cmd(
                    "docker",
                    "exec",
                    "-i",
                    node,
                    "ctr",
                    "--namespace=k8s.io",
                    "images",
                    "import",
                    "--platform",
                    "linux/amd64",
                    "-",
                    stdin=archive,
                    timeout=180,
                )
        yield client
    finally:
        run_cmd("kind", "delete", "cluster", *flags, timeout=180)
        meta["cleaned"] = True


def project_app(obj):
    m, spec, status = obj["metadata"], obj["spec"], obj.get("status", {})
    policy = spec["scaling"]
    return {
        "uid": m["uid"],
        "version": m["resourceVersion"],
        "namespace": m["namespace"],
        "name": m["name"],
        "current": spec["replicas"],
        "ready": status.get("currentReplicas"),
        "desired": status.get("desiredReplicas"),
        "below_target_since": status.get("belowTargetSince"),
        "last_scaling_at": status.get("lastScalingAt"),
        "policy": {
            k: policy[v]
            for k, v in {
                "min": "minReplicas",
                "max": "maxReplicas",
                "cooldown_s": "cooldownSeconds",
                "step_pct": "scaleDownStepPercent",
                "window_s": "scaleDownStabilizationSeconds",
                "hysteresis_pct": "hysteresisPercent",
                "metrics": "metrics",
            }.items()
        },
    }


def manager_identity(pod):
    (status,) = pod["status"]["containerStatuses"]
    if (
        status["name"] != "manager"
        or status["restartCount"] != 0
        or not status["ready"]
        or not status["imageID"]
        or "running" not in status["state"]
    ):
        raise ValueError("manager not ready or restarted")
    return {
        "name": pod["metadata"]["name"],
        "uid": pod["metadata"]["uid"],
        "container": status["containerID"],
        "image": status["imageID"],
    }


def collect(client, output, meta):
    def k(*args, **kwargs):
        return run_cmd(*client, *args, **kwargs)

    def create(name):
        k("create", "-f", "-", data=(output / f"{name}.yaml").read_bytes())

    def get_pod():
        pods = json.loads(
            k("-n", NS, "get", "pods", "-l", "control-plane=controller-manager", "-o", "json")
        )
        (pod,) = pods["items"]
        return manager_identity(pod)

    def snapshot(label):
        obj = json.loads(k("get", "--raw", APPS + "/scaledemo"))
        save(output / f"api-{label}.json", {"at": now(), "app": project_app(obj)})

    def watch(stream, version):
        url = APPS + "?watch=true&timeoutSeconds=1&resourceVersion=" + quote(version, safe="")
        for line in k("get", "--raw", url, timeout=12).splitlines():
            event = json.loads(line)
            if event["type"] not in ("ADDED", "MODIFIED"):
                raise ValueError("unexpected App watch event or expired cursor")
            app = project_app(event["object"])
            version = app["version"]
            print(
                json.dumps({"at": now(), "type": event["type"], "app": app}),
                file=stream,
                flush=True,
            )
        return version

    def sample(phase):
        url = (
            "/api/v1/namespaces/demo/services/http:prometheus:http/proxy/api/v1/query?query="
            + quote(QUERY, safe="")
        )
        sample = {"phase": phase, "at": now()}
        try:
            response = json.loads(k("get", "--raw", url, timeout=8))
            series = response["data"]["result"]
            if not series:
                return dict(sample, state="empty")
            (item,) = series
            stamp, value = item["value"]
            if not math.isfinite(float(value)):
                raise ValueError("nonfinite Prometheus sample")
            return dict(sample, state="value", qps=float(value), evaluated_at=stamp)
        except (ValueError, KeyError, TypeError) as exc:
            return dict(sample, state="unavailable", error=str(exc)[:240])

    create("operator")
    k("wait", "--for=condition=Established", "crd/apps.kubestasis.io", "--timeout=60s")
    create("demo")
    for namespace, deploy in ((NS, MANAGER), ("demo", "prometheus")):
        k(
            "-n",
            namespace,
            "rollout",
            "status",
            "deployment/" + deploy,
            "--timeout=150s",
            timeout=165,
        )
    initial = json.loads(k("get", "--raw", APPS))
    if initial["items"]:
        raise ValueError("expected a fresh App collection")
    version = initial["metadata"]["resourceVersion"]
    manager = get_pod()
    if manager["image"] != meta["manager_config"]:
        raise ValueError("running manager differs from imported config")
    meta.update(manager=manager, watch_from=version, phases=[])
    save(output / "metadata.json", meta)
    with (output / "manager.log").open("xb") as log, (output / "logs.stderr").open("xb") as err:
        proc = subprocess.Popen(
            [*client, "-n", NS, "logs", "-f", manager["name"], "-c", "manager"],
            stdout=log,
            stderr=err,
        )
        try:
            create("app")
            snapshot("before")
            with (
                (output / "api.jsonl").open("x", encoding="utf8") as events,
                (output / "metrics.jsonl").open("x", encoding="utf8") as values,
            ):
                for label, seconds in PHASES:
                    if label != "warmup":
                        deploy = "prometheus" if label == "outage" else "loadgen"
                        k(
                            "-n",
                            "demo",
                            "scale",
                            "deployment/" + deploy,
                            "--replicas=" + ("1" if label == "load" else "0"),
                        )
                    meta["phases"].append({"phase": label, "seconds": seconds, "at": now()})
                    save(output / "metadata.json", meta)
                    deadline = time.monotonic() + seconds
                    while time.monotonic() < deadline:
                        if proc.poll() is not None:
                            raise ValueError("manager log stream ended early")
                        version = watch(events, version)
                        print(json.dumps(sample(label)), file=values, flush=True)
                        time.sleep(max(0, min(4, deadline - time.monotonic())))
                    snapshot(label)
                if get_pod() != manager:
                    raise ValueError("manager identity changed during capture")
                k("-n", NS, "scale", "deployment/" + MANAGER, "--replicas=0")
                k(
                    "-n",
                    NS,
                    "wait",
                    "--for=delete",
                    "pod/" + manager["name"],
                    "--timeout=60s",
                    timeout=75,
                )
                try:
                    meta["log_exit"] = proc.wait(timeout=20)
                except subprocess.TimeoutExpired as exc:
                    raise ValueError("manager log stream did not finish") from exc
                snapshot("after")
                watch(events, version)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=10)
    create("reader")
    k("-n", NS, "wait", "--for=condition=Ready", "pod/capture-reader", "--timeout=90s")
    with (output / "decision.jsonl").open("xb") as trace:
        k(
            "-n",
            NS,
            "exec",
            "capture-reader",
            "-c",
            "reader",
            "--",
            "/capture-reader",
            "export",
            stdout=trace,
        )
    meta["exported_at"] = now()


def capture_cluster(upstream, run, output, *, apply=False):
    if not apply:
        raise ValueError("cluster-capture requires --apply")
    info = preflight_cluster(upstream, run, output)
    meta = {"build": info["build"], "run": run, "started_at": now(), "state": "incomplete"}
    save(output / "metadata.json", meta)
    try:
        with tempfile.TemporaryDirectory(prefix="replay-") as folder:
            tmp = Path(folder)
            build_images(Path(upstream).resolve(), tmp, output)
            with isolated(tmp, run, meta) as client:
                save(output / "metadata.json", meta)
                collect(client, output, meta)
        meta["state"] = "exported"
    except Exception as exc:
        meta["error"] = str(exc)[:1000]
        raise
    finally:
        meta["sha256"] = {
            p.name: fingerprint(p)
            for p in output.iterdir()
            if p.is_file() and p.name != "metadata.json"
        }
        save(output / "metadata.json", meta)
    summary = check_batch(output, upstream)
    save(output / "summary.json", summary)
    return summary
