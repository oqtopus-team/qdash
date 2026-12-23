"""Instrument coordination: the schedule request and result, the lease, and the session.

A Qblox Cluster serves one program per sequencer at a time, and a lab often shares one between
people and tools. QDash must not start a schedule while another one runs, must give up cleanly
instead of waiting forever, and must leave the Cluster stopped and closed when a run fails or
is cancelled. Three pieces cover that:

- :class:`ScheduleRequest` is one unit of work: a task's native schedule builder, the device
  element it drives, its sweep axis, its run settings, and the calibration inputs it used.
  :class:`MeasurementResult` is what comes back: the averaged complex signal per sweep point
  and its provenance, which always says whether the data are a live acquisition or replayed.
- :class:`InstrumentLease` is one exclusive claim on the Clusters a configuration drives,
  one lock per physical Cluster taken in sorted order. Each is an in-process lock, and with a
  ``lock_dir`` also an exclusive ``flock`` there, so other processes and hosts wait too. A claim not granted within the
  timeout raises :class:`InstrumentBusyError`, naming the holder the lock file records. The
  operating system drops a ``flock`` when its process dies, so a crashed worker never leaves
  the instruments locked.
- :class:`InstrumentSession` owns the runner: ``open()`` builds it (connecting the Clusters),
  ``close()`` releases it. With the ``execution`` lock scope, connecting, each
  :meth:`InstrumentSession.run`, and closing each claim the instruments for their duration;
  with ``session`` the claim lasts from open to close.

Nothing here imports ``qblox_scheduler``; the runner is any :class:`ScheduleRunner`.
"""

from __future__ import annotations

import json
import os
import re
import socket
import stat
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Final, Literal, Protocol, Self

import numpy as np

if TYPE_CHECKING:
    from types import TracebackType

    from qdash_qblox.backend.config import LockScope

DataOrigin = Literal["live", "replay"]
"""Where a result's data come from: a physical acquisition, or a recorded replay dataset."""

ACQ_LABEL: Final = "S_21"
"""The acquisition label every schedule of this plugin measures under."""

_UNSAFE_FILE_CHARS: Final = re.compile(r"[^A-Za-z0-9._-]+")

_REGISTRY_LOCK: Final = threading.Lock()
_PROCESS_LOCKS: dict[str, threading.Lock] = {}


class InstrumentBusyError(TimeoutError):
    """The instruments stayed claimed by someone else for longer than the lock timeout."""

    def __init__(self, key: str, waited_s: float, *, holder: str | None, what: str) -> None:
        """Describe who held ``key`` and how long QDash waited for ``what``."""
        held_by = "" if holder is None else f"; held by {holder}"
        super().__init__(
            f"Qblox instruments {key} stayed busy for {waited_s:.1f} s while waiting for "
            f"{what}{held_by}"
        )
        self.key = key
        self.waited_s = waited_s
        self.holder = holder


class InstrumentSessionClosedError(RuntimeError):
    """A schedule was submitted to a session that is not open."""


class AbandonedCallError(TimeoutError):
    """A call to the instruments timed out, but its thread is still running.

    The thread cannot be stopped, and if it finishes later it may still create or replace
    instruments (the ``HardwareAgent`` recreates a Cluster that exists under its name). So
    whoever holds the instrument lease for the call must not let it go yet: it hands the
    release to :meth:`hand_off`, which runs it once the thread has finished and its own
    cleanup has run.
    """

    def __init__(self, message: str, hand_off: Callable[[Callable[[], object]], None]) -> None:
        """Describe the timeout; ``hand_off`` defers a callback until the thread is done."""
        super().__init__(message)
        self._hand_off = hand_off

    def hand_off(self, release: Callable[[], object]) -> None:
        """Run ``release`` exactly once, after the abandoned call and its cleanup finish.

        If they already have, ``release`` runs now, on the caller's thread.
        """
        self._hand_off(release)


def abandoned_call(error: BaseException) -> AbandonedCallError | None:
    """Return the :class:`AbandonedCallError` behind ``error``, if a call was abandoned.

    An interrupt (``KeyboardInterrupt``) that arrives while a call runs is re-raised as
    itself, with the abandoned call as its cause, so it stays an interrupt and still tells
    the lease holder to hand the release off.
    """
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        if isinstance(current, AbandonedCallError):
            return current
        seen.add(id(current))
        current = current.__cause__ or current.__context__
    return None


ScheduleBuilder = Callable[[Any], Any]
"""Builds a task's native schedule from the device element it drives.

It runs only in a runner that executes schedules, so it may import ``qblox_scheduler`` inside
its body. The argument is the element object the ``QuantumDevice`` holds.
"""


def _frozen_array(values: object, dtype: type = np.float64) -> np.ndarray:
    array = np.array(values, dtype=dtype)
    array.setflags(write=False)
    return array


def _frozen_numbers(values: Mapping[str, Any]) -> Mapping[str, Any]:
    return MappingProxyType(dict(values))


@dataclass(frozen=True)
class ScheduleRequest:
    """One native schedule a task asks the backend to run.

    Attributes:
        name: The program identifier, such as ``qblox.t1``; names the replay dataset too.
        element: The device element the schedule drives, such as ``q0``.
        build: The task's builder; the runner calls it with the element object.
        axes: The sweep, one axis in SI units, one value per acquired point. It and
            ``parameters`` are what a replay dataset must match exactly.
        parameters: The run settings that shape the data (repetitions, detuning), recorded
            with the result.
        inputs: Calibration inputs the schedule used (frequencies in Hz), recorded with the
            result. A replay dataset records the ones it was made with; they are reported,
            not matched, because they move with every calibration.
        acq_label: The acquisition label the schedule measures under.

    """

    name: str
    element: str
    build: ScheduleBuilder = field(compare=False)
    axes: Mapping[str, np.ndarray]
    parameters: Mapping[str, Any] = field(default_factory=dict)
    inputs: Mapping[str, float | None] = field(default_factory=dict)
    acq_label: str = ACQ_LABEL

    def __post_init__(self) -> None:
        """Freeze the axes and check they describe one sweep.

        Raises:
            ValueError: If there is no axis, an axis is not one-dimensional or not finite, or
                two differ in length.

        """
        if not self.name or not self.element:
            raise ValueError("A schedule request needs a name and a device element")
        if not self.axes:
            raise ValueError(f"Schedule {self.name} declares no sweep axis")
        axes = {name: _frozen_array(values) for name, values in self.axes.items()}
        shapes = {array.shape for array in axes.values()}
        if len(shapes) != 1 or len(next(iter(shapes))) != 1:
            raise ValueError(
                f"Schedule {self.name} needs one-dimensional sweep axes of one length, "
                f"got shapes {sorted(shapes)}"
            )
        if not all(np.all(np.isfinite(array)) for array in axes.values()):
            raise ValueError(f"Schedule {self.name} has a sweep axis that is not finite")
        object.__setattr__(self, "axes", MappingProxyType(axes))
        object.__setattr__(self, "parameters", _frozen_numbers(self.parameters))
        object.__setattr__(self, "inputs", _frozen_numbers(self.inputs))

    @property
    def points(self) -> int:
        """The number of points of the sweep."""
        return next(iter(self.axes.values())).size


@dataclass(frozen=True)
class MeasurementResult:
    """The averaged signal a schedule returned, the boundary between running and analysis.

    Attributes:
        request: What ran.
        signal: The averaged complex acquisition per sweep point, in volts.
        origin: ``live`` for an acquisition on a Cluster, ``replay`` for a replay dataset.
        provenance: How the data came to be: the mode, whether a schedule executed, the
            replay dataset and its digest, the software versions.

    """

    request: ScheduleRequest
    signal: np.ndarray
    origin: DataOrigin
    provenance: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """Freeze the signal and check it matches the sweep.

        Raises:
            ValueError: If the signal's shape is not the sweep's or the origin is unknown.

        """
        if self.origin not in ("live", "replay"):
            raise ValueError(f"Unknown data origin {self.origin!r}")
        signal = _frozen_array(np.asarray(self.signal).ravel(), np.complex128)
        if signal.shape != (self.request.points,):
            raise ValueError(
                f"Schedule {self.request.name} returned {signal.size} points, the sweep has "
                f"{self.request.points}"
            )
        object.__setattr__(self, "signal", signal)
        object.__setattr__(
            self, "provenance", MappingProxyType({**self.provenance, "data_origin": self.origin})
        )

    @property
    def is_replay(self) -> bool:
        """Whether the data are replayed rather than acquired."""
        return self.origin == "replay"


class ScheduleRunner(Protocol):
    """Runs schedule requests on one connection; the real ones are in ``runtime.py``."""

    def run(self, request: ScheduleRequest) -> MeasurementResult:
        """Build, run, and fetch ``request``."""
        ...

    def version(self) -> str:
        """Describe the software stack behind the runner."""
        ...

    def close(self) -> None:
        """Stop anything running and release the instruments the runner connected."""
        ...


def _process_lock(key: str) -> threading.Lock:
    with _REGISTRY_LOCK:
        return _PROCESS_LOCKS.setdefault(key, threading.Lock())


def lock_file_path(lock_dir: str | Path, key: str) -> Path:
    """Return the lock file of instruments ``key`` under ``lock_dir``."""
    return Path(lock_dir) / f"qdash-qblox-{_UNSAFE_FILE_CHARS.sub('_', key)}.lock"


class InstrumentLease:
    """One exclusive claim on a set of Clusters, released by :meth:`release` or the context exit.

    Each Cluster has its own lock, named by its key (see ``ClusterDescription.lock_key``).
    The lease claims them one by one in sorted order and gives back every lock it took if a
    later one stays busy, so leases on overlapping sets of Clusters exclude each other
    without deadlocking. A lease is not reentrant: acquire it once, release it once. Any
    thread may release it.
    """

    def __init__(
        self,
        keys: str | Iterable[str],
        *,
        timeout_s: float,
        poll_interval_s: float,
        lock_dir: str | Path | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """Prepare a claim on ``keys``; nothing is locked until :meth:`acquire`.

        Raises:
            ValueError: If no key is given.

        """
        self.keys: tuple[str, ...] = tuple(sorted({keys} if isinstance(keys, str) else set(keys)))
        if not self.keys:
            raise ValueError("An instrument lease needs at least one Cluster key")
        self.key = ",".join(self.keys)
        self.timeout_s = timeout_s
        self.poll_interval_s = poll_interval_s
        self.lock_paths: tuple[Path, ...] = (
            () if lock_dir is None else tuple(lock_file_path(lock_dir, key) for key in self.keys)
        )
        self._clock = clock
        self._sleep = sleep
        self._thread_locks = tuple(_process_lock(key) for key in self.keys)
        self._state = threading.Lock()
        self._taken_locks: list[threading.Lock] = []
        self._fds: list[int] = []
        self._held = False

    @property
    def held(self) -> bool:
        """Whether this lease currently holds the instruments."""
        return self._held

    def acquire(self) -> None:
        """Claim every Cluster, waiting at most ``timeout_s`` in total.

        Raises:
            InstrumentBusyError: If a Cluster stays claimed for the whole timeout; the
                Clusters claimed before it are released again.
            RuntimeError: If this lease already holds them.
            OSError: If a lock file cannot be created or locked for another reason.

        """
        with self._state:
            if self._held:
                raise RuntimeError(f"The lease on {self.key} is already held")
            start = self._clock()
            try:
                for index, key in enumerate(self.keys):
                    self._claim(index, key, start)
            except BaseException:
                self._give_back()
                raise
            self._held = True

    def _claim(self, index: int, key: str, start: float) -> None:
        remaining = max(0.0, self.timeout_s - (self._clock() - start))
        thread_lock = self._thread_locks[index]
        if not thread_lock.acquire(timeout=remaining):
            raise InstrumentBusyError(
                key,
                self._clock() - start,
                holder="another QDash task in this process",
                what="the instrument lock",
            )
        self._taken_locks.append(thread_lock)
        if self.lock_paths:
            self._fds.append(self._lock_file(self.lock_paths[index], key, start))

    def _give_back(self) -> None:
        """Release what this lease took, last claimed first."""
        fds, self._fds = self._fds, []
        locks, self._taken_locks = self._taken_locks, []
        for fd in reversed(fds):
            # Closing the descriptor drops the flock; clear the holder first so a waiting
            # user does not report a stale one.
            with suppress(OSError):
                os.ftruncate(fd, 0)
            with suppress(OSError):
                os.close(fd)
        for lock in reversed(locks):
            lock.release()

    def _lock_file(self, path: Path, key: str, start: float) -> int:
        try:
            import fcntl
        except ImportError as e:
            raise OSError(
                "backend_options.lock_dir needs POSIX file locks (fcntl), which this platform "
                "does not provide"
            ) from e
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = _open_lock_file(path)
        try:
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    waited = self._clock() - start
                    if waited >= self.timeout_s:
                        raise InstrumentBusyError(
                            key,
                            waited,
                            holder=_read_holder(path),
                            what=f"the lock file {path}",
                        ) from None
                    self._sleep(min(self.poll_interval_s, self.timeout_s - waited))
            _write_holder(fd, key)
        except BaseException:
            os.close(fd)
            raise
        return fd

    def release(self) -> None:
        """Release the instruments; releasing a lease that is not held does nothing."""
        with self._state:
            if not self._held:
                return
            self._held = False
            self._give_back()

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


def _open_lock_file(path: Path) -> int:
    """Open or create the lock file at ``path``, refusing anything but a regular file.

    The lock directory is shared with other users, so the file at a predictable name may have
    been replaced. Writing the holder truncates the file, so a symbolic link must never be
    followed (``O_NOFOLLOW``) and the opened object must be a regular file.

    Raises:
        OSError: If ``path`` is a symbolic link or not a regular file, or cannot be opened.

    """
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(path, flags, 0o666)
    except OSError as e:
        if path.is_symlink():
            raise OSError(e.errno, f"Refusing the lock file {path}: it is a symbolic link") from e
        raise
    try:
        regular = stat.S_ISREG(os.fstat(fd).st_mode)
    except BaseException:
        os.close(fd)
        raise
    if not regular:
        os.close(fd)
        raise OSError(f"Refusing the lock file {path}: it is not a regular file")
    return fd


def _write_holder(fd: int, key: str) -> None:
    holder: dict[str, Any] = {
        "instruments": key,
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


class InstrumentSession:
    """The lifecycle of one QDash connection to a set of Clusters.

    ``open()`` builds the runner (and, with the ``session`` scope, claims the instruments);
    ``close()`` releases both; :meth:`run` submits one schedule. Schedules from different
    threads on one session run one at a time, and ``close()`` waits for a running schedule to
    finish instead of tearing the connection down under it.

    Connecting and tearing down touch the instruments (a teardown stops the sequencers), so
    with the ``execution`` scope both also claim the instruments for their duration: closing
    one session never stops a Cluster while another session's schedule holds it.
    """

    def __init__(
        self,
        *,
        key: str,
        runner_factory: Callable[[], ScheduleRunner],
        lease_factory: Callable[[], InstrumentLease],
        lock_scope: LockScope,
    ) -> None:
        """Prepare a closed session; nothing connects until :meth:`open`."""
        self.key = key
        self.lock_scope: LockScope = lock_scope
        self._runner_factory = runner_factory
        self._lease_factory = lease_factory
        # _run_lock is always taken before _state_lock.
        self._run_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._runner: ScheduleRunner | None = None
        self._session_lease: InstrumentLease | None = None

    @property
    def is_open(self) -> bool:
        """Whether the session holds a live runner."""
        return self._runner is not None

    def open(self) -> None:
        """Connect, claiming the instruments first with the ``session`` scope; idempotent.

        Raises:
            InstrumentBusyError: If the instruments stay claimed by someone else.
            AbandonedCallError: If connecting timed out; the instruments stay claimed until
                the abandoned connection finishes and is cleaned up.

        """
        with self._state_lock:
            if self._runner is not None:
                return
            lease = self._lease_factory()
            lease.acquire()
            try:
                runner = self._runner_factory()
            except BaseException as e:
                abandoned = abandoned_call(e)
                if abandoned is None:
                    lease.release()
                else:
                    # The connection is still running in the background; keep the
                    # instruments claimed until it finishes and closes what it opened, so
                    # no other session connects to the Clusters it may still replace.
                    abandoned.hand_off(lease.release)
                raise
            if self.lock_scope == "session":
                self._runner, self._session_lease = runner, lease
            else:
                self._runner = runner
                lease.release()

    def close(self) -> None:
        """Release the runner and any session claim; closing a closed session does nothing.

        With the ``execution`` scope it first claims the instruments, so it waits for another
        session's schedule instead of stopping the Cluster under it.

        Raises:
            InstrumentBusyError: If the instruments stay claimed for the whole lock timeout;
                the session then stays open, untouched, and closing can be tried again.

        """
        with self._run_lock, self._state_lock:
            if self._runner is None:
                return
            lease = self._session_lease
            if lease is None:
                lease = self._lease_factory()
                lease.acquire()
            runner, self._runner, self._session_lease = self._runner, None, None
            try:
                runner.close()
            finally:
                lease.release()

    def version(self) -> str:
        """Describe the runner's software stack.

        Raises:
            InstrumentSessionClosedError: If the session is not open.

        """
        return self._require_runner().version()

    def _require_runner(self) -> ScheduleRunner:
        with self._state_lock:
            runner = self._runner
        if runner is None:
            raise InstrumentSessionClosedError(f"The session on {self.key} is not open")
        return runner

    def run(self, request: ScheduleRequest) -> MeasurementResult:
        """Run ``request``, claiming the instruments for it with the ``execution`` scope.

        Raises:
            InstrumentSessionClosedError: If the session is not open.
            InstrumentBusyError: If the instruments stay claimed longer than the timeout.

        """
        with self._run_lock:
            runner = self._require_runner()
            if self.lock_scope == "session":
                return runner.run(request)
            with self._lease_factory():
                return runner.run(request)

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


__all__ = [
    "ACQ_LABEL",
    "AbandonedCallError",
    "DataOrigin",
    "InstrumentBusyError",
    "InstrumentLease",
    "InstrumentSession",
    "InstrumentSessionClosedError",
    "MeasurementResult",
    "ScheduleBuilder",
    "ScheduleRequest",
    "ScheduleRunner",
    "abandoned_call",
    "lock_file_path",
]
