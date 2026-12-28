"""Process identity and termination for the local QDash supervisor.

A process is identified by its PID together with the start time ``ps`` reports, so a PID
that the system has since reused never matches a record. Every child runs in its own
session and process group; :func:`terminate` stops the whole group, SIGTERM first and
SIGKILL for what survives the grace period.
"""

from __future__ import annotations

import contextlib
import os
import signal
import socket
import subprocess
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

KILL_WAIT_SECONDS = 5.0
"""How long a process group may take to disappear after SIGKILL."""


@dataclass(frozen=True)
class ProcessRecord:
    """One process of ``server.json``: the PID with the start time that identifies it."""

    name: str
    pid: int
    started: str | None
    address: str = ""
    log: str = ""


def process_started(pid: int) -> str | None:
    """The start time ``ps`` reports for ``pid``, or None when it is not running.

    Together with the PID it identifies a process: a reused PID has a later start time.
    """
    if pid <= 0:
        return None
    try:
        result = subprocess.run(  # noqa: S603 - fixed ps arguments
            ["ps", "-o", "lstart=", "-p", str(pid)],  # noqa: S607 - ps from PATH
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
            env={**os.environ, "LC_ALL": "C"},
        )
    except (OSError, subprocess.SubprocessError):
        return None
    started = " ".join(result.stdout.split())
    return started if result.returncode == 0 and started else None


def pid_alive(pid: int) -> bool:
    """Whether a process with ``pid`` exists (it may belong to another user)."""
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def owns(record: ProcessRecord) -> bool:
    """Whether ``record``'s PID is still the process QDash started (same start time)."""
    if record.started is None or not pid_alive(record.pid):
        return False
    return process_started(record.pid) == record.started


def signal_group(pid: int, signum: int) -> None:
    """Send ``signum`` to the process group ``pid`` leads, or to ``pid`` alone."""
    with contextlib.suppress(ProcessLookupError, PermissionError):
        try:
            os.killpg(pid, signum)
        except (ProcessLookupError, PermissionError):
            os.kill(pid, signum)


def wait_for_exit(pid: int, timeout: float, *, popen: subprocess.Popen[bytes] | None) -> bool:
    """Wait up to ``timeout`` seconds for ``pid`` to exit; True when it has."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if popen is not None:
            if popen.poll() is not None:
                return True
        elif not pid_alive(pid):
            return True
        time.sleep(0.05)
    return popen.poll() is not None if popen is not None else not pid_alive(pid)


def group_alive(pgid: int) -> bool:
    """Whether any process is left in the process group ``pgid``."""
    if pgid <= 0:
        return False
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _group_gone(pid: int, popen: subprocess.Popen[bytes] | None) -> bool:
    # poll() first: it reaps the leader, which would otherwise stay in the group as a zombie.
    leader_gone = popen.poll() is not None if popen is not None else not pid_alive(pid)
    return leader_gone and not group_alive(pid)


def _wait_group_gone(pid: int, timeout: float, popen: subprocess.Popen[bytes] | None) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _group_gone(pid, popen):
            return True
        time.sleep(0.05)
    return _group_gone(pid, popen)


STOPPED = "stopped"
KILLED = "killed"
ABANDONED = "abandoned"
STILL_ALIVE = "still alive"
UNVERIFIABLE = "unverifiable"

GONE = "gone"
OURS = "ours"
OTHER = "other"
UNKNOWN = "unknown"


def identity(record: ProcessRecord) -> str:
    """Whose process ``record.pid`` is now.

    :data:`GONE` (no such process), :data:`OURS` (same start time), :data:`OTHER` (a reused
    PID), or :data:`UNKNOWN` (alive, but no start time was recorded or can be read).
    """
    if not pid_alive(record.pid):
        return GONE
    if record.started is None:
        return UNKNOWN
    current = process_started(record.pid)
    if current is None:
        return UNKNOWN
    return OURS if current == record.started else OTHER


def terminate(
    pid: int,
    timeout: float,
    *,
    popen: subprocess.Popen[bytes] | None = None,
    verify: Callable[[], str] | None = None,
) -> str:
    """SIGTERM the process group ``pid`` leads, then SIGKILL whatever is left of it.

    The group is stopped only when the leader and every descendant in it have exited, so a
    descendant that ignores SIGTERM is killed after ``timeout`` even if the leader is gone.
    ``verify`` returns the :func:`identity` of the leader right before SIGKILL. A confirmed
    replacement (:data:`OTHER`) is not ours and returns :data:`ABANDONED`; an identity that
    can no longer be read (:data:`UNKNOWN`) returns :data:`UNVERIFIABLE`, and in neither case
    is SIGKILL sent. Otherwise returns :data:`STOPPED`, :data:`KILLED`, or
    :data:`STILL_ALIVE` when part of the group outlived SIGKILL (for example, a process
    stuck in uninterruptible I/O).
    """
    signal_group(pid, signal.SIGTERM)
    if _wait_group_gone(pid, timeout, popen):
        return STOPPED
    who = verify() if verify is not None else OURS
    if who == OTHER:
        return ABANDONED
    if who == UNKNOWN:
        return UNVERIFIABLE
    signal_group(pid, signal.SIGKILL)
    if _wait_group_gone(pid, KILL_WAIT_SECONDS, popen):
        return KILLED
    return STILL_ALIVE


def port_in_use(port: int, host: str = "127.0.0.1") -> bool:
    """Whether something already listens on ``host:port``."""
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.5)
        return probe.connect_ex((host, port)) == 0


def free_port(host: str = "127.0.0.1") -> int:
    """A port the OS reports free on ``host`` right now."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind((host, 0))
        return int(probe.getsockname()[1])
