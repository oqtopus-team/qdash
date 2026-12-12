#!/usr/bin/env python3
"""Fail when a change edits, deletes, or retypes a frozen plugin compatibility fixture.

The packages under ``tests/compatibility/plugins/`` are plugins as released against an SDK
contract version. Editing one would let a compatibility regression pass, so a change may
only add files there, for example a new ``sdk_v1_1/`` fixture:

    uv run python scripts/check_frozen_plugin_fixtures.py --base-ref origin/develop

The script compares the working tree with the base commit, exits 1 and lists every
modified (``M``), deleted (``D``), or type-changed (``T``) path, and needs only git and the
standard library.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_FIXTURES_DIR = "tests/compatibility/plugins"
GUIDE = "docs/src/content/docs/developer-guide/workflow/plugins/compatibility.mdx"
# Statuses of ``git diff --name-status`` that keep every existing fixture byte-for-byte.
ALLOWED_STATUSES = frozenset({"A"})


class FixtureCheckError(Exception):
    """The comparison could not run, for example because the base ref is unknown."""


def run_git(repo_root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    git = shutil.which("git")
    if git is None:
        msg = "git is not on PATH"
        raise FixtureCheckError(msg)
    return subprocess.run(
        [git, "-C", str(repo_root), *args], capture_output=True, text=True, check=False
    )


def resolve_commit(repo_root: Path, ref: str) -> str:
    resolved = run_git(repo_root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
    if resolved.returncode != 0 or not resolved.stdout.strip():
        msg = f"base ref {ref!r} is not a commit in {repo_root}; fetch it first"
        raise FixtureCheckError(msg)
    return resolved.stdout.strip()


def changed_fixtures(repo_root: Path, commit: str, fixtures_dir: str) -> list[tuple[str, str]]:
    """``(status, path)`` for every fixture path that differs from ``commit``."""
    diff = run_git(repo_root, "diff", "--name-status", "--no-renames", commit, "--", fixtures_dir)
    if diff.returncode != 0:
        msg = f"git diff against {commit} failed: {diff.stderr.strip()}"
        raise FixtureCheckError(msg)
    changes = []
    for line in diff.stdout.splitlines():
        status, _, path = line.partition("\t")
        if path:
            changes.append((status, path))
    return changes


def check(repo_root: Path, base_ref: str, fixtures_dir: str) -> int:
    try:
        commit = resolve_commit(repo_root, base_ref)
        changes = changed_fixtures(repo_root, commit, fixtures_dir)
    except FixtureCheckError as err:
        sys.stderr.write(f"check_frozen_plugin_fixtures: {err}\n")
        return 1
    rewritten = sorted((status, path) for status, path in changes if status not in ALLOWED_STATUSES)
    if rewritten:
        lines = [
            f"check_frozen_plugin_fixtures: {len(rewritten)} frozen fixture path(s) under "
            f"{fixtures_dir} changed since {base_ref}:",
            *(f"  {status}\t{path}" for status, path in rewritten),
            "Frozen fixtures may only be added to. Restore these files and add a new "
            f"versioned fixture instead; see {GUIDE}.",
        ]
        sys.stderr.write("\n".join(lines) + "\n")
        return 1
    added = len(changes)
    sys.stdout.write(
        f"check_frozen_plugin_fixtures: no frozen fixture under {fixtures_dir} was modified "
        f"since {base_ref} ({added} added path(s))\n"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base-ref", required=True, help="git ref to compare against")
    parser.add_argument(
        "--fixtures-dir",
        default=DEFAULT_FIXTURES_DIR,
        help=f"fixture directory relative to the repository root (default: {DEFAULT_FIXTURES_DIR})",
    )
    parser.add_argument("--repo-root", type=Path, default=REPO_ROOT, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    return check(args.repo_root, args.base_ref, args.fixtures_dir)


if __name__ == "__main__":
    sys.exit(main())
