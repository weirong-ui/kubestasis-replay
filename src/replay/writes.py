"""Check recorded Reconcile writes independently of the Go decision replay."""

from .views import ns


def check_writes(stages, decision, snapshot):
    """Return (consistent, issues). Unknown observations cannot establish consistency."""
    action = decision["action"]
    op = decision["timer_op"]
    before = snapshot["below"]
    timer_changed = (op == "clear" and before is not None) or (
        op == "set" and (before is None or ns(before) != ns(snapshot["now"]))
    )
    # An omitted timer in v1 records does not mean that a patch failed.
    required = {
        "timer": timer_changed,
        "prewrite": action != "None",
        "spec": action != "None",
        "status": True,
    }
    issues = []
    stopped = None
    uncertain = False
    for stage, expected in required.items():
        if stage == "timer" and stage not in stages and not expected:
            continue
        state = stages.get(stage, "unknown")
        if state == "unknown":
            uncertain = True
            continue
        attempted = state in ("ok", "failed")
        if stopped:
            if attempted:
                issues.append(f"{stage}_after_{stopped}")
            continue
        if not expected:
            if attempted:
                issues.append(f"unexpected_{stage}")
        elif state == "not_attempted":
            # A trace can end before the next patch (e.g. Apply failed on Get).
            uncertain = True
            stopped = f"{stage}_not_attempted"
        if state == "failed":
            stopped = f"{stage}_failure"

    if issues:
        return False, issues
    return (None if uncertain else True), []
