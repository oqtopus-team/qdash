"""Shared-cluster coordination: the cluster lease and the session lifecycle.

A Quantum Machines cluster is usually shared by several people and programs. QDash must not
close another user's quantum machine, must not grab controller ports someone else holds, and
must give up cleanly instead of waiting forever. Two pieces cover that:

- :class:`ClusterLease` is one exclusive claim on a cluster. It always takes an in-process
  lock for the cluster, so backends in one worker never overlap, and with a ``lock_dir`` on a
  filesystem every cluster user shares, it also takes an exclusive ``flock`` on a lock file
  there, so processes on other hosts wait too. A claim that is not granted within the
  timeout raises :class:`ClusterBusyError`, naming the current holder when the lock file
  records one. The operating system drops a ``flock`` when its process dies, so a crashed
  worker never leaves the cluster locked.
- :class:`ClusterSession` owns the runner that talks to the cluster: ``open()`` builds it,
  ``close()`` releases it, and it is a context manager. With the ``execution`` lock scope each
  :meth:`ClusterSession.run` claims the cluster only for that program; with ``session`` the
  claim lasts from ``open()`` to ``close()``.

Nothing here imports ``qm``; the runner is any :class:`ExperimentRunner`.
"""

from __future__ import annotations

import json
import os
import re
import socket
import threading
import time
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, Protocol, Self

if TYPE_CHECKING:
    from collections.abc import Callable
    from types import TracebackType

    from qdash_qm.config import LockScope
    from qdash_qm.experiments import Experiment, ExperimentResult

_UNSAFE_FILE_CHARS: Final = re.compile(r"[^A-Za-z0-9._-]+")

_REGISTRY_LOCK: Final = threading.Lock()
_PROCESS_LOCKS: dict[str, threading.Lock] = {}


class ClusterBusyError(TimeoutError):
    """The cluster stayed claimed by someone else for longer than the configured timeout."""

    def __init__(self, cluster_key: str, waited_s: float, *, holder: str | None, what: str) -> None:
        """Describe who held ``cluster_key`` and how long QDash waited for ``what``."""
        held_by = "" if holder is None else f"; held by {holder}"
        super().__init__(
            f"Cluster {cluster_key} stayed busy for {waited_s:.1f} s while waiting for "
            f"{what}{held_by}"
        )
        self.cluster_key = cluster_key
        self.waited_s = waited_s
        self.holder = holder


class ClusterSessionClosedError(RuntimeError):
    """A program was submitted to a session that is not open."""


class ExperimentRunner(Protocol):
    """Runs experiments on one cluster connection; the real one lives in ``runtime.py``."""

    def run(self, experiment: Experiment) -> ExperimentResult:
        """Run ``experiment`` and return its averaged data."""
        ...

    def version(self) -> str:
        """Describe the software stack behind the runner."""
        ...

    def close(self) -> None:
        """Release the cluster connection and any quantum machine the runner opened."""
        ...


def _process_lock(cluster_key: str) -> threading.Lock:
    with _REGISTRY_LOCK:
        return _PROCESS_LOCKS.setdefault(cluster_key, threading.Lock())


def lock_file_path(lock_dir: str | Path, cluster_key: str) -> Path:
    """Return the lock file of ``cluster_key`` under ``lock_dir``."""
    return Path(lock_dir) / f"qdash-qm-{_UNSAFE_FILE_CHARS.sub('_', cluster_key)}.lock"


class ClusterLease:
    """One exclusive claim on a cluster, released by :meth:`release` or the context exit.

    A lease is not reentrant: acquire it once, release it once. Any thread may release it,
    so a session-scoped lease can open on one worker thread and close on another.
    """

    def __init__(
        self,
        cluster_key: str,
        *,
        timeout_s: float,
        poll_interval_s: float,
        lock_dir: str | Path | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """Prepare a claim on ``cluster_key``; nothing is locked until :meth:`acquire`."""
        self.cluster_key = cluster_key
        self.timeout_s = timeout_s
        self.poll_interval_s = poll_interval_s
        self.lock_path = None if lock_dir is None else lock_file_path(lock_dir, cluster_key)
        self._clock = clock
        self._sleep = sleep
        self._thread_lock = _process_lock(cluster_key)
        self._state = threading.Lock()
        self._fd: int | None = None
        self._held = False

    @property
    def held(self) -> bool:
        """Whether this lease currently holds the cluster."""
        return self._held

    def acquire(self) -> None:
        """Claim the cluster, waiting at most ``timeout_s``.

        Raises:
            ClusterBusyError: If the cluster stays claimed for the whole timeout.
            RuntimeError: If this lease already holds the cluster.
            OSError: If the lock file cannot be created or locked for another reason.

        """
        with self._state:
            if self._held:
                raise RuntimeError(f"The lease on {self.cluster_key} is already held")
            start = self._clock()
            if not self._thread_lock.acquire(timeout=self.timeout_s):
                raise ClusterBusyError(
                    self.cluster_key,
                    self._clock() - start,
                    holder="another QDash task in this process",
                    what="the cluster lock",
                )
            try:
                if self.lock_path is not None:
                    self._fd = self._lock_file(self.lock_path, start)
            except BaseException:
                self._thread_lock.release()
                raise
            self._held = True

    def _lock_file(self, path: Path, start: float) -> int:
        try:
            import fcntl
        except ImportError as e:
            raise OSError(
                "backend_options.lock_dir needs POSIX file locks (fcntl), which this platform "
                "does not provide"
            ) from e
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o666)
        try:
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    waited = self._clock() - start
                    if waited >= self.timeout_s:
                        raise ClusterBusyError(
                            self.cluster_key,
                            waited,
                            holder=_read_holder(path),
                            what=f"the lock file {path}",
                        ) from None
                    self._sleep(min(self.poll_interval_s, self.timeout_s - waited))
            _write_holder(fd, self.cluster_key)
        except BaseException:
            os.close(fd)
            raise
        return fd

    def release(self) -> None:
        """Release the cluster; releasing a lease that is not held does nothing."""
        with self._state:
            if not self._held:
                return
            fd, self._fd = self._fd, None
            self._held = False
            try:
                if fd is not None:
                    # Closing the descriptor drops the flock; clear the holder first so a
                    # waiting user does not report a stale one.
                    with suppress(OSError):
                        os.ftruncate(fd, 0)
                    os.close(fd)
            finally:
                self._thread_lock.release()

    def __enter__(self) -> Self:
        """Acquire the lease."""
        self.acquire()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        """Release the lease."""
        self.release()


def _write_holder(fd: int, cluster_key: str) -> None:
    holder: dict[str, Any] = {
        "cluster": cluster_key,
        "host": socket.gethostname(),
        "pid": os.getpid(),
        "thread": threading.current_thread().name,
        "since": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    os.ftruncate(fd, 0)
    os.lseek(fd, 0, os.SEEK_SET)
    os.write(fd, json.dumps(holder).encode())


def _read_holder(path: Path) -> str | None:
    try:
        holder = json.loads(path.read_text(encoding="utf-8") or "null")
    except (OSError, ValueError):
        return None
    if not isinstance(holder, dict):
        return None
    return f"pid {holder.get('pid')} on {holder.get('host')} since {holder.get('since')}"


class ClusterSession:
    """The lifecycle of one QDash connection to a shared cluster.

    ``open()`` builds the runner (and, with the ``session`` scope, claims the cluster);
    ``close()`` releases both; :meth:`run` submits one experiment. Programs from different
    threads on one session run one at a time, and ``close()`` waits for a running program to
    finish instead of tearing the connection down under it.
    """

    def __init__(
        self,
        *,
        cluster_key: str,
        runner_factory: Callable[[], ExperimentRunner],
        lease_factory: Callable[[], ClusterLease],
        lock_scope: LockScope,
    ) -> None:
        """Prepare a closed session; nothing connects until :meth:`open`."""
        self.cluster_key = cluster_key
        self.lock_scope: LockScope = lock_scope
        self._runner_factory = runner_factory
        self._lease_factory = lease_factory
        # _run_lock is always taken before _state_lock.
        self._run_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._runner: ExperimentRunner | None = None
        self._session_lease: ClusterLease | None = None

    @property
    def is_open(self) -> bool:
        """Whether the session holds a live runner."""
        return self._runner is not None

    def open(self) -> None:
        """Connect, claiming the cluster first with the ``session`` scope; idempotent.

        Raises:
            ClusterBusyError: If the ``session`` scope cannot claim the cluster in time.

        """
        with self._state_lock:
            if self._runner is not None:
                return
            lease = None
            if self.lock_scope == "session":
                lease = self._lease_factory()
                lease.acquire()
            try:
                runner = self._runner_factory()
            except BaseException:
                if lease is not None:
                    lease.release()
                raise
            self._runner, self._session_lease = runner, lease

    def close(self) -> None:
        """Release the runner and any session claim; closing a closed session does nothing."""
        with self._run_lock, self._state_lock:
            runner, self._runner = self._runner, None
            lease, self._session_lease = self._session_lease, None
            try:
                if runner is not None:
                    runner.close()
            finally:
                if lease is not None:
                    lease.release()

    def version(self) -> str:
        """Describe the runner's software stack.

        Raises:
            ClusterSessionClosedError: If the session is not open.

        """
        return self._require_runner().version()

    def _require_runner(self) -> ExperimentRunner:
        with self._state_lock:
            runner = self._runner
        if runner is None:
            raise ClusterSessionClosedError(f"The session on {self.cluster_key} is not open")
        return runner

    def run(self, experiment: Experiment) -> ExperimentResult:
        """Run ``experiment``, claiming the cluster for it with the ``execution`` scope.

        Raises:
            ClusterSessionClosedError: If the session is not open.
            ClusterBusyError: If the cluster stays claimed longer than the lock timeout.

        """
        with self._run_lock:
            runner = self._require_runner()
            if self.lock_scope == "session":
                return runner.run(experiment)
            with self._lease_factory():
                return runner.run(experiment)

    def __enter__(self) -> Self:
        """Open the session."""
        self.open()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        """Close the session."""
        self.close()
