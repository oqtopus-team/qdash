"""Best-effort memory usage logging for workflow workers.

Reads only the standard library and kernel files, so it works inside slim
worker containers: ``/proc/self/status`` for the process RSS and peak, cgroup v2
``memory.current`` / ``memory.max`` for the container, ``/proc/meminfo`` for the
host, and ``resource.getrusage`` where ``/proc``
does not exist (macOS), which gives only the peak, so the current RSS is then
reported as unavailable. Logging never raises: an unreadable source yields
``None`` fields and a failing logger is ignored.
"""

from __future__ import annotations

import logging
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from collections.abc import Mapping

_MIB = 1024 * 1024
_PROC_ROOT = Path("/proc")
_CGROUP_ROOT = Path("/sys/fs/cgroup")

_fallback_logger = logging.getLogger(__name__)


class InfoLogger(Protocol):
    """Anything with ``logging.Logger.info``: a logger, an adapter, a Prefect run logger."""

    def info(self, msg: object, *args: object) -> None:
        """Log ``msg % args`` at INFO."""
        ...


@dataclass(frozen=True)
class MemorySnapshot:
    """Memory usage of this process, its cgroup v2 container, and the host.

    Every size is in MiB. ``None`` means the source was unavailable, and a
    ``cgroup_limit_mib`` of ``None`` with a ``cgroup_used_mib`` means the
    container has no limit. ``utilization_pct`` is the container's use of its
    limit, or the host's use of its memory when the container has no limit (or
    no cgroup); the two are never mixed.
    """

    pid: int
    rss_mib: float | None
    peak_rss_mib: float | None
    cgroup_used_mib: float | None
    cgroup_limit_mib: float | None
    host_used_mib: float | None
    host_total_mib: float | None
    utilization_pct: float | None


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _parse_kib_fields(text: str) -> dict[str, int]:
    """``Key: <n> kB`` lines of ``/proc/self/status`` or ``/proc/meminfo`` as bytes."""
    fields: dict[str, int] = {}
    for line in text.splitlines():
        key, sep, rest = line.partition(":")
        if not sep:
            continue
        parts = rest.split()
        if not parts:
            continue
        try:
            value = int(parts[0])
        except ValueError:
            continue
        unit = parts[1].lower() if len(parts) > 1 else ""
        fields[key.strip()] = value * 1024 if unit == "kb" else value
    return fields


def _process_memory_bytes(proc_root: Path) -> tuple[int | None, int | None]:
    """``(rss, peak_rss)`` from ``/proc/self/status``."""
    text = _read_text(proc_root / "self" / "status")
    if text is None:
        return None, None
    fields = _parse_kib_fields(text)
    return fields.get("VmRSS"), fields.get("VmHWM")


def _rusage_peak_bytes(platform: str) -> int | None:
    """Peak RSS from ``getrusage``: bytes on Darwin, KiB on Linux."""
    try:
        import resource
    except ImportError:
        return None
    try:
        peak = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    except (OSError, ValueError):
        return None
    if peak <= 0:
        return None
    return peak if platform == "darwin" else peak * 1024


def _cgroup_memory_bytes(cgroup_root: Path) -> tuple[int, int | None] | None:
    """``(used, limit)`` of a cgroup v2 container; ``limit`` is ``None`` when unlimited."""
    current = _read_text(cgroup_root / "memory.current")
    if current is None:
        return None
    try:
        used = int(current.strip())
    except ValueError:
        return None
    limit_text = _read_text(cgroup_root / "memory.max")
    limit: int | None = None
    if limit_text is not None and limit_text.strip() != "max":
        try:
            limit = int(limit_text.strip())
        except ValueError:
            limit = None
    return used, limit


def _host_memory_bytes(proc_root: Path) -> tuple[int, int] | None:
    """``(used, total)`` of the host from ``/proc/meminfo``."""
    text = _read_text(proc_root / "meminfo")
    if text is None:
        return None
    fields = _parse_kib_fields(text)
    total = fields.get("MemTotal")
    available = fields.get("MemAvailable")
    if total is None or available is None:
        return None
    return total - available, total


def _mib(value: int | None) -> float | None:
    return None if value is None else value / _MIB


def _percent(used: int, total: int) -> float | None:
    return used / total * 100.0 if total > 0 else None


def take_memory_snapshot(
    *,
    proc_root: Path = _PROC_ROOT,
    cgroup_root: Path = _CGROUP_ROOT,
    platform: str = sys.platform,
) -> MemorySnapshot:
    """Snapshot this process's and its container's memory usage; never raises."""
    rss, peak = _process_memory_bytes(proc_root)
    if peak is None:
        peak = _rusage_peak_bytes(platform)
    cgroup = _cgroup_memory_bytes(cgroup_root)
    host = _host_memory_bytes(proc_root)
    cgroup_used, cgroup_limit = cgroup if cgroup is not None else (None, None)
    host_used, host_total = host if host is not None else (None, None)
    if cgroup_used is not None and cgroup_limit is not None:
        utilization = _percent(cgroup_used, cgroup_limit)
    elif host_used is not None and host_total is not None:
        utilization = _percent(host_used, host_total)
    else:
        utilization = None
    return MemorySnapshot(
        pid=os.getpid(),
        rss_mib=_mib(rss),
        peak_rss_mib=_mib(peak),
        cgroup_used_mib=_mib(cgroup_used),
        cgroup_limit_mib=_mib(cgroup_limit),
        host_used_mib=_mib(host_used),
        host_total_mib=_mib(host_total),
        utilization_pct=utilization,
    )


def _fmt(value: float | None, suffix: str) -> str:
    return "n/a" if value is None else f"{value:.1f}{suffix}"


def _cgroup_text(snapshot: MemorySnapshot) -> str:
    if snapshot.cgroup_used_mib is None:
        return "n/a"
    limit = (
        "unlimited" if snapshot.cgroup_limit_mib is None else f"{snapshot.cgroup_limit_mib:.1f}MiB"
    )
    return f"{snapshot.cgroup_used_mib:.1f}MiB/{limit}"


def format_memory_snapshot(snapshot: MemorySnapshot, context: Mapping[str, object]) -> str:
    """One log line for ``snapshot`` with ``context`` as ``key=value`` pairs."""
    parts = [
        f"pid={snapshot.pid}",
        f"rss={_fmt(snapshot.rss_mib, 'MiB')}",
        f"peak_rss={_fmt(snapshot.peak_rss_mib, 'MiB')}",
        f"cgroup={_cgroup_text(snapshot)}",
        f"host={_fmt(snapshot.host_used_mib, '')}/{_fmt(snapshot.host_total_mib, 'MiB')}",
        f"utilization={_fmt(snapshot.utilization_pct, '%')}",
    ]
    parts.extend(f"{key}={value}" for key, value in context.items())
    return " ".join(parts)


def optional_run_logger() -> InfoLogger | None:
    """The Prefect run logger, or ``None`` outside a flow or task run.

    Prefect is imported lazily so this module stays importable without it.
    """
    try:
        from prefect import get_run_logger
        from prefect.exceptions import MissingContextError
    except ImportError:
        return None
    try:
        return get_run_logger()
    except MissingContextError:
        return None


def log_memory_usage(
    logger: InfoLogger | None,
    phase: str,
    **context: object,
) -> MemorySnapshot | None:
    """Log memory usage at ``phase``; best effort, never raises.

    Returns the snapshot, or ``None`` when it could not be taken.
    """
    try:
        snapshot = take_memory_snapshot()
        (logger or _fallback_logger).info(
            "memory[%s] %s", phase, format_memory_snapshot(snapshot, context)
        )
    except Exception:  # diagnostics must never fail the calibration
        return None
    return snapshot
