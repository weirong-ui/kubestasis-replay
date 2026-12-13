"""Check example data and optionally run the upstream Go decision engine."""
import collections
import datetime as dt
import hashlib
import json
import pathlib
import subprocess
import sys
import tempfile

kit = pathlib.Path(__file__).resolve().parents[1]


def load(file):
    return json.loads((kit / file).read_text(encoding="utf-8"))


def verify():
    manifest = load("manifest.json")
    for file, digest in manifest["files"].items():
        assert hashlib.sha256((kit / file).read_bytes()).hexdigest() == digest, file
    answers = load("grading/answers.json")
    assert len({a["id"] for a in answers}) == len(answers) == 18
    views = {}
    for a in answers:
        data = load("cases/" + a["id"] + ".json")
        assert not (set(data) - {"id", "question", "task", "evidence"})
        e = data["evidence"]
        assert not any(k in json.dumps(e) for k in ['"reason_code"', '"required"', '"verdict"'])
        if a["id"].startswith("P"):
            assert set(e) == {"input", "votes", "policy"}
        if a["id"].startswith("E"):
            assert e["known"] == {"action": a["action"], "to": a["to"]}
        views[a["id"]] = e
    first = views["D01"]
    assert {k:v for k,v in first.items() if k != "metrics"} == views["D02"]
    held = first["samples"]["rows"]
    metrics = first["metrics"]["rows"]
    assert len(held) == 53 and len(set(r[-1] for r in held)) == 1
    assert metrics[0][-1] == "54" and metrics[-1][-1] == "58"
    assert {r[-2] for r in metrics} == {held[0][-1]}
    times = [r[1] for r in first["nodes"]["rows"]]
    assert all(times[1] <= r[1] < times[3] for r in metrics + held)
    part = views["D03"]
    assert views["D04"] == {"samples": part["samples"]}
    rows = part["samples"]["rows"]
    new = next(r for r in rows if r[-1] != rows[0][-1])
    assert (dt.datetime.fromisoformat(new[1]) - dt.datetime.fromisoformat(part["injection"]["t"])).total_seconds() == 21.955
    assert views["D05"] == views["D06"]
    ha = views["D05"]
    assert len(ha["samples"]["rows"]) == 34
    assert max(int(x[-1]) for x in ha["samples"]["rows"]) == 2
    counter = collections.defaultdict(int)
    assert len(set(t[1] for t in ha["metrics"]["rows"])) == 13
    for line, timestamp, pod, value in ha["metrics"]["rows"]:
        counter[pod] = max(counter[pod], int(value))
    assert sum(counter.values()) == 4
    for name in ("P1","P2","P3"):
        data = views["D07" if name=="P2" else "D08"][name]
        rows = data["replicas"]["rows"]
        downs = [int(b[1]) for a,b in zip(rows,rows[1:]) if int(a[-1]) > int(b[-1])]
        assert downs == {"P1":[890,1010,1130],"P2":[935,950],"P3":[895,1015,1135]}[name]
        near = [i for i,t,k in data["failures"]["rows"] if any(abs(t-s)<=30 for s in downs)]
        assert near == ([22] if name == "P2" else [])
    print("PASS: 18 case files, projections, historical timing, counts and window checks")
    return manifest


def upstream(target, manifest):
    root = pathlib.Path(target).resolve()
    commit = subprocess.check_output(["git","rev-parse","HEAD"],cwd=root,text=True).strip()
    if commit != manifest["repo"]:
        raise ValueError("Expected Git checkout " + manifest["repo"])
    for rel, meta in load("verify/sources.json").items():
        raw = (root / "docs" / rel).read_bytes().replace(b"\r\n", b"\n")
        assert hashlib.sha256(raw).hexdigest() == meta["sha256_lf"], rel
    extra = root / "internal/scaler/replay_check_test.go"
    if extra.exists():
        raise FileExistsError(str(extra))
    with tempfile.TemporaryDirectory() as tmp:
        overlay = pathlib.Path(tmp)/"overlay.json"
        overlay.write_text(json.dumps({"Replace": {str(extra):str(kit/"verify/replay_check_test.go")}}), encoding="utf-8")
        subprocess.run(["go","test","-overlay="+str(overlay),"-count=1","-run","^TestReplayPlanExamples$","-v","./internal/scaler"],cwd=root,check=True)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run without -O so the checks are active.")
    manifest = verify()
    if len(sys.argv) == 2:
        upstream(sys.argv[1], manifest)
