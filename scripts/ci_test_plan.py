"""Select CI suites only for a verified develop PR merge checkout."""

from __future__ import annotations

import json
import os
from pathlib import Path

from check_fast import (
    OFFLINE_PLUGINS,
    WORKSPACE_PLUGINS,
    Git,
    _git,
    api_changes,
    push_area,
    python_suites,
    frontend_tasks,
    ui_scope,
)

FULL_ROOTS = [
    "tests",
    "clients/python/tests",
    "sdks/python/tests",
    "sdks/plugin-python/tests",
    *(f"plugins/{name}/tests" for name in sorted(WORKSPACE_PLUGINS)),
]


def changed_areas(base: str, head: str, git: Git) -> set[str] | None:
    """Diff the tested merge against its first parent. Never interpolate ref names."""
    if not base or not head:
        return None
    status, parents, _ = git(["rev-parse", "HEAD^1", "HEAD^2"])
    if status or parents.splitlines() != [base, head]:
        return None
    status, names, _ = git(["diff", "--no-renames", "-z", "--name-only", "HEAD^1", "HEAD", "--"])
    if status or not names:
        return None
    areas = set()
    for name in names.rstrip("\0").split("\0"):
        area = push_area(name)
        if area is None:
            return None
        areas.add(area)
    return areas


def outputs(areas: set[str] | None) -> dict[str, str]:
    roots = python_suites(areas or set())
    full = not roots
    if full:
        roots = FULL_ROOTS
    # A standalone plugin would otherwise leave the second shard empty.
    if len(roots) == 1 and roots[0].endswith(".py"):
        roots.append("tests/infra/test_xdist_groups.py")
    offline = OFFLINE_PLUGINS if full else OFFLINE_PLUGINS & (areas or set())
    ui, sources = ui_scope(areas) if areas is not None else ("all", [])
    tasks = (
        frontend_tasks(areas)
        if areas is not None
        else ["test-client-ts", "check-sdk-ts-package", "ci-pi-packages", "ci-agent-runtime"]
    )
    return {
        "full": json.dumps(full),
        "roots": " ".join(roots),
        "api_changes": " ".join(api_changes(areas or set())),
        "offline": json.dumps(sorted(offline)),
        "caddy": json.dumps("tests" in roots),
        "agent": json.dumps(bool(tasks)),
        "tasks": " ".join(tasks),
        "ui": ui,
        "sources": " ".join(sources),
    }


if __name__ == "__main__":
    areas = None
    if (
        os.getenv("GITHUB_EVENT_NAME") == "pull_request"
        and os.getenv("GITHUB_BASE_REF") == "develop"
    ):
        areas = changed_areas(os.getenv("BASE_SHA", ""), os.getenv("HEAD_SHA", ""), _git)
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as output:
        for key, value in outputs(areas).items():
            print(f"{key}={value}")
            output.write(f"{key}={value}\n")
