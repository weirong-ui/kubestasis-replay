"""Trusted KubeStasis sources for v1 snapshots. Historical studies stay pinned to BASE."""

import subprocess
from pathlib import Path

from . import BASE

# Extend only after checking the input schema, Decide and the controller write path.
INSPECT_FIX = "0ed8c470b2013a7e2fbb77d7ac54b392ac709f0d"
DECISION_SINK = "b2e7b5a3287202a37406979e75352cd4a8a073d1"
CAPTURE_OVERLAY = "e0fdaf387d75020d4279983c5f41a2a7c84a1e8d"
NATIVE_BUILDS = frozenset({DECISION_SINK, CAPTURE_OVERLAY})
TRACE_BUILDS = NATIVE_BUILDS | {BASE, INSPECT_FIX}


def trace_checkout(root):
    """Identify an explicitly provided worktree without fetching or switching revisions."""
    root = Path(root).resolve(strict=True)

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=root, text=True).strip()

    if git("rev-parse", "--show-prefix"):
        raise ValueError(f"Expected the root of an upstream checkout: {root}")
    build = git("rev-parse", "HEAD")
    if build not in TRACE_BUILDS:
        raise ValueError(f"Unsupported upstream commit {build} at {root}")
    if git("status", "--porcelain", "--untracked-files=all"):
        raise ValueError(f"Need a clean upstream checkout at {build}: {root}")
    return root, build


def trace_sources(roots, required):
    """Resolve all builds before starting any Go process, regardless of argument order."""
    if not isinstance(roots, (list, tuple)):
        roots = [roots]
    sources = {}
    for root in roots:
        path, build = trace_checkout(root)
        if build in sources:
            raise ValueError(f"Duplicate --upstream for {build}")
        sources[build] = path
    missing = sorted(set(required) - sources.keys())
    if missing:
        raise ValueError("Missing --upstream for " + ", ".join(missing))
    return sources
