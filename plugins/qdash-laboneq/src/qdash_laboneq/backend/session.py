"""Setup coordination and the experiment boundary: the lease, the session, requests, results.

Zurich Instruments instruments behind one LabOne Data Server are usually shared, and only one
LabOne Q session may drive them at a time. Two pieces cover that:

- :class:`SetupLease` is one exclusive claim on a setup: its Data Server and each of its
  instruments, every one a lock key of its own. For each key it always takes an in-process
  lock, so backends in one worker never overlap, and with a ``lock_dir`` on a filesystem every
  user shares, it also takes an exclusive ``flock`` on a lock file there, so processes on other
  hosts wait too. A claim not granted within the timeout raises
  :class:`SetupBusyError` naming the holder the lock file records. The operating system drops a
  ``flock`` when its process dies, so a crashed worker never leaves the setup locked.
- :class:`LabOneQSession` owns the runner that talks to LabOne Q: ``open()`` connects it within
  ``connect_timeout_s``, ``close()`` disconnects it, and :meth:`LabOneQSession.run` runs one
  experiment within ``run_timeout_s``, each under the setup lease. With the ``execution`` lock
  scope each of them claims the setup for itself; with ``session`` the claim lasts from open to
  close. A run that fails or is interrupted closes the session, so the next run reconnects to a
  clean state instead of reusing a half-run one; a call that times out hands its runner and
  lease to the helper thread, which releases the lease only after the vendor call returned.

The unit of work is an :class:`ExperimentRequest`: which native tune-up experiment to build, the
quantum element it drives, its sweep in native SI units, and the temporary parameter overrides
it runs with. The runner returns an :class:`AcquisitionResult`: the acquired complex result,
its calibration traces, and where the data came from (:data:`DataOrigin`). Nothing here imports
``laboneq``; the runner is any :class:`ExperimentRunner`.
"""

from __future__ import annotations

import json
import logging
import os
import re
import socket
import stat
import threading
import time
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Final, Literal, Protocol, Self, TypeVar

import numpy as np

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping
    from types import TracebackType

    from qdash_laboneq.backend.config import LockScope

ExperimentKind = Literal[
    "resonator_spectroscopy",
    "qubit_spectroscopy",
    "amplitude_rabi",
    "lifetime_measurement",
    "ramsey",
]
EXPERIMENT_KINDS: Final[tuple[str, ...]] = (
    "resonator_spectroscopy",
    "qubit_spectroscopy",
    "amplitude_rabi",
    "lifetime_measurement",
    "ramsey",
)
DataOrigin = Literal["hardware", "emulation_synthetic", "emulation_replay"]
"""Where an acquisition's data came from.

``hardware`` data were measured. Both emulation origins ran the native experiment through the
LabOne Q emulator, whose acquisitions are placeholders, and analyze ``emulation_synthetic``
(a deterministic model of the qubit built from its baseline parameters) or
``emulation_replay`` (a recording from ``replay_dir``) instead.
"""

_T = TypeVar("_T")
_UNSAFE_FILE_CHARS: Final = re.compile(r"[^A-Za-z0-9._-]+")
_LOGGER: Final = logging.getLogger(__name__)
_REGISTRY_LOCK: Final = threading.Lock()
_PROCESS_LOCKS: dict[str, threading.Lock] = {}


class SetupBusyError(TimeoutError):
    """The setup stayed claimed by someone else for longer than the configured timeout."""

    def __init__(self, setup_key: str, waited_s: float, *, holder: str | None, what: str) -> None:
        """Describe who held ``setup_key`` and how long QDash waited for ``what``."""
        held_by = "" if holder is None else f"; held by {holder}"
        super().__init__(
            f"Setup {setup_key} stayed busy for {waited_s:.1f} s while waiting for {what}{held_by}"
        )
        self.setup_key = setup_key
        self.waited_s = waited_s
        self.holder = holder


class SessionClosedError(RuntimeError):
    """An experiment was submitted to a session that is not open."""


class ExperimentTimeoutError(TimeoutError):
    """Connecting or running an experiment took longer than its timeout."""


def _frozen(values: object, dtype: type) -> np.ndarray:
    array = np.array(values, dtype=dtype)
    array.setflags(write=False)
    return array


@dataclass(frozen=True)
class ExperimentRequest:
    """One native LabOne Q tune-up experiment a task asks the backend to run.

    Attributes:
        experiment: The laboneq-applications experiment module to build it with.
        qubit: The quantum element UID it drives.
        sweep: The swept values in native SI units: absolute frequencies in Hz for the
            spectroscopies, drive amplitudes for Rabi, delays in seconds otherwise.
        temporary_parameters: Native parameters the qubit runs with for this experiment only,
            such as a ``readout_resonator_frequency`` QDash stored; the baseline is untouched.
        options: Experiment settings: ``count`` (averages), and ``detuning`` in Hz for Ramsey.

    """

    experiment: ExperimentKind
    qubit: str
    sweep: np.ndarray
    temporary_parameters: Mapping[str, float] = field(default_factory=dict)
    options: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """Freeze the sweep and check it is one finite, non-empty axis.

        Raises:
            ValueError: If the experiment is unknown or the sweep is not one finite axis.

        """
        if self.experiment not in EXPERIMENT_KINDS:
            raise ValueError(f"Unknown LabOne Q experiment {self.experiment!r}")
        if not self.qubit:
            raise ValueError("An experiment request needs a quantum element UID")
        sweep = _frozen(self.sweep, np.float64)
        if sweep.ndim != 1 or sweep.size < 2 or not np.all(np.isfinite(sweep)):
            raise ValueError(
                f"Experiment {self.experiment} needs a finite one-dimensional sweep of at least "
                "two points"
            )
        object.__setattr__(self, "sweep", sweep)
        object.__setattr__(
            self, "temporary_parameters", MappingProxyType(dict(self.temporary_parameters))
        )
        object.__setattr__(self, "options", MappingProxyType(dict(self.options)))

    @property
    def name(self) -> str:
        """The experiment's identifier, recorded with the raw data."""
        return f"laboneq.{self.experiment}"

    @property
    def points(self) -> int:
        """The number of sweep points."""
        return int(self.sweep.size)


@dataclass(frozen=True)
class AcquisitionResult:
    """The acquired data of one experiment, the boundary between running and analysis.

    Attributes:
        request: What ran.
        data: The complex result of the qubit's ``<uid>/result`` handle, one value per sweep
            point, in the shape LabOne Q acquired it.
        origin: Where the data came from; see :data:`DataOrigin`.
        cal_traces: The averaged calibration traces (``g``, ``e``) the experiment acquired,
            empty for the spectroscopies.
        metadata: Facts about the run: the LabOne Q release, the native handles and their
            axis names, the temporary parameters, and for emulation where the data came from.

    """

    request: ExperimentRequest
    data: np.ndarray
    origin: DataOrigin
    cal_traces: Mapping[str, complex] = field(default_factory=dict)
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """Freeze the data and check it matches the sweep.

        Raises:
            ValueError: If the data or a calibration trace does not fit the request.

        """
        data = _frozen(self.data, np.complex128)
        if data.shape != (self.request.points,):
            raise ValueError(
                f"Experiment {self.request.name} returned data of shape {data.shape}; the sweep "
                f"has {self.request.points} points"
            )
        unknown = set(self.cal_traces) - {"g", "e", "f"}
        if unknown:
            raise ValueError(f"Unknown calibration traces {sorted(unknown)}")
        object.__setattr__(self, "data", data)
        object.__setattr__(
            self,
            "cal_traces",
            MappingProxyType({state: complex(v) for state, v in self.cal_traces.items()}),
        )
        object.__setattr__(self, "metadata", MappingProxyType(dict(self.metadata)))

    @property
    def is_measured(self) -> bool:
        """Whether the data were measured on hardware rather than synthesized or replayed."""
        return self.origin == "hardware"


class ExperimentRunner(Protocol):
    """Runs experiment requests on one LabOne Q connection; the real one is in ``runtime.py``."""

    def run(self, request: ExperimentRequest) -> AcquisitionResult:
        """Build, compile, run, and read back ``request``."""
        ...

    def version(self) -> str:
        """Describe the software stack behind the runner."""
        ...

    def abort(self) -> None:
        """Stop what the runner is doing as far as it can; called from another thread."""
        ...

    def close(self) -> None:
        """Disconnect the LabOne Q session."""
        ...


def _process_lock(setup_key: str) -> threading.Lock:
    with _REGISTRY_LOCK:
        return _PROCESS_LOCKS.setdefault(setup_key, threading.Lock())


def lock_file_path(lock_dir: str | Path, setup_key: str) -> Path:
    """Return the lock file of ``setup_key`` under ``lock_dir``."""
    return Path(lock_dir) / f"qdash-laboneq-{_UNSAFE_FILE_CHARS.sub('_', setup_key)}.lock"


class SetupLease:
    """One exclusive claim on every resource of a setup, released by :meth:`release`.

    A setup has several lock keys (see ``LabOneQBackendOptions.lock_keys``): its Data Server
    and each of its instruments. The lease takes them in sorted order and releases them in
    reverse, so two leases that share any key wait for each other and never deadlock. A claim
    that fails part way releases the keys it already took. A lease is not reentrant: acquire it
    once, release it once. Any thread may release it, which lets a helper thread that outlives
    a timed-out call release the lease once its cleanup is done.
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
            ValueError: If there is no key to lock.

        """
        names = (keys,) if isinstance(keys, str) else tuple(keys)
        self.keys: tuple[str, ...] = tuple(sorted(set(names)))
        if not self.keys:
            raise ValueError("A setup lease needs at least one lock key")
        self.setup_key = ", ".join(self.keys)
        self.timeout_s = timeout_s
        self.poll_interval_s = poll_interval_s
        self.lock_dir = None if lock_dir is None else Path(lock_dir)
        self._clock = clock
        self._sleep = sleep
        self._state = threading.Lock()
        # The keys taken so far, in acquisition order: the process lock and the lock file.
        self._taken: list[tuple[threading.Lock, int | None]] = []
        self._held = False

    @property
    def lock_paths(self) -> tuple[Path, ...]:
        """The lock files of the keys, or nothing without a ``lock_dir``."""
        if self.lock_dir is None:
            return ()
        return tuple(lock_file_path(self.lock_dir, key) for key in self.keys)

    @property
    def held(self) -> bool:
        """Whether this lease currently holds the setup."""
        return self._held

    def acquire(self) -> None:
        """Claim every key, waiting at most ``timeout_s`` in total.

        Raises:
            SetupBusyError: If a key stays claimed for the whole timeout.
            RuntimeError: If this lease already holds the setup.
            OSError: If a lock file cannot be created or locked for another reason.

        """
        with self._state:
            if self._held:
                raise RuntimeError(f"The lease on {self.setup_key} is already held")
            start = self._clock()
            try:
                for key in self.keys:
                    self._take(key, start)
            except BaseException:
                self._release_taken()
                raise
            self._held = True

    def _take(self, key: str, start: float) -> None:
        thread_lock = _process_lock(key)
        remaining = max(0.0, self.timeout_s - (self._clock() - start))
        if not thread_lock.acquire(timeout=remaining):
            raise SetupBusyError(
                key,
                self._clock() - start,
                holder="another QDash task in this process",
                what="the setup lock",
            )
        try:
            fd = None
            if self.lock_dir is not None:
                fd = self._lock_file(key, lock_file_path(self.lock_dir, key), start)
        except BaseException:
            thread_lock.release()
            raise
        self._taken.append((thread_lock, fd))

    def _lock_file(self, key: str, path: Path, start: float) -> int:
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
                        raise SetupBusyError(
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

    def _release_taken(self) -> None:
        """Release the keys taken so far, last first; the caller holds ``_state``."""
        while self._taken:
            thread_lock, fd = self._taken.pop()
            try:
                if fd is not None:
                    # Closing the descriptor drops the flock; clear the holder first so a
                    # waiting user does not report a stale one.
                    with suppress(OSError):
                        os.ftruncate(fd, 0)
                    os.close(fd)
            finally:
                thread_lock.release()

    def release(self) -> None:
        """Release the setup; releasing a lease that is not held does nothing."""
        with self._state:
            if not self._held:
                return
            self._held = False
            self._release_taken()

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


def _write_holder(fd: int, setup_key: str) -> None:
    holder: dict[str, Any] = {
        "setup": setup_key,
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


def call_with_timeout(
    function: Callable[[], _T],
    timeout_s: float,
    *,
    what: str,
    on_timeout: Callable[[], None],
    on_late: Callable[[_T | None], None] | None = None,
    abandoned: threading.Event | None = None,
) -> _T:
    """Call ``function`` on a helper thread and wait at most ``timeout_s`` for it.

    LabOne Q's ``connect``, ``compile``, and ``run`` block without a timeout of their own. When
    the wait times out or the waiting thread is interrupted, the call is abandoned: ``abandoned``
    is set, ``on_timeout`` notifies the work to stop, and the call raises at once.
    ``on_timeout`` runs under the same lock the helper thread takes to decide whether the call
    was abandoned, so it must not block, and whatever it starts is visible to ``on_late``. The
    helper thread keeps running; when ``function`` finally returns or raises, it calls
    ``on_late`` with the value (``None`` after an exception). Whatever the caller held for the
    call, such as the runner and the setup lease, belongs to ``on_late`` from then on, so it is
    cleaned up and released only after the work has really stopped.

    A caller interrupted just as ``function`` finished never receives the value either, so the
    call counts as abandoned too: ``on_late`` runs on the calling thread before the interruption
    propagates, and nothing the call created leaks. The helper thread is a daemon, so a wedged
    instrument call never keeps the worker alive.

    Raises:
        ExperimentTimeoutError: If ``function`` does not return within ``timeout_s``.

    """
    gave_up = abandoned if abandoned is not None else threading.Event()
    handoff = threading.Lock()
    done = threading.Event()
    values: list[_T] = []
    errors: list[BaseException] = []

    def target() -> None:
        try:
            values.append(function())
        except BaseException as e:
            errors.append(e)
        finally:
            with handoff:
                late = gave_up.is_set()
                done.set()
        if late and on_late is not None:
            try:
                on_late(values[0] if values else None)
            except Exception:
                _LOGGER.exception("Cleanup after an abandoned LabOne Q %s failed", what)

    worker = threading.Thread(target=target, name=f"laboneq-{what}", daemon=True)
    worker.start()
    interrupted: BaseException | None = None
    try:
        done.wait(timeout_s)
    except BaseException as e:
        interrupted = e
    with handoff:
        finished = done.is_set()
        if not finished or interrupted is not None:
            gave_up.set()
        if not finished:
            # Under the lock, so the helper thread sees what on_timeout started before it
            # decides how to clean up.
            try:
                on_timeout()
            except Exception:
                _LOGGER.exception("Stopping the LabOne Q %s failed", what)
    if not finished:
        if interrupted is not None:
            raise interrupted
        raise ExperimentTimeoutError(f"LabOne Q {what} did not finish within {timeout_s:g} s")
    if interrupted is not None:
        # The helper thread finished before the call was abandoned and will not clean up, and
        # the value never reaches the caller. The cleanup may block on the instruments, so it
        # runs on a thread of its own rather than holding up the interrupted caller.
        if on_late is not None:
            cleanup = on_late
            value = values[0] if values else None
            _notify(lambda: cleanup(value), f"cleanup after an interrupted {what}")
        raise interrupted
    if errors:
        raise errors[0]
    return values[0]


def _notify(action: Callable[[], None], what: str) -> threading.Thread:
    """Run ``action`` on a daemon thread, so a blocking vendor call never holds up the caller.

    Its failure is logged, not raised: it is an abort or a cleanup nobody waits for.

    Returns the thread, so whoever releases the setup can wait for ``action`` to finish first.
    """

    def target() -> None:
        try:
            action()
        except Exception:
            _LOGGER.exception("LabOne Q %s failed", what)

    thread = threading.Thread(target=target, name=f"laboneq-{what}", daemon=True)
    thread.start()
    return thread


class LabOneQSession:
    """The lifecycle of one QDash connection to a LabOne Q setup.

    Every native call on the setup runs under its lease: ``open()`` connects and ``close()``
    disconnects under one, whatever the scope, so a session never connects to or disconnects
    instruments another owner is using. With the ``session`` scope the lease ``open()`` takes
    is kept until ``close()`` has disconnected; with ``execution`` each of ``open()``,
    :meth:`run`, and ``close()`` takes and releases its own. Experiments from different threads
    on one session run one at a time, and ``close()`` waits for a running experiment.
    """

    def __init__(
        self,
        *,
        setup_key: str,
        runner_factory: Callable[[], ExperimentRunner],
        lease_factory: Callable[[], SetupLease],
        lock_scope: LockScope,
        connect_timeout_s: float,
        run_timeout_s: float,
    ) -> None:
        """Prepare a closed session; nothing connects until :meth:`open`."""
        self.setup_key = setup_key
        self.lock_scope: LockScope = lock_scope
        self.connect_timeout_s = connect_timeout_s
        self.run_timeout_s = run_timeout_s
        self._runner_factory = runner_factory
        self._lease_factory = lease_factory
        # _run_lock is always taken before _state_lock.
        self._run_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._runner: ExperimentRunner | None = None
        self._session_lease: SetupLease | None = None

    @property
    def is_open(self) -> bool:
        """Whether the session holds a connected runner."""
        return self._runner is not None

    def open(self) -> None:
        """Claim the setup and connect; idempotent.

        A connect that times out is abandoned with its lease: the helper thread closes a runner
        that connects late and only then releases the lease, so the next owner never shares the
        setup with a connection nobody owns.

        Raises:
            SetupBusyError: If the setup cannot be claimed in time.
            ExperimentTimeoutError: If connecting takes longer than ``connect_timeout_s``.

        """
        with self._state_lock:
            if self._runner is not None:
                return
            lease = self._lease_factory()
            lease.acquire()

            def late(runner: ExperimentRunner | None) -> None:
                try:
                    if runner is not None:
                        runner.close()
                finally:
                    lease.release()

            abandoned = threading.Event()
            try:
                runner = call_with_timeout(
                    self._runner_factory,
                    self.connect_timeout_s,
                    what="connect",
                    on_timeout=_nothing,
                    on_late=late,
                    abandoned=abandoned,
                )
            except BaseException:
                if not abandoned.is_set():
                    lease.release()
                raise
            self._runner = runner
            if self.lock_scope == "session":
                self._session_lease = lease
            else:
                lease.release()

    def _release(self) -> None:
        """Disconnect the runner and drop the session lease; the caller holds ``_state_lock``.

        With the ``execution`` scope the caller also holds a lease for the disconnect.
        """
        runner, self._runner = self._runner, None
        lease, self._session_lease = self._session_lease, None
        try:
            if runner is not None:
                runner.close()
        finally:
            if lease is not None:
                lease.release()

    def close(self) -> None:
        """Disconnect under the setup lease; closing a closed session does nothing.

        Raises:
            SetupBusyError: If the ``execution`` scope cannot claim the setup in time; the
                session then stays open and nothing is disconnected.

        """
        with self._run_lock, self._state_lock:
            if self._runner is None or self.lock_scope == "session":
                # The session lease, when there is one, is still held from open().
                self._release()
                return
            with self._lease_factory():
                self._release()

    def version(self) -> str:
        """Describe the runner's software stack.

        Raises:
            SessionClosedError: If the session is not open.

        """
        return self._require_runner().version()

    def _require_runner(self) -> ExperimentRunner:
        with self._state_lock:
            runner = self._runner
        if runner is None:
            raise SessionClosedError(f"The LabOne Q session on {self.setup_key} is not open")
        return runner

    def _run_once(
        self, runner: ExperimentRunner, request: ExperimentRequest, run_lease: SetupLease | None
    ) -> AcquisitionResult:
        """Run ``request`` and release ``run_lease``, or hand it to the abandoned run.

        A run that fails or is interrupted leaves the LabOne Q session in an unknown state, so
        the session disconnects and the next run reconnects; the disconnect runs on a helper
        thread that keeps the leases until it is done, so the failure returns at once. A run
        that times out is abandoned at once: the runner is asked to abort on another thread, the session forgets the runner,
        and the helper thread releases the leases only when the run, the abort, and the close
        have all returned, so the caller waits about ``run_timeout_s`` and no longer, and nothing
        of the abandoned run touches the setup once someone else holds it.
        """
        with self._state_lock:
            session_lease = self._session_lease
        owned = [lease for lease in (run_lease, session_lease) if lease is not None]
        # Filled under call_with_timeout's handoff lock, before late() can read it.
        aborts: list[threading.Thread] = []

        def abort() -> None:
            aborts.append(_notify(runner.abort, "abort"))

        def late(_result: AcquisitionResult | None) -> None:
            try:
                for thread in aborts:
                    # abort() disconnects; it must finish before the setup changes hands.
                    thread.join()
                runner.close()
            finally:
                for lease in owned:
                    lease.release()

        abandoned = threading.Event()
        try:
            result = call_with_timeout(
                lambda: runner.run(request),
                self.run_timeout_s,
                what=f"experiment {request.name} on {request.qubit}",
                on_timeout=abort,
                on_late=late,
                abandoned=abandoned,
            )
        except BaseException:
            # The session forgets the runner and its lease either way; whoever cleans up owns
            # them now and releases the leases only after the runner is closed.
            with self._state_lock:
                if self._runner is runner:
                    self._runner = None
                if self._session_lease is session_lease:
                    self._session_lease = None
            if not abandoned.is_set():
                # The run failed promptly, but closing the runner may block on the
                # instruments: close it on a helper thread so the failure returns at once.
                _notify(lambda: late(None), "cleanup after a failed run")
            raise
        if run_lease is not None:
            run_lease.release()
        return result

    def run(self, request: ExperimentRequest) -> AcquisitionResult:
        """Run ``request``, claiming the setup for it with the ``execution`` scope.

        Raises:
            SessionClosedError: If the session is not open.
            SetupBusyError: If the setup stays claimed longer than the lock timeout.
            ExperimentTimeoutError: If the experiment takes longer than ``run_timeout_s``.

        """
        with self._run_lock:
            runner = self._require_runner()
            run_lease = None
            if self.lock_scope == "execution":
                run_lease = self._lease_factory()
                run_lease.acquire()
            return self._run_once(runner, request, run_lease)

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


def _nothing() -> None:
    """Nothing to notify: an abandoned connect is cleaned up by its helper thread."""
