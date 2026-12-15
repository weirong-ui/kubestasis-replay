import json
from pathlib import Path

import pytest

from replay.splits import check_split, development, evidence_digest


def candidate():
    return {
        "id": "N01",
        "family": "new-family",
        "runs": ["new-run"],
        "sources": ["a" * 64],
        "evidence_sha256": "b" * 64,
    }


def test_dev_manifest(tmp_path):
    target = tmp_path / "dev.json"
    report = check_split(save=target)
    assert target.read_bytes() == Path("reports/dev-split.json").read_bytes()
    assert report["holdout_checked"] == 0 and report["development"] == 18
    assert report["families"]["failure-window"] == ["D07", "D08"]
    data = {v["id"]: v for v in development()}
    assert set(data["D02"]["sources"]) < set(data["D01"]["sources"])
    assert len(data["D08"]["sources"]) == 6 and data["D08"]["runs"] == ["P1", "P3"]
    assert len({s for r in data.values() if r["id"].startswith("D") for s in r["sources"]}) == 16
    assert evidence_digest({"b": "新", "a": 1}) == evidence_digest({"a": 1, "b": "新"})
    with pytest.raises(FileExistsError):
        check_split(save=target)


@pytest.mark.parametrize(
    ("key", "match"),
    [
        ("id", "id"),
        ("family", "family"),
        ("runs", "run"),
        ("sources", "source"),
        ("evidence_sha256", "evidence"),
    ],
)
def test_collisions_are_reported_without_private_material(tmp_path, key, match):
    record = candidate()
    d8 = next(v for v in development() if v["id"] == "D08")
    record[key] = d8[key]
    if key == "runs":
        record[key] = ["new-run", "p3"]
    path = tmp_path / "metadata.json"
    path.write_text(json.dumps([record]), "utf-8")
    with pytest.raises(ValueError, match="development overlap") as exc:
        check_split(path)
    assert f'"{match}"' in str(exc.value) and "D08" in str(exc.value)
    assert "new-run" not in str(exc.value) and "new-family" not in str(exc.value)


def test_invalid_and_disjoint_candidates(tmp_path):
    path = tmp_path / "candidate.json"
    a = candidate()
    assert check_split()["holdout_checked"] == 0
    for records in [
        [],
        [a, a],
        [dict(a, runs=[])],
        [dict(a, sources=["bad"])],
        [dict(a, answer="invalid")],
    ]:
        path.write_text(json.dumps(records), "utf-8")
        with pytest.raises(ValueError):
            check_split(path)
    path.write_text(json.dumps([a]), "utf-8")
    assert check_split(path)["holdout_checked"] == 1


def test_regression_data_is_excluded_without_inventing_model_cases(tmp_path):
    sweep = json.loads(Path("reports/sweep-sources.json").read_text("utf8"))
    path = tmp_path / "metadata.json"
    for patch in ({"runs": ["s0-5"]}, {"sources": [sweep["S0-5"]["csv"]]}):
        path.write_text(json.dumps([{**candidate(), **patch}]), "utf8")
        with pytest.raises(ValueError, match="sweep/S0-5"):
            check_split(path)
    path.write_text(
        json.dumps([dict(candidate(), sources=[sweep["A2"]["failures.jsonl"]])]), "utf8"
    )
    result = check_split(path)
    assert result["development"] == 18 and result["regression_runs"] == 28
