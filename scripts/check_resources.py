#!/usr/bin/env python3
"""Pick a CPU and memory budget for `task check` from the host and its container limits.

Stdlib only, so scripts/ci.sh and the Taskfile can call it with any `python3` before `uv` syncs
anything.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

GIB = 1024**3
PROFILES = ("low", "standard", "high")
FIELDS = (
    "profile",
    "cpus",
    "memory_gib",
    "lane_concurrency",
    "pytest_workers",
    "vitest_workers",
    "agent_runtime_workers",
)
# cgroup v1 reports "no memory limit" as a page-aligned number near 2**63.
_V1_UNLIMITED = 2**60


class ResourceError(ValueError):
    """An override environment variable holds a value the budget cannot use."""


@dataclass(frozen=True)
class Budget:
    profile: str
    cpus: int
    memory_gib: float
    # 0 means no limit on concurrently running Task tasks.
    lane_concurrency: int
    pytest_workers: int
    vitest_workers: int
    # Concurrent `bun test` processes for agent-runtime's suites, which mostly wait on I/O.
    agent_runtime_workers: int


@dataclass(frozen=True)
class _CgroupMount:
    point: Path
    # The cgroup path that the mount point shows; not "/" when the host mounts a subtree.
    root: str
    version: int
    controllers: frozenset[str]


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return None


def _to_int(text: str | None) -> int | None:
    try:
        return int(text) if text is not None else None
    except ValueError:
        return None


def _unescape(field: str) -> str:
    # mountinfo escapes space, tab, newline, and backslash as octal, such as \040.
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), field)


def _parse_mounts(mountinfo: str) -> list[_CgroupMount]:
    mounts = []
    for line in mountinfo.splitlines():
        before, sep, after = line.partition(" - ")
        fields, tail = before.split(), after.split()
        if not sep or len(fields) < 5 or len(tail) < 3:
            continue
        if tail[0] == "cgroup2":
            version, controllers = 2, frozenset[str]()
        elif tail[0] == "cgroup":
            version, controllers = 1, frozenset(tail[2].split(","))
        else:
            continue
        mounts.append(
            _CgroupMount(Path(_unescape(fields[4])), _unescape(fields[3]), version, controllers)
        )
    return mounts


def _default_mounts(sys_cgroup: Path) -> list[_CgroupMount]:
    """Guess the usual mount layout when /proc/self/mountinfo is unreadable."""
    mounts = [_CgroupMount(sys_cgroup, "/", 2, frozenset())]
    for name in ("cpu", "cpu,cpuacct", "cpuacct,cpu", "memory"):
        if (sys_cgroup / name).is_dir():
            mounts.append(_CgroupMount(sys_cgroup / name, "/", 1, frozenset(name.split(","))))
    return mounts


def _parse_memberships(proc_cgroup: str) -> dict[str, str]:
    """Map each v1 controller, and "" for the v2 hierarchy, to this process's cgroup path."""
    paths = {}
    for line in proc_cgroup.splitlines():
        parts = line.split(":", 2)
        if len(parts) != 3:
            continue
        _, controllers, path = parts
        if not controllers:
            paths[""] = path
        for controller in controllers.split(","):
            if controller:
                paths[controller] = path
    return paths


def _cgroup_dirs(controller: str, proc_self: Path, sys_cgroup: Path) -> Iterator[tuple[int, Path]]:
    """Yield (version, directory) for the process's cgroup and every ancestor up to the mount.

    A parent cgroup's limit also constrains its children, so callers take the minimum.
    """
    mountinfo = _read(proc_self / "mountinfo")
    mounts = _parse_mounts(mountinfo) if mountinfo else _default_mounts(sys_cgroup)
    memberships = _parse_memberships(_read(proc_self / "cgroup") or "")
    for mount in mounts:
        if mount.version == 1 and controller not in mount.controllers:
            continue
        path = memberships.get("" if mount.version == 2 else controller, "/")
        root = mount.root.rstrip("/")
        if root and (path == root or path.startswith(root + "/")):
            path = path[len(root) :]
        elif root:
            # Outside the mounted subtree (another cgroup namespace): only the mount is visible.
            path = "/"
        leaf = mount.point.joinpath(*[part for part in path.split("/") if part])
        for directory in (leaf, *leaf.parents):
            yield mount.version, directory
            if directory == mount.point:
                break


def _cpu_limit(version: int, directory: Path) -> float | None:
    if version == 2:
        quota, _, period = (_read(directory / "cpu.max") or "max").partition(" ")
        quota_us, period_us = _to_int(quota), _to_int(period)
    else:
        quota_us = _to_int(_read(directory / "cpu.cfs_quota_us"))
        period_us = _to_int(_read(directory / "cpu.cfs_period_us"))
    if quota_us and period_us and quota_us > 0 and period_us > 0:
        return quota_us / period_us
    return None


def _memory_limit(version: int, directory: Path) -> int | None:
    name = "memory.max" if version == 2 else "memory.limit_in_bytes"
    limit = _to_int(_read(directory / name))
    return limit if limit is not None and 0 < limit < _V1_UNLIMITED else None


def _min_limit(values: Iterator[float | None]) -> float | None:
    finite = [value for value in values if value is not None]
    return min(finite) if finite else None


def _host_memory_bytes(meminfo: Path) -> int | None:
    if sys.platform == "darwin":
        sysctl = shutil.which("sysctl") or "/usr/sbin/sysctl"
        try:
            out = subprocess.run(  # noqa: S603 - fixed arguments, resolved executable
                [sysctl, "-n", "hw.memsize"], capture_output=True, text=True, check=True
            )
        except (OSError, subprocess.CalledProcessError):
            return None
        return _to_int(out.stdout.strip())
    for line in (_read(meminfo) or "").splitlines():
        if line.startswith("MemTotal:"):
            return int(line.split()[1]) * 1024
    return None


def detect(
    sys_cgroup: Path = Path("/sys/fs/cgroup"),
    meminfo: Path = Path("/proc/meminfo"),
    cpu_count: int | None = None,
    proc_self: Path = Path("/proc/self"),
) -> tuple[int, float]:
    """Return the effective (cpus, memory_gib), capped by the process's cgroup limits."""
    cpus = cpu_count if cpu_count is not None else (os.cpu_count() or 1)
    cpu_limit = _min_limit(_cpu_limit(v, d) for v, d in _cgroup_dirs("cpu", proc_self, sys_cgroup))
    if cpu_limit is not None:
        cpus = min(cpus, max(1, int(cpu_limit)))

    memory = _host_memory_bytes(meminfo)
    memory_limit = _min_limit(
        _memory_limit(v, d) for v, d in _cgroup_dirs("memory", proc_self, sys_cgroup)
    )
    if memory_limit is not None:
        memory = int(memory_limit if memory is None else min(memory, memory_limit))
    # Unknown memory falls back to the cautious profile rather than the fast one.
    return cpus, (memory / GIB if memory is not None else 8.0)


def classify(cpus: int, memory_gib: float) -> str:
    if memory_gib <= 16 or cpus <= 4:
        return "low"
    if memory_gib > 40 and cpus > 12:
        return "high"
    return "standard"


def _profile_budget(
    profile: str, cpus: int, memory_gib: float, *, lanes: bool
) -> tuple[int, int, int, int]:
    """Return (lane_concurrency, pytest_workers, vitest_workers, agent_runtime_workers).

    ``lanes`` sizes the workers for task check's lanes, which run side by side.
    """
    if profile == "low":
        # Each xdist worker imports the full app, roughly 1-2 GiB at peak; keep 4 GiB for the OS.
        ram_cap = max(1, int((memory_gib - 4) // 2))
        return 1, max(1, min(cpus, 4, ram_cap)), max(1, min(cpus // 2 or 1, 2)), 1
    if profile == "standard":
        return 2, max(2, min(cpus // 2, 6)), max(2, min(cpus // 2, 4)), 2
    # In task check's lanes, pytest and Vitest together get about three quarters of the CPUs:
    # on a 32-core host 14 and 10 workers finished the check in 38 s, against 42-43 s for 12
    # and 16, which left pytest waiting on CPU. Alone, Vitest scales to about 16 workers.
    # agent-runtime's slowest suite takes about 6 s alone, so more than 6 workers gains nothing.
    pytest_workers = max(2, min(cpus * 7 // 16, 14))
    vitest_workers = max(2, min(cpus * 5 // 16, 10)) if lanes else max(2, min(cpus // 2, 16))
    return 0, pytest_workers, vitest_workers, max(1, min(cpus // 4, 6))


def _int_override(env: Mapping[str, str], name: str, minimum: int) -> int | None:
    raw = env.get(name, "").strip()
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError:
        value = minimum - 1
    if value < minimum:
        raise ResourceError(f"{name} must be an integer >= {minimum}, got {raw!r}")
    return value


def compute(cpus: int, memory_gib: float, env: Mapping[str, str], *, lanes: bool = False) -> Budget:
    requested = env.get("QDASH_CHECK_PROFILE", "").strip().lower() or "auto"
    if requested != "auto" and requested not in PROFILES:
        raise ResourceError(
            f"QDASH_CHECK_PROFILE must be one of auto, {', '.join(PROFILES)}; got {requested!r}"
        )
    profile = classify(cpus, memory_gib) if requested == "auto" else requested
    concurrency_default, pytest_workers, vitest_workers, runtime_workers = _profile_budget(
        profile, cpus, memory_gib, lanes=lanes
    )

    concurrency = _int_override(env, "QDASH_CHECK_CONCURRENCY", 0)
    pytest_override = _int_override(env, "QDASH_PYTEST_WORKERS", 1)
    vitest_override = _int_override(env, "QDASH_VITEST_WORKERS", 1)
    runtime_override = _int_override(env, "QDASH_AGENT_RUNTIME_WORKERS", 1)
    return Budget(
        profile=profile,
        cpus=cpus,
        memory_gib=round(memory_gib, 1),
        lane_concurrency=concurrency_default if concurrency is None else concurrency,
        pytest_workers=pytest_workers if pytest_override is None else pytest_override,
        vitest_workers=vitest_workers if vitest_override is None else vitest_override,
        agent_runtime_workers=runtime_workers if runtime_override is None else runtime_override,
    )


def pytest_xdist_args(budget: Budget) -> str:
    # One worker runs in-process: spawning a single xdist worker only adds startup cost.
    if budget.pytest_workers == 1:
        return "-p no:xdist"
    return f"-n {budget.pytest_workers} --dist loadgroup"


def summary(budget: Budget) -> str:
    lanes = "unlimited" if budget.lane_concurrency == 0 else str(budget.lane_concurrency)
    return (
        f"task check budget: profile={budget.profile} "
        f"(cpus={budget.cpus}, memory={budget.memory_gib:g} GiB) "
        f"concurrency={lanes} pytest_workers={budget.pytest_workers} "
        f"vitest_workers={budget.vitest_workers} "
        f"agent_runtime_workers={budget.agent_runtime_workers}"
    )


def shell_exports(budget: Budget) -> str:
    values = {
        "QDASH_CHECK_PROFILE": budget.profile,
        "QDASH_CHECK_CONCURRENCY": budget.lane_concurrency,
        "QDASH_PYTEST_WORKERS": budget.pytest_workers,
        "QDASH_VITEST_WORKERS": budget.vitest_workers,
        "QDASH_AGENT_RUNTIME_WORKERS": budget.agent_runtime_workers,
    }
    return "\n".join(f"export {name}={value}" for name, value in values.items())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--shell", action="store_true", help="print export lines for eval")
    mode.add_argument("--field", choices=FIELDS, help="print one budget field")
    mode.add_argument("--pytest-xdist-args", action="store_true", help="print pytest flags")
    mode.add_argument("--summary", action="store_true", help="print a one-line summary")
    args = parser.parse_args(argv)

    try:
        cpus, memory_gib = detect()
        # The exports are for task check's lanes; the other modes size a task run on its own.
        budget = compute(cpus, memory_gib, os.environ, lanes=args.shell)
    except ResourceError as exc:
        print(f"check_resources: {exc}", file=sys.stderr)
        return 2

    if args.shell:
        print(shell_exports(budget))
    elif args.field:
        print(asdict(budget)[args.field])
    elif args.pytest_xdist_args:
        print(pytest_xdist_args(budget))
    else:
        print(summary(budget))
    return 0


if __name__ == "__main__":
    sys.exit(main())
