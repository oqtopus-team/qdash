"""Run V2 batches in Dask worker processes, one process per batch at a time.

The V2 driver (:class:`~qdash.workflow.engine.v2_bridge.V2ExecutionSession`) still
decides what runs and when; with a :class:`DaskBatchExecutor` it sends each admitted
batch to a worker process instead of a thread. What crosses the process boundary is plain
data: a :class:`DaskBatchRequest` (the batch, the database states it is bound to, the
session's fingerprint) and a :class:`DaskBatchOutcome` (each target's result, what the
writes asked and did, the calibration data collected). The worker builds its backend,
calibration state store, history and tasks itself, from the request's picklable
``worker_factory``, once per process.

A worker process keeps its backend session from one batch to the next while the
session's :class:`~qdash.workflow.engine.v2_bridge.SessionFingerprint` and epoch stay
the same and nothing failed on it, under the ``safe`` reuse policy; otherwise it sets
the session up again before measuring. So worker processes are reused for the whole run,
while every batch measures on a session set up for it.

Hardware safety across processes:

- Each batch claims an execution fence before it touches anything, so a replayed batch
  (a scheduler retry, a resubmission) fails before measuring: never twice.
- The worker reads the database states the batch is bound to, from the store every
  process shares, and measures nothing when one moved on: the driver reloads and
  re-admits it.
- A worker that dies, a batch that started twice, or a lost result comes back as an
  ambiguous outcome: the driver quarantines the batch's resources and never retries it.
"""

from __future__ import annotations

import atexit
import logging
import os
import threading
import time
import uuid
from dataclasses import dataclass, field
from functools import partial
from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from typing_extensions import override

from qdash.workflow.engine.execution.record import ExecutionRecord
from qdash.workflow.engine.execution_fence import (
    ExecutionCancelledError,
    ExecutionFence,
    HardwareTaskReplayError,
    cancel_execution,
    claim_execution_fence,
    execution_cancelled,
    execution_fence_dir,
    hold_execution_fence,
)
from qdash.workflow.engine.task.context import TaskRunContext
from qdash.workflow.engine.task.errors import ends_batch
from qdash.workflow.engine.task.types import TaskPersistenceError
from qdash.workflow.engine.v2_bridge import (
    StoreCalibrationDataProvider,
    call_invocation,
    plan_invocations,
    publication_drift,
    read_snapshot,
    remote_batch_guards,
    task_outputs,
)

if TYPE_CHECKING:
    from collections.abc import Generator, Iterable, Mapping

    from qdash.datamodel.task import CalibDataModel
    from qdash.plugin_sdk import BaseBackend, BaseTask, TaskResultProvider
    from qdash.repository.calibration_state import (
        CalibrationWriteResult,
        RevisionedCalibrationStateStore,
    )
    from qdash.workflow.engine.execution.state import ExecutionState
    from qdash.workflow.engine.task.results.history_recorder import TaskHistoryRecorder
    from qdash.workflow.engine.task.runner import BeforeRunStage
    from qdash.workflow.engine.task.types import TaskExecutionResult
    from qdash.workflow.engine.v2_bridge import SessionFingerprint, SessionReusePolicy
    from qdash.workflow.v2.model import ParamKey, TaskRun

__all__ = [
    "BatchStream",
    "DaskBatchExecutor",
    "DaskBatchOutcome",
    "DaskBatchRequest",
    "DaskOpOutcome",
    "HardwareTaskReplayError",
    "PlannedOp",
    "UnclosedSessionError",
    "WorkerFactory",
    "WorkerResources",
    "claim_execution_fence",
    "execute_dask_batch",
    "execution_fence_dir",
]

_States = tuple[tuple["ParamKey", tuple[bool, int]], ...]
_FENCE_POLL_S = 0.05
"""How often a driver looks whether a lost batch's worker still runs it."""

logger = logging.getLogger(__name__)


# --- What crosses the process boundary -------------------------------------------


@dataclass(frozen=True)
class WorkerResources:
    """What a worker process measures and records with, built there once."""

    backend: BaseBackend
    state_store: RevisionedCalibrationStateStore
    history: TaskHistoryRecorder
    task_registry: Mapping[str, type[BaseTask]]
    task_result_provider: TaskResultProvider | None = None


class WorkerFactory(Protocol):
    """Builds a worker process's :class:`WorkerResources`. It must pickle, and equal
    factories must hash alike: a process builds once per factory (a frozen dataclass of
    the settings it needs does both)."""

    def __call__(self) -> WorkerResources: ...

    @override
    def __hash__(self) -> int: ...


def _plain(value: Any) -> Any:
    """``value`` with every mapping a dict, so it pickles (a frozen op's mappings do not)."""
    if isinstance(value, dict) or type(value).__name__ == "mappingproxy":
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return tuple(_plain(item) for item in value)
    if isinstance(value, list):
        return [_plain(item) for item in value]
    return value


@dataclass(frozen=True)
class PlannedOp:
    """What one op of a batch was planned to publish, as a worker process checks it, and
    the planned call (``step_id``, ``call_id``) its task result records."""

    op_id: str
    sites: tuple[str, ...]
    update_params: bool
    writes: frozenset[ParamKey] = frozenset()
    output_writes: tuple[tuple[str, tuple[ParamKey, ...]], ...] = ()
    step_id: str = ""
    call_id: str = ""

    @classmethod
    def of(cls, op: TaskRun) -> PlannedOp:
        return cls(
            op.op_id,
            op.sites,
            op.update_params,
            op.writes,
            op.output_writes,
            step_id=op.step_id,
            call_id=op.call_id,
        )


@dataclass(frozen=True)
class DaskBatchRequest:
    """One batch, as a worker process runs it.

    ``expected`` and ``expected_hw`` are the ``(present, revision)`` database states the
    batch is bound to and the session was set up with; ``session_id``, ``fingerprint`` and
    ``session_epoch`` decide whether the worker's session may be reused under
    ``session_reuse``; ``deadline`` is the wall-clock time it must not start measuring at
    or after (``None``: none). ``execution_state`` is the run's execution, without the
    calibration data collected so far. ``planned`` is what each op was planned to publish:
    the worker refuses to measure or write when its task would publish elsewhere.
    ``plan_digest`` is the version of the plan the batch belongs to, recorded with each
    op's planned call on its task result.
    """

    batch_id: str
    mode: str
    task_name: str
    sites: tuple[str, ...]
    op_ids: tuple[str, ...]
    task_params: Mapping[str, Any]
    update_params: bool
    fingerprint: SessionFingerprint
    session_id: str
    session_epoch: int
    session_reuse: SessionReusePolicy
    fence_path: str
    expected: _States
    expected_hw: _States
    execution_id: str
    username: str
    chip_id: str
    project_id: str | None
    calib_dir: str
    upstream_task_ids: Mapping[str, str]
    execution_state: ExecutionState
    worker_factory: WorkerFactory
    deadline: float | None = None
    planned: tuple[PlannedOp, ...] = ()
    plan_digest: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "task_params", _plain(self.task_params))
        object.__setattr__(self, "upstream_task_ids", dict(self.upstream_task_ids))


@dataclass(frozen=True)
class DaskOpOutcome:
    """One target's V1 result: whether it succeeded, what its write stored, and the output
    parameters V1 recorded on its task result."""

    site: str
    success: bool
    message: str = ""
    task_id: str = ""
    published: bool = False
    calibration_write: CalibrationWriteResult | None = None
    output_parameters: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class DaskBatchOutcome:
    """What one batch did in its worker process.

    ``stale`` / ``hw_stale``: the database moved past what it was bound to, and nothing
    was measured. ``expired``: a bound input would have expired before its acquisition
    ended, and nothing was measured. ``ambiguous``: the device state is unknown (the
    worker died, the batch had started before, the error says so). ``lost``: the outcome
    itself never came back (the worker died, the future was cancelled), so what the batch
    measured or wrote is unknown. ``attempted`` and ``applied`` are, per target, the writes
    it asked for (with the task ID each value carries) and the ones the database
    acknowledged.
    """

    batch_id: str
    worker_pid: int
    ops: tuple[DaskOpOutcome, ...] = ()
    attempted: Mapping[str, Mapping[str, str | None]] = field(default_factory=dict)
    applied: Mapping[str, CalibrationWriteResult] = field(default_factory=dict)
    calib_data: CalibDataModel | None = None
    error_type: str | None = None
    error_message: str = ""
    ambiguous: bool = False
    stale: bool = False
    hw_stale: bool = False
    expired: bool = False
    started_hardware: bool = False
    session_recreated: bool = False
    lost: bool = False
    recorded_task_ids: Mapping[str, str] = field(default_factory=dict)
    """The task ID of each target whose task started, as V1 recorded it: a run that raised
    (a rejected result, say) has no op outcome to carry one."""


# --- In the worker process ---------------------------------------------------------


@dataclass
class _WorkerSession:
    """A worker process's resources and the backend session it holds, set up for one
    driver session's ``session_id``, ``epoch`` and ``fingerprint``."""

    resources: WorkerResources
    connected: bool = False
    session_id: str | None = None
    fingerprint: SessionFingerprint | None = None
    epoch: int = -1
    spoiled: bool = False


_sessions: dict[WorkerFactory, _WorkerSession] = {}
_unclosed: list[_WorkerSession] = []
"""Sessions of this process whose backend failed to close: they may still hold the
hardware, so no session opens here until each one closed (or the process is replaced)."""
_sessions_lock = threading.Lock()
_teardown_registered = False


class UnclosedSessionError(RuntimeError):
    """An earlier backend session of this worker process did not close: it may still hold
    the hardware, so this process opens no session and measures nothing until it closed."""


def _close_sessions() -> None:
    """Close every backend session this process holds (when it exits)."""
    with _sessions_lock:
        held = list(_sessions.values())
        unclosed = list(_unclosed)
        _sessions.clear()
        _unclosed.clear()
    for worker in held + unclosed:
        # An unclosed session failed to close once: it is closed again whatever its flag.
        if worker.connected or worker in unclosed:
            worker.connected = False
            try:
                worker.resources.backend.disconnect()
            except Exception:
                logger.exception("A worker's backend session did not close")


def _worker_session(factory: WorkerFactory) -> _WorkerSession:
    global _teardown_registered
    with _sessions_lock:
        found = _sessions.get(factory)
        if found is None:
            found = _sessions[factory] = _WorkerSession(factory())
        if not _teardown_registered:
            atexit.register(_close_sessions)
            _teardown_registered = True
        return found


def _set_up(worker: _WorkerSession, request: DaskBatchRequest) -> bool:
    """Make the worker's backend session fit ``request``; whether it was set up again.

    It is reused only under ``safe``, for the same driver session, epoch and fingerprint,
    and when nothing failed on it. Otherwise it is closed and opened again; until that
    succeeded the worker is out of the cache, so a backend that failed to close or open is
    never used again: the next batch builds the worker's resources anew.

    A process holds one hardware session at a time: before it opens this one, the session
    of every other worker factory it built (one for settings since changed, a ConfigureAll
    that selected another layout, say) and its own old one are closed, so an old and a new
    backend are never connected at once. A session that fails to close stays held as
    unclosed: this batch and every later one in the process try to close it again first,
    and open nothing and measure nothing while it does not (see
    :class:`UnclosedSessionError`).
    """
    if (
        request.session_reuse == "safe"
        and worker.connected
        and not worker.spoiled
        and worker.session_id == request.session_id
        and worker.fingerprint == request.fingerprint
        and worker.epoch == request.session_epoch
    ):
        return False
    with _sessions_lock:
        if _sessions.get(request.worker_factory) is worker:
            del _sessions[request.worker_factory]
        # Out of the cache until closed: a session that fails to close stays unclosed.
        _unclosed.extend(found for found in _sessions.values() if found.connected)
        _sessions.clear()
        if worker.connected and worker not in _unclosed:
            _unclosed.append(worker)
    _close_unclosed()
    backend = worker.resources.backend
    backend.connect()
    worker.connected, worker.spoiled = True, False
    worker.session_id, worker.fingerprint = request.session_id, request.fingerprint
    worker.epoch = request.session_epoch
    with _sessions_lock:
        _sessions.setdefault(request.worker_factory, worker)
    return True


def _close_unclosed() -> None:
    """Close every unclosed session of this process, keeping each that fails to close.

    Raises:
        UnclosedSessionError: Some session still did not close.
    """
    with _sessions_lock:
        pending = list(_unclosed)
    failures: list[Exception] = []
    for held in pending:
        try:
            held.resources.backend.disconnect()
        except Exception as err:
            logger.exception("A worker's earlier backend session did not close")
            failures.append(err)
            continue
        held.connected = False
        with _sessions_lock:
            _unclosed.remove(held)
    if failures:
        msg = (
            f"{len(failures)} earlier backend session(s) of this worker process did not "
            f"close ({type(failures[0]).__name__}: {failures[0]}); no session opens and "
            "nothing is measured in this process until they close or it is replaced"
        )
        raise UnclosedSessionError(msg) from failures[0]


@dataclass
class _Progress:
    started_hardware: bool = False
    expired: bool = False


def _drift(request: DaskBatchRequest, resources: WorkerResources) -> str:
    """Why the batch would publish elsewhere than it was planned to here, or ``""``."""
    task_cls = resources.task_registry.get(request.task_name)
    if task_cls is None:
        return f"task {request.task_name!r} is not registered in this worker process"
    planned = {op.sites[0] for op in request.planned}
    unplanned = [site for site in request.sites if site not in planned]
    if unplanned:
        return f"nothing was planned for {unplanned}"
    return next((d for op in request.planned if (d := publication_drift(op, task_cls))), "")


def _not_run(request: DaskBatchRequest, pid: int, error: Exception) -> DaskBatchOutcome:
    """The outcome of a batch that failed before it touched the hardware."""
    return DaskBatchOutcome(
        request.batch_id, pid, error_type=type(error).__name__, error_message=str(error)
    )


def execute_dask_batch(request: DaskBatchRequest) -> DaskBatchOutcome:
    """Run ``request``'s batch in this worker process (see the module docstring).

    Its fence is claimed first, so a second start of it measures nothing. Before it
    measures, the database states it is bound to are checked, its session is set up as its
    fingerprint needs, and those states are checked again (the setup may have taken a
    while); its task must still publish as planned, and it must not have been cancelled.
    It writes only while it is not cancelled (unless it already began writing), and only
    what was planned. A failure before the hardware comes back as such, never ambiguous;
    a failed or ambiguous batch spoils the worker's session.
    """
    pid = os.getpid()
    try:
        # Held until the batch ends here, or this process dies: its driver watches it.
        with hold_execution_fence(request.fence_path):
            return _execute_held(request, pid)
    except ExecutionCancelledError as err:
        return _not_run(request, pid, err)
    except HardwareTaskReplayError as err:
        return DaskBatchOutcome(
            request.batch_id, pid, error_type=type(err).__name__, error_message=str(err),
            ambiguous=True,
        )  # fmt: skip


def _execute_held(request: DaskBatchRequest, pid: int) -> DaskBatchOutcome:
    try:
        prepared = _prepare(request, pid)
    except Exception as err:
        return _not_run(request, pid, err)
    if isinstance(prepared, DaskBatchOutcome):
        return prepared
    worker, snapshot, recreated = prepared
    return _measure(request, pid, worker, snapshot, recreated)


def _check_plan(request: DaskBatchRequest) -> None:
    """Refuse a request whose plan is not the batch's: one planned op per target, with the
    target's op ID and site, publishing as the request says.

    Raises:
        ValueError: The plan does not match the batch.
    """
    planned, sites, op_ids = request.planned, request.sites, request.op_ids
    if not len(planned) == len(sites) == len(op_ids):
        msg = f"batch {request.batch_id}: {len(planned)} planned ops for {len(sites)} targets"
        raise ValueError(msg)
    for op, site, op_id in zip(planned, sites, op_ids, strict=True):
        if op.op_id != op_id or op.sites != (site,) or op.update_params != request.update_params:
            msg = f"batch {request.batch_id}: {op.op_id} is not planned as {op_id} on {site}"
            raise ValueError(msg)


def _prepare(
    request: DaskBatchRequest, pid: int
) -> DaskBatchOutcome | tuple[_WorkerSession, Mapping[str, Any], bool]:
    """Everything before the hardware: the worker, its session, and the states checked;
    or the outcome of a batch that must not measure."""
    _check_plan(request)
    worker = _worker_session(request.worker_factory)
    resources = worker.resources
    if execution_cancelled(request.fence_path):
        return _not_run(request, pid, RuntimeError("run cancelled"))
    drift = _drift(request, resources)
    if drift:
        return _not_run(request, pid, RuntimeError(f"not measured: {drift}"))
    store, project_id, chip_id = resources.state_store, request.project_id, request.chip_id
    if read_snapshot(store, project_id, chip_id, request.expected_hw) is None:
        return DaskBatchOutcome(request.batch_id, pid, hw_stale=True)
    if read_snapshot(store, project_id, chip_id, request.expected) is None:
        return DaskBatchOutcome(request.batch_id, pid, stale=True)
    try:
        recreated = _set_up(worker, request)
    except Exception:
        worker.connected = False
        raise
    # Setting the session up may have taken a while: the states must still hold.
    if read_snapshot(store, project_id, chip_id, request.expected_hw) is None:
        return DaskBatchOutcome(request.batch_id, pid, hw_stale=True, session_recreated=recreated)
    snapshot = read_snapshot(store, project_id, chip_id, request.expected)
    if snapshot is None:
        return DaskBatchOutcome(request.batch_id, pid, stale=True, session_recreated=recreated)
    return worker, snapshot, recreated


def _measure(
    request: DaskBatchRequest,
    pid: int,
    worker: _WorkerSession,
    snapshot: Mapping[str, Any],
    recreated: bool,
) -> DaskBatchOutcome:
    """Run the prepared batch on V1's task runner and report what it did."""
    resources = worker.resources
    progress = _Progress()

    def verify() -> None:
        drift = _drift(request, resources)
        if drift:
            raise RuntimeError(f"not written: {drift}")

    store, history, writes = remote_batch_guards(
        resources.state_store, resources.history, fence_path=request.fence_path, verify=verify
    )

    def before_run(stage: BeforeRunStage) -> None:
        if execution_cancelled(request.fence_path):
            raise RuntimeError("run cancelled")
        if request.deadline is not None and time.time() >= request.deadline:
            progress.expired = True
            raise RuntimeError("inputs expired before measurement")
        drift = _drift(request, resources)
        if drift:
            raise RuntimeError(f"not measured: {drift}")
        if stage == "measure":
            progress.started_hardware = True

    context = TaskRunContext(
        username=request.username,
        execution_id=request.execution_id,
        qids=list(request.sites),
        calib_dir=request.calib_dir,
        history_recorder=history,
        update_calibration_parameters=request.update_params,
        calibration_state=store,
        before_run=before_run,
    )
    context.set_upstream_task_ids_by_qid(dict(request.upstream_task_ids))
    task_cls = resources.task_registry[request.task_name]
    plan_invocations(
        context,
        task_cls,
        {
            op.sites[0]: call_invocation(
                op.step_id,
                op.call_id,
                request.plan_digest,
                request.task_params,
                request.update_params,
            )
            for op in request.planned
        },
    )
    record = ExecutionRecord(request.execution_state, None, qids=list(request.sites))
    provider = StoreCalibrationDataProvider(
        resources.state_store, request.project_id, request.chip_id, resources.task_result_provider
    )
    results, error = _run(request, resources, context, record, provider, snapshot)
    ambiguous = error is not None and ends_batch(error)
    failed = error is not None or any(not result.success for result in results.values())
    if ambiguous or (failed and progress.started_hardware):
        worker.spoiled = True
    if progress.expired:
        return DaskBatchOutcome(request.batch_id, pid, expired=True, session_recreated=recreated)
    outputs = task_outputs(context, task_cls, request.sites)
    return DaskBatchOutcome(
        batch_id=request.batch_id,
        worker_pid=pid,
        ops=tuple(
            DaskOpOutcome(
                site=site,
                success=result.success,
                message=result.message,
                # A failed run's ID, which its result may not carry, as V1 recorded it.
                task_id=result.task_id or outputs.get(site, ("", {}))[0],
                published=result.published,
                calibration_write=result.calibration_write,
                output_parameters=outputs.get(site, ("", {}))[1],
            )
            for site, result in results.items()
        ),
        recorded_task_ids={site: found[0] for site, found in outputs.items()},
        attempted={site: dict(names) for site, names in writes.attempted.items()},
        applied=dict(writes.applied),
        calib_data=context.state.calib_data,
        error_type=type(error).__name__ if error is not None else None,
        error_message=str(error) if error is not None else "",
        ambiguous=ambiguous,
        started_hardware=progress.started_hardware,
        session_recreated=recreated,
    )


def _run(
    request: DaskBatchRequest,
    resources: WorkerResources,
    context: TaskRunContext,
    record: ExecutionRecord,
    provider: StoreCalibrationDataProvider,
    snapshot: Mapping[str, Any],
) -> tuple[dict[str, TaskExecutionResult], Exception | None]:
    """Run the batch on V1's task runner, with the backend reading the pinned snapshot."""
    backend, runner = resources.backend, context.runner
    previous = backend._calibration_data_provider
    backend.bind_calibration_data_provider(provider)
    try:
        task = resources.task_registry[request.task_name](params=dict(request.task_params))
        with provider.pinned(dict(snapshot)):
            if len(request.sites) == 1:
                site = request.sites[0]
                _, result = runner.execute(task, backend, site, record)
                return {site: result}, None
            _, found = runner.execute_batch(task, backend, list(request.sites), record)
            return dict(found), None
    except TaskPersistenceError as err:
        # Targets the batch completed before the failure keep their results.
        return dict(err.results), err
    except Exception as err:
        return {}, err
    finally:
        if previous is not None:
            backend.bind_calibration_data_provider(previous)
        else:
            backend._calibration_data_provider = None


# --- In the driver's process ---------------------------------------------------------


class DaskBatchExecutor:
    """Sends batches to the worker processes of a Dask ``client`` and gets back their
    outcomes, as each one completes.

    Every batch is submitted with ``pure=False``, so Dask never serves a cached result for
    a measurement; the client's cluster must allow no task failures (as
    :func:`~qdash.workflow.service._internal.execution.dask_runner.dask_client` sets it up),
    so a batch whose worker died is never run again. Fences live in ``fence_dir``, a
    directory every worker process of the host can reach.
    """

    def __init__(self, client: Any, worker_factory: WorkerFactory, fence_dir: str) -> None:
        self.client = client
        self._worker_factory = worker_factory
        self.fence_dir = fence_dir
        self._fences: dict[str, ExecutionFence] = {}
        self._fences_lock = threading.Lock()
        self._in_flight: set[str] = set()
        """Fences of batches sent and not yet settled: their outcome closes them."""
        self._made: set[str] = set()
        """Every fence this executor made, held or released."""
        self._closed = False

    @property
    def worker_factory(self) -> WorkerFactory:
        return self._worker_factory

    def fence_path(self) -> str:
        """A new fence, held by this executor until its batch's outcome is known.

        Raises:
            RuntimeError: The executor is closed.
        """
        with self._fences_lock:
            if self._closed:
                raise RuntimeError("this batch executor is closed")
            fence = ExecutionFence(str(Path(self.fence_dir) / f"batch-{uuid.uuid4().hex}"))
            self._fences[fence.path] = fence
            self._made.add(fence.path)
        return fence.path

    def release(self, fence_path: str) -> None:
        """Close the fence of ``fence_path``: its batch's outcome needs no more watching."""
        with self._fences_lock:
            fence = self._fences.pop(fence_path, None)
            self._in_flight.discard(fence_path)
        if fence is not None:
            fence.close()

    def close(self) -> None:
        """Take no more batches, and close the fences of batches never sent. A batch sent
        and not yet settled keeps its fence: its outcome closes it once its worker no
        longer runs it, so it is watched to the end however early this is called."""
        with self._fences_lock:
            self._closed = True
            idle = [path for path in self._fences if path not in self._in_flight]
            fences = [self._fences.pop(path) for path in idle]
        for fence in fences:
            fence.close()

    def __enter__(self) -> DaskBatchExecutor:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def submit(self, request: DaskBatchRequest, *, workers: Iterable[str] | None = None) -> Any:
        """Start ``request`` on a worker process (one of ``workers``, when given).

        Its fence counts as sent from before it is sent, so a :meth:`close` meanwhile never
        closes it; a batch that returns its outcome releases its fence by itself, whether
        or not anyone asks :meth:`outcome` for it.

        Raises:
            RuntimeError: The executor is closed (the request is never sent).
            HardwareTaskReplayError: The request's batch is in flight already.
        """
        path = request.fence_path
        with self._fences_lock:
            if self._closed:
                raise RuntimeError("this batch executor is closed")
            if path in self._in_flight:
                # Refused before anything else: the fence belongs to the batch already sent.
                msg = f"batch fence {path!r} is already in flight"
                raise HardwareTaskReplayError(msg)
            if path in self._fences:
                self._in_flight.add(path)
        try:
            options: dict[str, Any] = {"pure": False}
            if workers is not None:
                options.update(workers=list(workers), allow_other_workers=False)
            future = self.client.submit(execute_dask_batch, request, **options)
        except BaseException:
            # Never sent (it did not pickle, say): it must never start, and needs no fence.
            self.revoke(path)
            self.release(path)
            raise
        future.add_done_callback(partial(self._finished, path))
        return future

    def _finished(self, fence_path: str, future: Any) -> None:
        """Release a batch's fence once its worker returned its outcome: it ended there.
        A batch that ended otherwise (cancelled, lost, its worker dead) keeps its fence
        until :meth:`outcome` saw its worker no longer run it."""
        if future.status == "finished":
            self.release(fence_path)

    def outcome(self, request: DaskBatchRequest, future: Any) -> DaskBatchOutcome:
        """``future``'s outcome, once it completed: a worker that died, a cancelled batch,
        an answer for another batch, or any other failure to deliver one is a lost,
        ambiguous outcome, never retried. A lost batch that never started is revoked, so it
        never will; one that started is reported only once its worker no longer runs it
        (it ended there, or died), whatever became of the Dask client."""
        try:
            try:
                found = future.result()
            except (KeyboardInterrupt, SystemExit):
                raise
            except BaseException as err:
                return self._settled_loss(request, err)
            if not isinstance(found, DaskBatchOutcome):
                return self._settled_loss(request, TypeError(f"the batch returned {found!r}"))
            if found.batch_id != request.batch_id:
                error = ValueError(f"the outcome is batch {found.batch_id}'s")
                return self._settled_loss(request, error)
            return found
        finally:
            self.release(request.fence_path)

    def _settled_loss(self, request: DaskBatchRequest, error: BaseException) -> DaskBatchOutcome:
        """The outcome of a batch whose own never came back, once nothing runs it."""
        path = request.fence_path
        with self._fences_lock:
            held = path in self._fences
        if held:
            try:
                kept = self.revoke(path)
            except Exception:
                # Whether it started is unknown: watched below, through the fence still held
                # open (locks work on a fence whose directory can no longer be written).
                logger.exception("Batch %s was not revoked", request.batch_id)
                kept = False
            if kept:
                # It never started, and never will: nothing was measured or written.
                return DaskBatchOutcome(
                    request.batch_id, -1, error_type=type(error).__name__,
                    error_message=str(error),
                )  # fmt: skip
            while self._running(path):
                time.sleep(_FENCE_POLL_S)
        return _lost(request, error)

    def _running(self, fence_path: str) -> bool:
        """Whether a worker runs the batch of ``fence_path`` now. A released fence's batch
        ended: its worker returned its outcome, or one before saw it no longer run."""
        with self._fences_lock:
            fence = self._fences.get(fence_path)
            return fence is not None and fence.running()

    def execute(
        self, request: DaskBatchRequest, *, workers: Iterable[str] | None = None
    ) -> DaskBatchOutcome:
        """Run ``request`` on a worker process and wait for its outcome; one that could not
        be sent comes back as a failure before the hardware."""
        try:
            future = self.submit(request, workers=workers)
        except Exception as err:
            return DaskBatchOutcome(
                request.batch_id, -1, error_type=type(err).__name__, error_message=str(err)
            )
        return self.outcome(request, future)

    def stream(self, requests: Iterable[DaskBatchRequest]) -> BatchStream:
        """Run ``requests`` at once, yielding each outcome as soon as its batch completed.

        Leaving early (an error while submitting, an exception, ``close()``) revokes every
        batch not yet reported: one that has not started never will, and one that started
        is cancelled (see :meth:`revoke`). A caller that may stop before the last outcome
        must use the stream as a context manager (``with executor.stream(...) as
        outcomes:``), so leaving the block revokes the rest, ``break`` included.
        """
        return BatchStream(self._stream(requests))

    def _stream(self, requests: Iterable[DaskBatchRequest]) -> Generator[DaskBatchOutcome]:
        pending: dict[Any, DaskBatchRequest] = {}
        try:
            for request in requests:
                pending[self.submit(request)] = request
            # The client's own loop: it is no default client (set_as_default=False).
            completed = import_module("distributed").as_completed(
                list(pending), loop=self.client.loop
            )
            for future in completed:
                request = pending.pop(future)
                yield self.outcome(request, future)
        finally:
            for future, request in pending.items():
                if self.revoke(request.fence_path):
                    future.cancel()
                self.release(request.fence_path)

    def revoke(self, fence_path: str) -> bool:
        """Keep the batch of ``fence_path`` from ever starting: ``True`` when it had not
        started (a worker that takes it now refuses it). One that already started is
        cancelled instead (``False``): it measures nothing more, and writes only what it
        already began writing.

        It runs under the registry lock, so a batch whose outcome releases its fence
        meanwhile never closes it under the revocation: a fence released already belongs to
        a batch that ended, which is cancelled (in case) and reported started."""
        with self._fences_lock:
            fence = self._fences.get(fence_path)
            if fence is not None:
                kept = fence.revoke()
                if kept:
                    # It never starts: nothing is left to watch.
                    del self._fences[fence_path]
                    self._in_flight.discard(fence_path)
                    fence.close()
                return kept
            released = fence_path in self._made
        if released:
            cancel_execution(fence_path)
            return False
        # A fence this executor never made (made elsewhere): claim it, else cancel it.
        try:
            claim_execution_fence(fence_path)
        except HardwareTaskReplayError:
            cancel_execution(fence_path)
            return False
        return True


class BatchStream:
    """The outcomes of :meth:`DaskBatchExecutor.stream`, as their batches complete.

    An iterator that is also a context manager: leaving the ``with`` block, or
    :meth:`close`, revokes every batch not reported yet.
    """

    def __init__(self, outcomes: Generator[DaskBatchOutcome]) -> None:
        self._outcomes = outcomes

    def __iter__(self) -> BatchStream:
        return self

    def __next__(self) -> DaskBatchOutcome:
        return next(self._outcomes)

    def close(self) -> None:
        self._outcomes.close()

    def __enter__(self) -> BatchStream:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()


def _lost(request: DaskBatchRequest, error: BaseException) -> DaskBatchOutcome:
    """The outcome of a batch whose own outcome never came back: it may have measured
    before it was lost, so its device state is unknown."""
    return DaskBatchOutcome(
        request.batch_id, -1, error_type=type(error).__name__, error_message=str(error),
        ambiguous=True, started_hardware=True, lost=True,
    )  # fmt: skip
