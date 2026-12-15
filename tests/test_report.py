import csv
import json

import pytest

from replay import runners
from replay.comparison import compare_fields
from replay.grading import grade
from replay.ingest import digest
from replay.report_check import check_report, load_report
from replay.runners import Config, attempt, batch


def generate(tmp_path, cases, monkeypatch, *, field_refs=False):
    dest = tmp_path / ("fields" if field_refs else "baseline")

    def fake(cfg, messages, *args):
        cid = json.loads(messages[1]["content"])["id"]
        ref = "input.current" if cfg.field_refs else "input:current"
        answer = {
            "case": cid,
            "action": "None",
            "to": 5,
            "claims": [{"text": "private example", "refs": [ref]}],
            "verdict": "answer",
            "limits": [],
            "missing": [],
        }
        return {
            "choices": [{"message": {"content": json.dumps(answer)}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 30},
        }

    monkeypatch.setattr(runners, "attempt", lambda v, m, c: attempt(v, m, c, fake))
    path = dest / "log.jsonl"
    batch(
        path,
        cases.values(),
        Config("stub", structured=True, field_refs=field_refs),
        suite="policy" if field_refs else "dev",
    )
    grade(path, dest)
    return dest


def rewrite(out, change):
    csv_path = out / "scores.csv"
    with csv_path.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    change(rows)
    with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    path = out / "metadata.json"
    meta = json.loads(path.read_text("utf-8"))
    meta["scores_sha256"] = digest(csv_path)
    path.write_text(json.dumps(meta), "utf-8")


def test_verify_without_model_or_log(tmp_path, cases, monkeypatch):
    folder = generate(tmp_path, cases, monkeypatch, field_refs=True)
    (folder / "log.jsonl").unlink()
    report = check_report(folder)
    assert report["scores"] == 30 and report["grade_counts"] == {
        "pass": 6,
        "pending": 15,
        "wrong_decision": 9,
    }
    assert all("private example" not in path.read_text("utf-8") for path in folder.iterdir())
    table = folder / "report.md"
    original = table.read_text("utf-8")
    table.write_text(original.replace("2/5", "3/5"), "utf-8")
    with pytest.raises(ValueError, match="computed tables"):
        check_report(folder)
    (folder / "scores.csv").write_bytes(b"changed")
    with pytest.raises(ValueError, match="digest"):
        check_report(folder)


@pytest.mark.parametrize(
    ("key", "value", "error"),
    [
        ("to", 4, "prediction mismatch"),
        ("decision_match", "false", "invalid boolean"),
        ("grade", "pass", "grade mismatch"),
        ("prompt_sha256", "other", "prompt mismatch"),
        ("observed_rows", 2, "inconsistent coverage"),
        ("tools", 1, "inconsistent coverage"),
        ("input_tokens", -1, "negative"),
        ("latency_ms", "NaN", "invalid latency"),
    ],
)
def test_public_checker_recomputes_diagnostics(tmp_path, cases, monkeypatch, key, value, error):
    out = generate(tmp_path, cases, monkeypatch)
    assert check_report(out)["scores"] == 54

    def edit(rows):
        next(r for r in rows if r["id"] == "1/direct/P01")[key] = value

    rewrite(out, edit)
    with pytest.raises(ValueError, match=error):
        load_report(out)


def test_report_for_preflight(tmp_path, cases):
    path = tmp_path / "log.jsonl"
    batch(path, cases.values(), Config())
    grade(path, tmp_path)
    assert check_report(tmp_path)["grade_counts"] == {"unrun": 54}


def test_paired_comparison(tmp_path, cases, monkeypatch):
    base = generate(tmp_path, cases, monkeypatch)
    changed = generate(tmp_path, cases, monkeypatch, field_refs=True)
    result = compare_fields(base, changed)
    assert "共 30 对" in result
    assert "| P/E 格式与引用 | 0 | 0 | 30 | 0 |" in result
    assert "| P 动作与目标 | 6 | 0 | 0 | 9 |" in result
    assert "| P 自动判分 | 0 | 0 | 6 | 9 |" in result
    for first, second in ((base, base), (changed, base), (changed, changed)):
        with pytest.raises(ValueError, match="matching model"):
            compare_fields(first, second)
    preflight = tmp_path / "preflight"
    path = tmp_path / "dry"
    batch(path, cases.values(), Config())
    grade(path, preflight)
    with pytest.raises(ValueError, match="matching model"):
        compare_fields(preflight, changed)
