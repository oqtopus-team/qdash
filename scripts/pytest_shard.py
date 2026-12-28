#!/usr/bin/env python3
"""Print the pytest test files of one CI shard, one POSIX path per line.

Usage: ``pytest_shard.py --shard K --total N ROOT...``. Every ``test_*.py`` file under the
roots, the pattern of ``python_files`` in pyproject.toml, goes to exactly one of the N
shards. The Caddy proxy tests always go to shard 1, so only that shard needs Caddy. The other files are spread so the shards take about
the same time: each file is weighted by an estimate of its run time and handed, longest
first, to the shard with the least estimated time. Stdlib only.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

PINNED_TO_FIRST = "tests/infra/test_caddy_proxy.py"
SKIPPED_DIRS = {"__pycache__", ".venv", "node_modules", ".git", ".pytest_cache", ".mypy_cache"}
# Measured seconds of the files whose run time their size does not show: subprocesses,
# builds, real workers, and servers.
MEASURED_SECONDS = {
    "tests/infra/test_caddy_proxy.py": 13.0,
    "sdks/python/tests/test_sdk_distributions.py": 15.0,
    "tests/qdash/api/routers/test_metric_script.py": 15.0,
    "tests/qdash/api/metric_runtime/test_worker.py": 10.0,
    "tests/scripts/test_scan_local_leaks.py": 9.0,
    "tests/qdash/workflow/test_calibration_run_grouping_emulator_e2e.py": 7.0,
    "tests/qdash/api/metric_runtime/test_series.py": 7.0,
    "tests/qdash/workflow/test_task_call_flow_parameters.py": 5.5,
    "tests/scripts/test_generate_python_client_models.py": 4.0,
    "tests/qdash/api/test_app_factory.py": 4.0,
}
# Other files run at roughly this many bytes of test source per second.
BYTES_PER_SECOND = 30_000


class ShardError(ValueError):
    """The arguments do not describe a shard of a non-empty test suite."""


def discover(roots: list[Path], base: Path) -> list[str]:
    """Test files under ``roots`` as sorted POSIX paths relative to ``base``."""
    found = set()
    for root in roots:
        if not root.resolve().is_relative_to(base.resolve()):
            raise ShardError(f"not inside {base}: {root}")
        if root.is_file() and root.match("test_*.py"):
            found.add(root.resolve().relative_to(base.resolve()).as_posix())
            continue
        if not root.is_dir():
            raise ShardError(f"not a directory: {root}")
        for path in root.rglob("*.py"):
            if SKIPPED_DIRS.intersection(path.relative_to(root).parts[:-1]):
                continue
            if path.name.startswith("test_"):
                found.add(path.resolve().relative_to(base.resolve()).as_posix())
    return sorted(found)


def estimate(path: str, base: Path) -> float:
    if path in MEASURED_SECONDS:
        return MEASURED_SECONDS[path]
    return (base / path).stat().st_size / BYTES_PER_SECOND


def shards(files: list[str], total: int, base: Path) -> list[list[str]]:
    """Split ``files`` into ``total`` shards of about equal estimated time."""
    if total < 1:
        raise ShardError(f"--total must be at least 1, got {total}")
    if not files:
        raise ShardError("no test files found")
    split: list[list[str]] = [[] for _ in range(total)]
    load = [0.0] * total
    rest = list(files)
    if PINNED_TO_FIRST in rest:
        rest.remove(PINNED_TO_FIRST)
        split[0].append(PINNED_TO_FIRST)
        load[0] += estimate(PINNED_TO_FIRST, base)
    for path in sorted(rest, key=lambda p: (-estimate(p, base), p)):
        lightest = min(range(total), key=lambda index: (load[index], index))
        split[lightest].append(path)
        load[lightest] += estimate(path, base)
    return [sorted(paths) for paths in split]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-changes", default="", help="space-separated API changes for Tach")
    parser.add_argument("--shard", type=int, required=True, help="1-based shard to print")
    parser.add_argument("--total", type=int, required=True, help="number of shards")
    parser.add_argument(
        "roots", nargs="+", type=Path, help="test directories or explicit test modules"
    )
    args = parser.parse_args(argv)

    base = Path.cwd()
    try:
        if not 1 <= args.shard <= args.total:
            raise ShardError(
                f"--shard must be between 1 and --total ({args.total}), got {args.shard}"
            )
        selected = shards(discover(args.roots, base), args.total, base)[args.shard - 1]
        if not selected:
            # pytest given no paths would run its default testpaths, every test.
            raise ShardError(f"shard {args.shard} of {args.total} has no test files")
    except ShardError as exc:
        print(f"pytest_shard: {exc}", file=sys.stderr)
        return 2
    if args.api_changes:
        from check_fast import API_TESTS, related_api_tests

        # Filter after assignment. If Tach fails on one runner, that shard only expands
        # its own scope and never moves tests to the other shard.
        related = related_api_tests(args.api_changes.split())
        if related is not None:
            selected = [
                path for path in selected if not path.startswith(API_TESTS + "/") or path in related
            ] or selected
    print("\n".join(selected))
    return 0


if __name__ == "__main__":
    sys.exit(main())
