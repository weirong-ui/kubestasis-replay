"""Preflight candidate metadata without loading, scoring or publishing holdout answers."""

import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path

from .ingest import KIT, digest, load_cases, read
from .views import CASES, rows, source

# Conservative groups, not labels or inferred model capabilities.
FAMILIES = {
    "S1": "leader-activity",
    "S3b": "leader-handoff",
    "HA": "scaling-writes",
    "P2": "failure-window",
    "P1/P3": "failure-window",
    "Decide": "controlled-scaling",
}
FIELDS = {"id", "family", "runs", "sources", "evidence_sha256"}


def evidence_digest(evidence):
    data = json.dumps(
        evidence, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def development():
    path = KIT / "verify/sources.json"
    if digest(path) != read(KIT / "manifest.json")["files"]["verify/sources.json"]:
        raise ValueError("unexpected source manifest")
    files = read(path)
    records = []
    for view in load_cases():
        cid = view["id"]
        group = CASES[cid]
        sources = {source(cid, r["kind"]) for r in rows(view)}
        if group in ("P2", "P1/P3"):
            sources.update(f"benchmark/telemetry-pilot/run-{t}.meta.txt" for t in group.split("/"))
        if not sources:
            # Controlled inputs are generated fixtures with no telemetry file.
            sources = {f"cases/{cid}.json"}
            hashes = [digest(KIT / f) for f in sources]
        else:
            hashes = [files[f]["sha256_lf"] for f in sources]
        records.append(
            {
                "id": cid,
                "family": FAMILIES[group],
                "runs": group.split("/"),
                "sources": sorted(set(hashes)),
                "evidence_sha256": evidence_digest(view["evidence"]),
            }
        )
    return records


def _validate(entries):
    if not isinstance(entries, list) or not entries:
        raise ValueError("empty or invalid split")
    seen = set()
    for i, row in enumerate(entries, 1):
        if not isinstance(row, dict) or set(row) != FIELDS:
            raise ValueError(f"invalid metadata fields at entry {i}")
        for key in ("sources", "runs"):
            values = row[key]
            if (
                not isinstance(values, list)
                or not values
                or not all(isinstance(s, str) for s in values)
                or len({s.lower() for s in values}) != len(values)
            ):
                raise ValueError(f"invalid {key} at entry {i}")
        for value in (row["id"], row["family"], *row["runs"]):
            if not isinstance(value, str) or not re.fullmatch(
                "[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}", value
            ):
                raise ValueError(f"invalid identifier at entry {i}")
        for value in (row["evidence_sha256"], *row["sources"]):
            if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
                raise ValueError(f"invalid SHA-256 at entry {i}")
        if row["id"].lower() in seen:
            raise ValueError("duplicate case ID")
        seen.add(row["id"].lower())


def _tags(row):
    yield "id", row["id"].lower()
    yield "family", row["family"].lower()
    yield "evidence", row["evidence_sha256"]
    for run in row["runs"]:
        yield "run", run.lower()
    for sha in row["sources"]:
        yield "source", sha


def check_split(candidate=None, save=None):
    dev = development()
    _validate(dev)
    grouped = defaultdict(list)
    index = defaultdict(set)
    for row in dev:
        grouped[row["family"]].append(row["id"])
        for tag in _tags(row):
            index[tag].add(row["id"])
    report = {"development": len(dev), "families": dict(grouped), "holdout_checked": 0}
    # Already used for regression. Exclude the inputs without adding model cases.
    sweep = read(Path("reports/sweep-sources.json"))
    for run, sources in sweep.items():
        index["run", run.lower()].add("sweep/" + run)
        for sha in sources.values():
            if sha != hashlib.sha256(b"").hexdigest():
                index["source", sha].add("sweep/" + run)
    report["regression_runs"] = len(sweep)
    if candidate:
        data = read(candidate)
        _validate(data)
        conflicts = []
        for i, row in enumerate(data, 1):
            overlaps = defaultdict(set)
            for tag in _tags(row):
                if tag in index:
                    overlaps[tag[0]].update(index[tag])
            if overlaps:
                conflicts.append(
                    {"entry": i, "matches": {k: sorted(v) for k, v in overlaps.items()}}
                )
        if conflicts:
            raise ValueError("development overlap: " + json.dumps(conflicts))
        report["holdout_checked"] = len(data)
    if save:
        save.parent.mkdir(parents=True, exist_ok=True)
        with save.open("x", encoding="utf-8", newline="\n") as f:
            json.dump(dev, f, ensure_ascii=False, indent=2)
            f.write("\n")
    return report
