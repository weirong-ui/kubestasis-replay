"""Read one consistent snapshot for grading, review assignment and local playback."""

import hashlib
import json
from dataclasses import dataclass

from .ingest import KIT, digest, load_cases
from .provenance import PROTOCOL
from .runners import METHODS, SUITES, Config, reject_constant


def _unique_object(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("duplicate key in batch JSON")
    return data


def decode_line(raw):
    item = json.loads(
        raw.decode("utf-8"), object_pairs_hook=_unique_object, parse_constant=reject_constant
    )
    if not isinstance(item, dict) or not isinstance(item.get("config"), dict):
        raise TypeError("invalid batch record")
    if ("suite" in item) != ("planned_repeats" in item):
        raise ValueError("incomplete batch plan")
    if "suite" in item and (
        item["suite"] not in SUITES
        or type(item["planned_repeats"]) is not int
        or item["planned_repeats"] not in (1, 3)
    ):
        raise ValueError("invalid batch plan")
    Config(**item["config"])
    return item


@dataclass
class BatchLog:
    items: dict
    views: dict
    config: dict
    manifest: str
    sha256: str
    suite: str
    rounds: list[int]


def read_batch(path, *, complete=False):
    raw = path.read_bytes()
    if not raw:
        raise ValueError("empty batch")
    manifest = digest(KIT / "manifest.json")
    items = {}
    rounds = set()
    for i, line in enumerate(raw.splitlines(), 1):
        item = decode_line(line)
        if item.get("protocol") != PROTOCOL:
            raise ValueError("untraceable: use the matching protocol to grade legacy records")
        if i == 1:
            suite = item.get("suite", "dev")
            planned = item.get("planned_repeats")
            views = {v["id"]: v for v in load_cases() if v["id"][0] in SUITES[suite]}
            config = item["config"]
        if item.get("suite", "dev") != suite or item.get("planned_repeats") != planned:
            raise ValueError("mixed batch plans")
        if item.get("manifest") != manifest:
            raise ValueError("manifest mismatch")
        if config != item["config"]:
            raise ValueError("mixed configurations")
        cid, method, n = item.get("case"), item.get("method"), item.get("repeat")
        key = f"{n}/{method}/{cid}"
        if (
            cid not in views
            or method not in METHODS
            or type(n) is not int
            or not 1 <= n <= (planned or 3)
        ):
            raise ValueError("invalid batch " + key)
        if key in items:
            raise ValueError("invalid batch: duplicate entry " + key)
        items[key] = item
        rounds.add(n)
    expected = planned or max(rounds)
    if complete and (expected not in (1, 3) or len(items) != len(views) * expected * len(METHODS)):
        raise ValueError("incomplete batch")
    return BatchLog(
        items, views, config, manifest, hashlib.sha256(raw).hexdigest(), suite, sorted(rounds)
    )
