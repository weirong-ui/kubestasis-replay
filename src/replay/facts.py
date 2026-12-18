"""Dispatch projected drill views without exposing summaries to model workers."""

from dataclasses import dataclass, field

from .analyzers import failure_window, leader_activity, leader_handoff, scaling_writes
from .views import CASES

ANALYZERS = {
    "S1": leader_activity,
    "S3b": leader_handoff,
    "HA": scaling_writes,
    "P2": failure_window,
    "P1/P3": failure_window,
}


@dataclass
class Findings:
    claims: list[dict] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    limits: list[str] = field(default_factory=list)
    summary: dict = field(default_factory=dict)

    def claim(self, text, *refs):
        self.claims.append({"text": text, "refs": list(refs)})


def describe(view):
    cid = view["id"]
    analyzer = ANALYZERS.get(CASES[cid])
    if analyzer is None:
        raise ValueError("policy questions require Go replay")
    report = Findings()
    analyzer.analyze(view, report)
    return {
        "case": cid,
        "verdict": "insufficient" if report.missing else "answer",
        "claims": report.claims,
        "missing": report.missing,
        "limits": report.limits,
        "summary": report.summary,
    }


def event_windows(view):
    analyzer = ANALYZERS.get(CASES[view["id"]])
    windows = getattr(analyzer, "event_windows", None)
    return windows(view) if windows else []
