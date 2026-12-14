import json
from pathlib import Path

import pytest

from replay.engine import inspect_trace


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("to", True),
        ("to", 1.0),
        ("to", "1"),
        ("to", -1),
        ("action", "hold"),
        ("reason_code", ""),
        ("timer_op", "unknown"),
    ],
)
def test_reject_invalid_decisions(tmp_path, key, value):
    sample = json.loads(Path("tests/fixtures/boundary.jsonl").read_text("utf-8"))
    sample["input"].update(current=2, window_s=0)
    sample["decision"].update(action="ScaleDown", to=1, reason_code="scale_down")
    sample["decision"][key] = value
    path = tmp_path / "row.jsonl"
    path.write_text(json.dumps(sample), "utf-8")
    result = inspect_trace(path)
    assert result["issues"] == [{"line": 1, "reason": "invalid decision." + key}]
    assert result["records"][0]["status"] == "incomplete"
