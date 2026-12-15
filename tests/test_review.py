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


def test_group_only_matching_exchanges_and_expand_resolved_decisions(cases, tmp_path):
    path = tmp_path / "local.jsonl"
    folder = tmp_path / "review"
    answer = {
        "case": "D02",
        "verdict": "insufficient",
        "claims": [{"text": "Unknown", "refs": ["nodes:299"]}],
        "limits": [],
        "missing": ["metrics"],
    }
    records = []
    for n, method in [(1, "direct"), (2, "direct"), (3, "direct"), (1, "retrieval")]:
        content = json.dumps(answer) + (" " if n == 3 else "")

        def ask(*args, content=content):
            return {
                "choices": [{"message": {"content": content}}],
                "usage": {"prompt_tokens": 99, "completion_tokens": 22},
            }

        item = attempt(cases["D02"], method, Config("local"), ask)
        assert item["status"] == "ok"
        records.append(dict(item, repeat=n, manifest=digest(KIT / "manifest.json")))
    path.write_text("\n".join(map(json.dumps, records)), "utf-8")
    assert create_packets(path, tmp_path / "all")["per_reviewer"] == 4
    stats = create_packets(path, folder, group_identical=True)
    assert stats["per_reviewer"] == 3 and stats["eligible_attempts"] == 4
    private_path = folder / "coordinator.json"
    private = json.loads(private_path.read_text("utf-8"))
    assert private["groups"] == {
        "1/direct/D02": ["1/direct/D02", "2/direct/D02"],
        "3/direct/D02": ["3/direct/D02"],
        "1/retrieval/D02": ["1/retrieval/D02"],
    }
    for name, mapping in private["assignments"].items():
        reviews = {}
        for key, rep in mapping.items():
            yes = rep == "3/direct/D02" or (name == "A" and rep == "1/direct/D02")
            reviews[key] = {"pass": yes, "supported": int(yes), "claim_support": [yes]}
        (folder / name / "review.json").write_text(json.dumps(reviews), "utf-8")
    assert reconcile(path, folder) == {"disputed": 1, "pending": 1, "resolved": 2}
    before = json.loads((folder / "agreement.json").read_text("utf-8"))
    assert before["pass"] == before["claim_support"]
    assert before["pass"] == {
        "total": 3,
        "both_yes": 1,
        "both_no": 1,
        "a_yes_b_no": 1,
        "a_no_b_yes": 0,
        "agreement": 2 / 3,
        "cohen_kappa": 0.4,
    }
    partial = read_decisions(path, folder / "resolved.json")
    assert set(partial) == {"3/direct/D02", "1/retrieval/D02"}
    final = tmp_path / "final.json"
    final.write_text(
        json.dumps({"1/direct/D02": {"pass": False, "supported": 0, "note": "missing data"}}),
        "utf-8",
    )
    assert reconcile(path, folder, final)["resolved"] == 3
    assert json.loads((folder / "agreement.json").read_text("utf-8")) == before
    decisions = read_decisions(path, folder / "resolved.json")
    assert len(decisions) == 4
    assert decisions["1/direct/D02"] == decisions["2/direct/D02"] == {"pass": False, "supported": 0}
    assert decisions["3/direct/D02"]["pass"]
    private["groups"]["1/direct/D02"].append("1/retrieval/D02")
    private_path.write_text(json.dumps(private), "utf-8")
    with pytest.raises(ValueError, match="incorrect review groups"):
        reconcile(path, folder, final)


def test_degenerate_agreement():
    from replay.review import _agreement

    assert _agreement([])["cohen_kappa"] is None
    assert _agreement([])["agreement"] is None
    constant = _agreement([(False, False)] * 3)
    assert constant["agreement"] == 1
    assert constant["cohen_kappa"] is None
    assert _agreement([(True, False), (False, True)])["cohen_kappa"] == -1
