"""Hash-checked import. One SQLite database contains only public evidence."""

import csv
import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from . import BASE, KIT, LOCAL
from .views import CASES, ns, project, rows, source, utc


def read(path):
    return json.loads(path.read_text("utf-8"))


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_cases():
    if (
        digest(KIT / "manifest.json")
        != "d627ffba5c5181426a07538cd93fe3a3aaf3375e916f35ab98c48e2383828232"
    ):
        raise ValueError("unexpected manifest")
    manifest = read(KIT / "manifest.json")
    if manifest["repo"] != BASE:
        raise ValueError("unexpected baseline")
    for cid in CASES:
        key = f"cases/{cid}.json"
        path = KIT / key
        if digest(path) != manifest["files"][key]:
            raise ValueError("hash mismatch " + key)
        view = project(read(path))
        if view["id"] != cid:
            raise ValueError("wrong case id")
        yield view


def import_cases(db=LOCAL / "views.sqlite"):
    db.parent.mkdir(parents=True, exist_ok=True)
    summary = {}
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("CREATE TABLE IF NOT EXISTS cases (id TEXT PRIMARY KEY, data TEXT)")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS evidence (case_id TEXT, ref TEXT, stamp INTEGER, path TEXT, PRIMARY KEY(case_id,ref))"
        )
        conn.execute("DELETE FROM evidence")
        conn.execute("DELETE FROM cases")
        for v in load_cases():
            cid = v["id"]
            conn.execute("INSERT INTO cases VALUES (?,?)", (cid, json.dumps(v, ensure_ascii=False)))
            records = [(cid, r["ref"], ns(r["time"]), source(cid, r["kind"])) for r in rows(v)]
            conn.executemany("INSERT INTO evidence VALUES (?,?,?,?)", records)
            times = [t for _, _, t, _ in records]
            summary[cid] = {
                "rows": len(records),
                "range": [utc(min(times)), utc(max(times))] if times else None,
            }
    return {"run_id": "dev-v0.1", "sha256": digest(KIT / "manifest.json"), "cases": summary}


def get_case(cid, db=LOCAL / "views.sqlite"):
    if cid not in CASES:
        raise KeyError(cid)
    with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        record = conn.execute("SELECT data FROM cases WHERE id=?", (cid,)).fetchone()
        if not record:
            raise KeyError(cid)
        return project(json.loads(record[0]))


def verify_sources(root: Path):
    """Compare selected fields with their physical lines, including relative telemetry times."""
    paths = read(KIT / "verify/sources.json")
    data = {}
    for path, meta in paths.items():
        raw = (root / "docs" / path).read_bytes().replace(b"\r\n", b"\n")
        if hashlib.sha256(raw).hexdigest() != meta["sha256_lf"]:
            raise ValueError("source hash mismatch " + path)
        lines = raw.decode("utf-8-sig").splitlines()
        if path.endswith(".csv"):
            data[path] = [None, None, *csv.DictReader(lines)]
        elif path.endswith(".jsonl"):
            data[path] = [None, *map(json.loads, lines)]
        else:
            data[path] = [None, *lines]
    count = 0
    for v in load_cases():
        for trial in ("P1", "P2", "P3"):
            if trial in v["evidence"]:
                meta = data[f"benchmark/telemetry-pilot/run-{trial}.meta.txt"]
                if "started_at=" + v["evidence"][trial]["starts_utc"] not in meta:
                    raise ValueError(f"{trial} started_at mismatch")
                declared = v["evidence"][trial].get("failures_events")
                # Source arrays reserve index zero so JSONL line numbers start at one.
                observed = len(data[source(v["id"], trial + ".failures")]) - 1
                if f"failures_events={observed}" not in meta:
                    raise ValueError(f"{trial} incomplete failure stream")
                if declared is not None and declared != observed:
                    raise ValueError(f"{trial} failures_events mismatch")
        for r in rows(v):
            path = source(v["id"], r["kind"])
            orig = data[path][r["line"]]
            if path.endswith(".jsonl"):
                ok = orig["kind"] == r["event"]
                ok = ok and abs(ns(orig["ts"]) - ns(r["time"])) < 1000
            elif isinstance(orig, str):
                ok = orig.split()[0] == r["time"]
            else:
                ok = all(
                    orig[k] == val
                    for k, val in r.items()
                    if k not in ("ref", "kind", "line", "time")
                )
                if "ts_ms" in orig:
                    ok = ok and int(orig["ts_ms"]) * 10**6 == ns(r["time"])
            if not ok:
                raise ValueError(f"{path}:{r['line']} mismatch")
            count += 1
    return {"files": len(data), "references": count}
