import json

import pytest

from replay.facts import describe
from replay.ingest import KIT, digest
from replay.review import create_packets, read_decisions, reconcile
from replay.runners import Config, attempt


def test_blind_review(cases, tmp_path):
    path = tmp_path / "run.jsonl"
    out = tmp_path / "packets"
    with path.open("w", encoding="utf-8") as f:
        for cid in ("D01", "D02"):
            v = cases[cid]
            answer = describe(v)

            def ask(*args, body=answer):
                return {
                    "choices": [{"message": {"content": json.dumps(body)}}],
                    "usage": {"prompt_tokens": 99, "completion_tokens": 22},
                }

            item = attempt(v, "direct", Config("local-hidden-model"), ask)
            print(json.dumps(dict(item, repeat=1, manifest=digest(KIT / "manifest.json"))), file=f)
    assert create_packets(path, out)["per_reviewer"] == 2
    with pytest.raises(ValueError, match="incomplete"):
        reconcile(path, out)
    ids = []
    for name in ("A", "B"):
        folder = out / name
        data = (folder / "answers.jsonl").read_text("utf-8")
        form = (folder / "review.html").read_text("utf-8")
        assert "local-hidden-model" not in form and "1/direct" not in form
        assert "coordinator" not in form and "request_sha256" not in form
        assert (
            "local-hidden-model" not in data and '"method"' not in data and '"required"' not in data
        )
        rows = [json.loads(line) for line in data.splitlines()]
        assert all(r["cited"] for r in rows)
        ids.append({r["id"] for r in rows})
        assert all(r["id"] in form for r in rows)
        review = {
            r["id"]: {
                "pass": name == "A" or r["answer"]["case"] != "D02",
                "supported": len(r["answer"]["claims"]),
            }
            for r in rows
        }
        (folder / "review.json").write_text(json.dumps(review), "utf-8")
    assert not ids[0] & ids[1]
    assert not any(code in form for code in ids[0])
    assert reconcile(path, out) == {"disputed": 1, "resolved": 1, "pending": 1}
    decision = out / "adjudication.json"
    decision.write_text(
        json.dumps({"1/direct/D02": {"pass": False, "supported": 1, "note": "one unsupported"}}),
        "utf-8",
    )
    assert reconcile(path, out, decision)["pending"] == 0
    decisions = read_decisions(path, out / "resolved.json")
    assert not decisions["1/direct/D02"]["pass"]
    assert decisions["1/direct/D01"]["pass"]
    path.write_text(path.read_text("utf-8").replace("local-hidden-model", "another-model"), "utf-8")
    with pytest.raises(ValueError, match="review batch mismatch"):
        read_decisions(path, out / "resolved.json")
    path.write_text("", encoding="utf-8")
    with pytest.raises(ValueError, match="changed"):
        reconcile(path, out)


def test_claim_disagreement_and_incomplete_flags(tmp_path):
    path = tmp_path / "review-log.jsonl"
    path.write_text("test", "utf-8")
    data = {
        "batch_sha256": digest(path),
        "assignments": {"A": {"alpha": "entry"}, "B": {"beta": "entry"}},
        "claims": {"entry": 2},
    }
    (tmp_path / "coordinator.json").write_text(json.dumps(data), "utf-8")
    for folder, key, flags in (("A", "alpha", [True, False]), ("B", "beta", [False, True])):
        (tmp_path / folder).mkdir()
        row = {"pass": False, "supported": 1, "claim_support": flags}
        (tmp_path / folder / "review.json").write_text(json.dumps({key: row}), "utf-8")
    assert reconcile(path, tmp_path) == {"disputed": 1, "resolved": 0, "pending": 1}
    row["claim_support"] = [True, None]
    (tmp_path / "A" / "review.json").write_text(json.dumps({"alpha": row}), "utf-8")
    with pytest.raises(ValueError, match="claim support"):
        reconcile(path, tmp_path)
