"""Shared-cluster coordination: the cluster lease and the session lifecycle.

A Quantum Machines cluster is usually shared by several people and programs. QDash must not
close another user's quantum machine, must not grab controller ports someone else holds, and
must give up cleanly instead of waiting forever. Two pieces cover that:

- :class:`ClusterLease` is one exclusive claim on a cluster, a
  :class:`~qdash.plugin_sdk.ResourceLease` on the cluster key. It always takes an in-process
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

The unit of work is a :class:`QuaProgramRequest`: a task's own QUA program builder, the QuAM
qubit it drives, its sweep axes, and the result streams to fetch. The session and the runner
run any request the same way, without knowing which task made it, and return a
:class:`QuaProgramResult`. A :class:`QuaBatchRequest` runs several such requests as one
program that drives their qubits simultaneously, under one cluster claim, and returns one
result per request. Nothing here imports ``qm``; the runner is any :class:`ProgramRunner`.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Final, Protocol, Self

import numpy as np
from typing_extensions import override

from qdash.plugin_sdk import ResourceBusyError, ResourceLease

if TYPE_CHECKING:
    from pathlib import Path
    from types import TracebackType

    from qdash_qm.backend.config import LockScope

LOCK_NAMESPACE: Final = "qdash-qm"
"""Namespace of the cluster locks: their lock file prefix and their in-process scope."""
_SDK_PROCESS_HOLDER: Final = "another lease in this process"


class ClusterBusyError(ResourceBusyError):
    """The cluster stayed claimed by someone else for longer than the configured timeout."""

    def __init__(self, cluster_key: str, waited_s: float, *, holder: str | None, what: str) -> None:
        """Describe who held ``cluster_key`` and how long QDash waited for ``what``."""
        super().__init__(cluster_key, waited_s, holder=holder, what=what)
        held_by = "" if holder is None else f"; held by {holder}"
        self.args = (
            (
                f"Cluster {cluster_key} stayed busy for {waited_s:.1f} s while waiting for "
                f"{what}{held_by}"
            ),
        )
        self.cluster_key = cluster_key


class ClusterSessionClosedError(RuntimeError):
    """A program was submitted to a session that is not open."""


@dataclass(frozen=True)
class BuiltProgram:
    """A QUA program a task's builder made for one QuAM qubit.

    Attributes:
        program: The QUA program object.
        metadata: Facts the builder read from QuAM (frequencies) worth keeping with the data.

    """

    program: Any
    metadata: Mapping[str, Any] = field(default_factory=dict)


ProgramBuilder = Callable[[Any], BuiltProgram]
"""Builds a task's QUA program from the QuAM qubit object it drives.

It runs only on a real runner, so it may import ``qm.qua`` inside its body.
"""


def _frozen_array(values: object) -> np.ndarray:
    array = np.array(values)
    array.setflags(write=False)
    return array


@dataclass(frozen=True)
class QuaProgramRequest:
    """One native QUA program a task asks the backend to run.

    Attributes:
        name: The program's identifier, such as ``qm.qua.t1``; recorded with the raw data.
        qubit: The QuAM qubit the program drives.
        build: The task's builder; the runner calls it with ``machine.qubits[qubit]``.
        axes: Each sweep the program steps through, in physical units, one value per point
            of every result stream.
        parameters: Settings of the run (averages, waits), recorded with the result.
        streams: Names of the averaged result streams the program saves.

    """

    name: str
    qubit: str
    build: ProgramBuilder = field(compare=False)
    axes: Mapping[str, np.ndarray]
    parameters: Mapping[str, Any] = field(default_factory=dict)
    streams: tuple[str, ...] = ("I", "Q")

    def __post_init__(self) -> None:
        """Freeze the axes and check they describe one sweep of equal length.

        Raises:
            ValueError: If there is no axis, an axis is not one-dimensional, or two differ in
                length.

        """
        if not self.name or not self.qubit:
            raise ValueError("A QUA program request needs a name and a QuAM qubit")
        if not self.axes:
            raise ValueError(f"QUA program {self.name} declares no sweep axis")
        axes = {
            name: _frozen_array(np.asarray(values, dtype=np.float64))
            for name, values in self.axes.items()
        }
        shapes = {array.shape for array in axes.values()}
        if len(shapes) != 1 or len(next(iter(shapes))) != 1:
            raise ValueError(
                f"QUA program {self.name} needs one-dimensional sweep axes of one length, "
                f"got shapes {sorted(shapes)}"
            )
        object.__setattr__(self, "axes", MappingProxyType(axes))
        object.__setattr__(self, "parameters", MappingProxyType(dict(self.parameters)))

    @property
    def points(self) -> int:
        """The number of points of the sweep."""
        return next(iter(self.axes.values())).size


@dataclass(frozen=True)
class QuaProgramResult:
    """The averaged streams a QUA program returned, the boundary between running and analysis.

    Attributes:
        request: What ran.
        streams: Each fetched stream, one value per sweep point.
        metadata: The builder's metadata plus facts about the job (its id).

    """

    request: QuaProgramRequest
    streams: Mapping[str, np.ndarray]
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """Freeze the streams and check each matches the sweep.

        Raises:
            ValueError: If a requested stream is missing or its shape is not the sweep's.

        """
        streams: dict[str, np.ndarray] = {}
        for name in self.request.streams:
            if name not in self.streams:
                raise ValueError(f"QUA program {self.request.name} returned no {name!r} stream")
            array = _frozen_array(np.asarray(self.streams[name]))
            if array.shape != (self.request.points,):
                raise ValueError(
                    f"QUA program {self.request.name} stream {name!r} has shape {array.shape}, "
                    f"the sweep has {self.request.points} points"
                )
            streams[name] = array
        object.__setattr__(self, "streams", MappingProxyType(streams))
        object.__setattr__(self, "metadata", MappingProxyType(dict(self.metadata)))

    def iq(self, i_stream: str = "I", q_stream: str = "Q") -> np.ndarray:
        """Return the averaged demodulated signal ``I + 1j * Q`` per sweep point."""
        return np.asarray(self.streams[i_stream], dtype=np.float64) + 1j * np.asarray(
            self.streams[q_stream], dtype=np.float64
        )


BatchProgramBuilder = Callable[[Sequence[Any]], BuiltProgram]
"""Builds one QUA program that drives several QuAM qubits at once.

It receives the QuAM qubit objects in the order of the batch's requests and saves the
streams of request ``k`` as :func:`batch_stream_name` ``(stream, k)``. Its metadata maps each
QuAM qubit name to what the builder read for that qubit. Like a :data:`ProgramBuilder`, it
runs only on a real runner.
"""


def batch_stream_name(stream: str, index: int) -> str:
    """The name under which a batch program saves ``stream`` of its ``index``-th request."""
    return f"{stream}_{index}"


@dataclass(frozen=True)
class QuaBatchRequest:
    """One QUA program that measures the qubits of several requests simultaneously.

    Every request runs the same program over the same sweep; each keeps its own QuAM qubit
    and its own settings (such as a stored readout frequency), and gets a result of its own.

    Attributes:
        requests: The single-qubit requests the program serves, one per QuAM qubit.
        build: The task's builder of the combined program.

    """

    requests: tuple[QuaProgramRequest, ...]
    build: BatchProgramBuilder = field(compare=False)

    def __post_init__(self) -> None:
        """Check the requests can share one program.

        Raises:
            ValueError: If there is no request, a QuAM qubit repeats, or the requests differ
                in program, sweep, or streams.

        """
        requests = tuple(self.requests)
        if not requests:
            raise ValueError("A QUA batch request needs at least one request")
        qubits = [request.qubit for request in requests]
        if len(set(qubits)) != len(qubits):
            raise ValueError(f"A QUA batch drives each QuAM qubit once, got {qubits}")
        first = requests[0]
        for request in requests[1:]:
            if (
                request.name != first.name
                or request.streams != first.streams
                or request.axes.keys() != first.axes.keys()
                or not all(np.array_equal(request.axes[a], first.axes[a]) for a in first.axes)
            ):
                raise ValueError(
                    f"QUA batch {first.name} needs one program over one sweep; "
                    f"{request.qubit} runs {request.name} over another"
                )
        object.__setattr__(self, "requests", requests)

    @property
    def name(self) -> str:
        """The program every request runs."""
        return self.requests[0].name

    @property
    def qubits(self) -> tuple[str, ...]:
        """The QuAM qubits the program drives, in request order."""
        return tuple(request.qubit for request in self.requests)

    @property
    def streams(self) -> tuple[str, ...]:
        """Every stream the combined program saves, request by request."""
        return tuple(
            batch_stream_name(stream, index)
            for index, request in enumerate(self.requests)
            for stream in request.streams
        )

    def split(
        self, streams: Mapping[str, np.ndarray], metadata: Mapping[str, Any]
    ) -> tuple[QuaProgramResult, ...]:
        """Each request's result: its own streams, and the builder's metadata of its qubit
        with the job's (``metadata`` minus the per-qubit entries)."""
        shared = {key: value for key, value in metadata.items() if key not in self.qubits}
        results: list[QuaProgramResult] = []
        for index, request in enumerate(self.requests):
            own = metadata.get(request.qubit)
            results.append(
                QuaProgramResult(
                    request=request,
                    streams={s: streams[batch_stream_name(s, index)] for s in request.streams},
                    metadata={
                        **(own if isinstance(own, Mapping) else {}),
                        **shared,
                        "batch_qubits": list(self.qubits),
                    },
                )
            )
        return tuple(results)


class ProgramRunner(Protocol):
    """Runs QUA program requests on one cluster connection; the real one is in ``runtime.py``."""

    def run(self, request: QuaProgramRequest) -> QuaProgramResult:
        """Build, run, and fetch ``request``."""
        ...

    def run_batch(self, batch: QuaBatchRequest) -> tuple[QuaProgramResult, ...]:
        """Build, run, and fetch the one program of ``batch``; one result per request."""
        ...

    def version(self) -> str:
        """Describe the software stack behind the runner."""
        ...

    def close(self) -> None:
        """Release the cluster connection and any quantum machine the runner opened."""
        ...


def lock_file_path(lock_dir: str | Path, cluster_key: str) -> Path:
    """Return the lock file of ``cluster_key`` under ``lock_dir``."""
    return ResourceLease(cluster_key, lock_dir=lock_dir, namespace=LOCK_NAMESPACE).lock_file_path(
        cluster_key
    )


class ClusterLease(ResourceLease):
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
        super().__init__(
            cluster_key,
            timeout_s=timeout_s,
            poll_interval_s=poll_interval_s,
            lock_dir=lock_dir,
            namespace=LOCK_NAMESPACE,
            clock=clock,
            sleep=sleep,
        )
        self.cluster_key = cluster_key
        self.lock_path = None if lock_dir is None else self.lock_file_path(cluster_key)

    @override
    def acquire(self) -> None:
        """Claim the cluster, waiting at most ``timeout_s``.

        Raises:
            ClusterBusyError: If the cluster stays claimed for the whole timeout.
            RuntimeError: If this lease already holds the cluster.
            OSError: If the lock file cannot be created, is a symbolic link, not a regular
                file, or hard-linked, or cannot be locked for another reason.

        """
        try:
            super().acquire()
        except ResourceBusyError as e:
            if isinstance(e, ClusterBusyError):
                raise
            in_process = e.holder == _SDK_PROCESS_HOLDER
            raise ClusterBusyError(
                self.cluster_key,
                e.waited_s,
                holder="another QDash task in this process" if in_process else e.holder,
                what=(
                    "the cluster lock"
                    if in_process or self.lock_dir is None
                    else f"the lock file {self.lock_file_path(e.key)}"
                ),
            ) from e


class ClusterSession:
    """The lifecycle of one QDash connection to a shared cluster.

    ``open()`` builds the runner (and, with the ``session`` scope, claims the cluster);
    ``close()`` releases both; :meth:`run` submits one program. Programs from different
    threads on one session run one at a time, and ``close()`` waits for a running program to
    finish instead of tearing the connection down under it.
    """

    def __init__(
        self,
        *,
        cluster_key: str,
        runner_factory: Callable[[], ProgramRunner],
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
        self._runner: ProgramRunner | None = None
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

    def _require_runner(self) -> ProgramRunner:
        with self._state_lock:
            runner = self._runner
        if runner is None:
            raise ClusterSessionClosedError(f"The session on {self.cluster_key} is not open")
        return runner

    def run(self, request: QuaProgramRequest) -> QuaProgramResult:
        """Run ``request``, claiming the cluster for it with the ``execution`` scope.

        Raises:
            ClusterSessionClosedError: If the session is not open.
            ClusterBusyError: If the cluster stays claimed longer than the lock timeout.

        """
        with self._run_lock:
            runner = self._require_runner()
            if self.lock_scope == "session":
                return runner.run(request)
            with self._lease_factory():
                return runner.run(request)

    def run_batch(self, batch: QuaBatchRequest) -> tuple[QuaProgramResult, ...]:
        """Run ``batch``'s one program, claiming the cluster for it as :meth:`run` does.

        Raises:
            ClusterSessionClosedError: If the session is not open.
            ClusterBusyError: If the cluster stays claimed longer than the lock timeout.

        """
        with self._run_lock:
            runner = self._require_runner()
            if self.lock_scope == "session":
                return runner.run_batch(batch)
            with self._lease_factory():
                return runner.run_batch(batch)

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
