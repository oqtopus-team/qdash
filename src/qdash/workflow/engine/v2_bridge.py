"""Run Workflow Core V2 plans on QDash's V1 execution and persistence stack.

The V2 core (:mod:`qdash.workflow.v2`) only schedules: its :class:`~qdash.workflow.v2.Engine`
decides which ops may run together now (dependencies, parameter versions, TTLs, resources,
crosstalk) from a lightweight in-memory :class:`~qdash.workflow.v2.ParamStore`. It neither
executes tasks nor stores anything.

:class:`V2ExecutionSession` drives it. It asks the engine for up to ``max_workers``
non-conflicting batches, runs each on V1's ``TaskRunner`` (``execute`` for one op,
``execute_batch`` for a fused one), and reports each outcome back to the engine. Every result
is therefore resolved, validated, saved, exported, and recorded exactly as a V1 run does it:
parameter resolution, ``CalibrationStateStore`` writes, task history and provenance, native
export records, and calibration notes all come from V1, unchanged.

The scheduler's store is a cache of the calibration database: before each run, and after
each batch, the session compares every parameter's ``data_revisions`` entry with the one it
last saw and reloads any a V1 run, a manual edit, or another workflow changed or deleted, so
dependent values are invalidated. :class:`SessionFreshness` decides when the backend's
session must be recreated between batches.
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from collections import deque
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Final, Literal, Protocol

from pydantic import BaseModel
from typing_extensions import override

from qdash.datamodel.task import CalibDataModel, TaskStatusModel
from qdash.datamodel.task_invocation import TaskInvocation
from qdash.plugin_sdk import TaskResultProvider, TaskTypes
from qdash.repository.calibration_state import BulkRevisionReader, CalibrationTarget
from qdash.workflow.calibtasks import backend_tasks
from qdash.workflow.engine.execution.record import ExecutionRecord
from qdash.workflow.engine.execution_fence import cancel_execution, execution_cancelled
from qdash.workflow.engine.task.context import TaskRunContext
from qdash.workflow.engine.task.errors import ends_batch
from qdash.workflow.engine.task.results.history_recorder import TaskHistoryRecorder
from qdash.workflow.engine.task.types import TaskExecutionResult, TaskPersistenceError
from qdash.workflow.engine.task_parameters import INPUT, RUN, UPDATE_CALIBRATION_PARAMETERS
from qdash.workflow.engine.worker_pool import WorkerPool
from qdash.workflow.v2 import (
    BatchPolicy,
    Engine,
    HardwareProfile,
    ParamStore,
    TargetId,
    device_from_backend,
)
from qdash.workflow.v2.adapter import output_refs
from qdash.workflow.v2.engine import UNSUCCESSFUL, OpOutcome
from qdash.workflow.v2.model import NativeBatchProfile, check_limit, content_key, thaw_value
from qdash.workflow.v2.plan import resolve_param

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterable, Mapping, Sequence
    from concurrent.futures import Executor, Future

    from qdash.datamodel.execution import ExecutionModel
    from qdash.datamodel.task import BaseTaskResultModel, NativeExportRecord
    from qdash.plugin_sdk import BaseBackend, BaseTask, TaskProgress
    from qdash.plugin_sdk.backend import TaskResultParameters
    from qdash.repository.calibration_state import (
        CalibrationWriteOptions,
        CalibrationWriteResult,
        RevisionedCalibrationStateStore,
    )
    from qdash.workflow.engine.task.runner import BeforeRunStage
    from qdash.workflow.engine.v2_dask import DaskBatchOutcome, DaskBatchRequest, WorkerFactory
    from qdash.workflow.v2 import (
        CalibrationPlan,
        CrosstalkRule,
        Device,
        Policy,
        TaskRun,
    )
    from qdash.workflow.v2.model import Batch, ParamKey

__all__ = [
    "QUARANTINE_NOTE_KEY",
    "HistoryTaskResultProvider",
    "SessionFingerprint",
    "SessionFreshness",
    "SessionReusePolicy",
    "StoreCalibrationDataProvider",
    "TaskResultProvider",
    "UnconfirmedWorkerError",
    "V2ExecutionSession",
    "V2OpResult",
    "V2RunSummary",
    "call_invocation",
    "plan_invocations",
    "task_outputs",
    "validate_plan",
]

logger = logging.getLogger(__name__)

QUARANTINE_NOTE_KEY: Final = "v2_quarantine"
"""Execution note key under which the quarantine events of V2 runs are listed."""
INTERRUPTED_WORKER_REASON: Final = (
    "interrupted while running: the run stopped before its worker was seen to end"
)
"""Why a batch still running in a worker process when its run was interrupted is held."""
MAX_UNVERIFIED_TASKS_PER_KEY: Final = 64
"""How many writes that did not succeed are remembered per parameter (the oldest go)."""

SessionReusePolicy = Literal["none", "safe"]
"""``none`` recreates the backend session between batches; ``safe`` reuses it while its
freshness invariants hold (see :class:`SessionFreshness`)."""

_UNBOUND: Final = object()


def _parts(item: object) -> tuple[Any, Any, str | None]:
    """A stored or reported parameter's ``(value, unit, task_id)``: a legacy entry may be a
    bare value, with no unit and no task ID."""
    if isinstance(item, BaseModel):
        item = item.model_dump()
    if not isinstance(item, dict):
        return item, None, None
    task_id = item.get("task_id")
    if not (isinstance(task_id, str) and task_id):
        task_id = None
    return item.get("value"), item.get("unit"), task_id


# --- What tasks read ---------------------------------------------------------------


class StoredTaskResult(Protocol):
    """The fields of a stored task result a provenance lookup reads."""

    @property
    def input_parameters(self) -> Mapping[str, Any]: ...

    @property
    def run_parameters(self) -> Mapping[str, Any]: ...


class TaskResultLookup(Protocol):
    """Finds one stored task result, as ``MongoTaskResultHistoryRepository`` does."""

    def find_by_task_id(self, *, project_id: str, task_id: str) -> StoredTaskResult | None: ...


@dataclass(frozen=True)
class HistoryTaskResultProvider:
    """Recorded input and run parameters of a project's task results, by task ID."""

    lookup: TaskResultLookup
    project_id: str

    def get_task_result_parameters(self, task_id: str) -> TaskResultParameters | None:
        found = self.lookup.find_by_task_id(project_id=self.project_id, task_id=task_id)
        if found is None:
            return None

        def plain(items: Mapping[str, Any]) -> dict[str, Any]:
            return {
                name: item.model_dump() if isinstance(item, BaseModel) else deepcopy(item)
                for name, item in items.items()
            }

        return {
            "input_parameters": plain(found.input_parameters),
            "run_parameters": plain(found.run_parameters),
        }


_Snapshot = dict[str, tuple[dict[str, Any], frozenset[str]]]
"""Per site, what the database held for some parameter names (absent ones left out)."""


class _Pins(threading.local):
    def __init__(self) -> None:
        self.snapshot: _Snapshot = {}


@dataclass(frozen=True)
class StoreCalibrationDataProvider:
    """The backend's calibration data provider, read from the calibration state store the
    run writes to, so tasks resolve their inputs from the same authority V1 uses.

    An execution without a project reads nothing. A thread that :meth:`pinned` a snapshot
    reads the snapshot's parameters from it, and only the others from the store.
    """

    state_store: RevisionedCalibrationStateStore
    project_id: str | None
    chip_id: str
    task_results: TaskResultProvider | None = None
    _pins: _Pins = field(default_factory=_Pins, init=False, repr=False, compare=False)

    @contextmanager
    def pinned(self, snapshot: _Snapshot) -> Generator[None]:
        """Serve ``snapshot`` to this thread until the block ends."""
        self._pins.snapshot = snapshot
        try:
            yield
        finally:
            self._pins.snapshot = {}

    def _read(self, qid: str, kind: Literal["qubit", "coupling"]) -> Mapping[str, Any]:
        if self.project_id is None:
            return {}
        target = CalibrationTarget(self.project_id, self.chip_id, qid, kind)
        live = self.state_store.read_parameters(target) or {}
        pinned = self._pins.snapshot.get(qid)
        if pinned is None:
            return live
        data, names = pinned
        # A copy: a task changing what it was given never changes what it reads next.
        return {**{name: v for name, v in live.items() if name not in names}, **deepcopy(data)}

    def get_qubit_calibration_data(self, qid: str) -> Mapping[str, Any]:
        return self._read(qid, "qubit")

    def get_coupling_calibration_data(self, qid: str) -> Mapping[str, Any]:
        return self._read(qid, "coupling")

    def get_task_result_parameters(self, task_id: str) -> TaskResultParameters | None:
        if self.task_results is None:
            return None
        return self.task_results.get_task_result_parameters(task_id)


# --- Database reads ----------------------------------------------------------------

_Read = tuple[dict[str, Any], dict[str, int]]


def _read_targets(
    store: RevisionedCalibrationStateStore,
    project_id: str,
    chip_id: str,
    wanted: Mapping[str, frozenset[str] | None],
) -> dict[str, _Read]:
    """Each qubit and coupling of ``wanted`` with its stored parameters and revisions, as
    ``read_parameters_with_revisions`` reads them: only its wanted names (every name for
    None), nothing for an absent target. Other sites are left out.

    A store that reads many targets together reads each target type in one call, for the
    names any of its sites wants; any other store is read site by site.
    """
    found: dict[str, _Read] = {}
    for kind in ("qubit", "coupling"):
        sites = [site for site in wanted if TargetId(site).kind == kind]
        if not sites:
            continue
        if not isinstance(store, BulkRevisionReader):
            for site in sites:
                site_names = wanted[site]
                read = store.read_parameters_with_revisions(
                    CalibrationTarget(project_id, chip_id, site, kind),
                    None if site_names is None else sorted(site_names),
                )
                found[site] = read if read is not None else ({}, {})
            continue
        every = any(wanted[site] is None for site in sites)
        names = None if every else sorted({n for site in sites for n in wanted[site] or ()})
        many = store.read_many_parameters_with_revisions(
            project_id=project_id, chip_id=chip_id, target_type=kind, qids=sites, names=names
        )
        for site in sites:
            data, revisions = many.get(site) or ({}, {})
            site_names = wanted[site]
            if site_names is not None:
                # The call read the union of every site's names: keep this site's own.
                data = {name: value for name, value in data.items() if name in site_names}
                revisions = {name: revisions.get(name, 0) for name in data}
            found[site] = data, revisions
    return found


def read_snapshot(
    store: RevisionedCalibrationStateStore,
    project_id: str | None,
    chip_id: str,
    expected: Iterable[tuple[ParamKey, tuple[bool, int]]],
) -> _Snapshot | None:
    """What ``store`` holds for the ``expected`` keys (read only), per site, or ``None`` when
    one is no longer in its expected ``(present, revision)`` state. Without a project,
    nothing is read and nothing is expected."""
    snapshot: _Snapshot = {}
    if project_id is None:
        return snapshot
    by_site: dict[str, dict[str, tuple[bool, int]]] = {}
    for (site, name), state in expected:
        by_site.setdefault(site, {})[name] = state
    wanted = {site: frozenset(states) for site, states in by_site.items()}
    found = _read_targets(store, project_id, chip_id, wanted)
    for site, (data, revisions) in found.items():
        states = by_site[site]
        if any((name in data, revisions.get(name, 0)) != s for name, s in states.items()):
            return None
        snapshot[site] = (data, wanted[site])
    return snapshot


# --- Plan checks -----------------------------------------------------------------


def validate_plan(plan: CalibrationPlan, task_registry: Mapping[str, type[BaseTask]]) -> None:
    """Refuse a plan V2 cannot run, before anything reaches the hardware.

    Every op other than a barrier must name a registered qubit or coupling task that is not
    MUX-level and run on exactly one target of its task's kind. An op that publishes must
    write its own target only: V1 stores every output of a task on the task's target, so an
    output planned for another one (by a plan not built from the task's ``output_spec``,
    which stores on the target itself) would land elsewhere in the database than in the
    scheduler.

    Raises:
        ValueError: The first op that breaks a rule, with the reason.
    """
    kinds = {TaskTypes.QUBIT: "qubit", TaskTypes.COUPLING: "coupling"}
    for op in plan.ops:
        if op.is_barrier:
            continue
        task_cls = task_registry.get(op.task_name)
        if task_cls is None:
            raise ValueError(f"{op.op_id}: task {op.task_name!r} is not registered")
        if task_cls.is_mux_level:
            raise ValueError(f"{op.op_id}: MUX-level task {op.task_name} is not supported in V2")
        expected = kinds.get(task_cls.task_type)
        if expected is None:
            raise ValueError(
                f"{op.op_id}: {task_cls.task_type} task {op.task_name} is not supported in V2"
            )
        if len(op.sites) != 1:
            raise ValueError(f"{op.op_id}: a V2 task runs on one target, not {list(op.sites)}")
        kind = TargetId(op.sites[0]).kind
        if kind != expected:
            raise ValueError(
                f"{op.op_id}: {op.task_name} is a {expected} task, but {op.sites[0]!r} is a {kind}"
            )
        try:
            task_cls(params=op.task_params())
        except Exception as err:
            raise ValueError(f"{op.op_id}: {op.task_name} cannot be built: {err}") from err
        elsewhere = sorted({site for site, _ in op.writes} - {op.sites[0]})
        if op.update_params and elsewhere:
            raise ValueError(
                f"{op.op_id}: {op.task_name} would publish to {elsewhere}, but V1 stores its "
                f"outputs on {op.sites[0]!r}; call it with update_params=False"
            )


# --- Backend session freshness -----------------------------------------------------


@dataclass(frozen=True)
class SessionFingerprint:
    """The configuration a backend session runs a batch with.

    ``revisions`` are the ``(present, revision)`` states of the ``hardware_sync_params`` of
    the run's targets: the values a session loads when it connects.
    """

    chip_id: str
    mode: str
    readout_duration: str
    targets: tuple[str, ...]
    revisions: tuple[tuple[ParamKey, tuple[bool, int]], ...]


@dataclass
class SessionFreshness:
    """Whether a batch may use the backend's current session as it is.

    The caller connects the session before the first batch, which then claims it. Under
    ``none``, every later batch gets a session of its own: it waits until no batch uses
    the current one, which is then recreated. Under ``safe``, a batch shares the session,
    also with batches still running, while it needs the same :class:`SessionFingerprint`
    and no batch on it failed or left the device in an unknown state; otherwise it waits
    for the session to be free and recreates it. After :meth:`invalidate`, the next batch
    recreates it whatever the policy, the first batch too.

    ``epoch`` counts the times the session was set up again or invalidated: a batch run in
    a worker process (see :mod:`qdash.workflow.engine.v2_dask`) carries it, and the
    worker sets its own session up again whenever it changed.
    """

    policy: SessionReusePolicy = "none"
    hardware_sync_params: tuple[str, ...] = ("control_frequency", "readout_frequency")
    active: SessionFingerprint | None = field(default=None, init=False)
    spoiled: bool = field(default=False, init=False)
    invalidated: bool = field(default=False, init=False)
    epoch: int = field(default=0, init=False)

    def admits(self, fingerprint: SessionFingerprint) -> bool:
        if self.invalidated:
            return False
        if self.active is None:
            return True
        return self.policy == "safe" and not self.spoiled and fingerprint == self.active

    def claim(self, fingerprint: SessionFingerprint) -> None:
        if self.active is None:
            self.active = fingerprint

    def recreated(self, fingerprint: SessionFingerprint) -> None:
        self.active, self.spoiled, self.invalidated = fingerprint, False, False
        self.epoch += 1

    def spoil(self) -> None:
        self.spoiled = True

    def invalidate(self) -> None:
        """The hardware was set up outside the session (by a barrier step, say)."""
        self.invalidated = True
        self.epoch += 1


def _recreate(backend: BaseBackend, fingerprint: SessionFingerprint) -> None:
    """The default ``recreate``; a backend whose session depends on ``fingerprint`` needs
    one of its own."""
    backend.disconnect()
    backend.connect()


# --- Sessions --------------------------------------------------------------------


@dataclass(frozen=True)
class WorkerRun:
    """Where one batch ran in a worker process, and whether it set its session up again."""

    batch_id: str
    op_ids: tuple[str, ...]
    worker_pid: int
    session_recreated: bool


class RemoteBatchExecutor(Protocol):
    """Runs batches in worker processes (see :class:`~qdash.workflow.engine.v2_dask.\
DaskBatchExecutor`): each measures there with a backend session of its own."""

    @property
    def worker_factory(self) -> WorkerFactory: ...

    def fence_path(self) -> str: ...

    def submit(self, request: DaskBatchRequest) -> Any:
        """Send ``request`` to a worker process, returning what :meth:`outcome` follows.
        One that could not be sent raises, its fence revoked and released."""
        ...

    def outcome(self, request: DaskBatchRequest, future: Any) -> DaskBatchOutcome:
        """The outcome of ``request`` once its batch completed, whatever became of its
        worker (see :meth:`~qdash.workflow.engine.v2_dask.DaskBatchExecutor.outcome`);
        its fence is released."""
        ...

    def revoke(self, fence_path: str) -> bool:
        """Keep the batch of ``fence_path`` from starting (``True``), or cancel it."""
        ...

    def release(self, fence_path: str) -> None:
        """Close the fence of a batch whose outcome needs no more watching."""
        ...


@dataclass(frozen=True)
class V2OpResult:
    """How one planned call ended on one target: the op's final ``status`` (an engine op
    status), the ``task_id`` of its V1 task result (``""``: none was recorded), the
    ``output`` parameters V1 recorded for it (only for an op that succeeded), and why it did
    not succeed (``error``)."""

    op_id: str
    step_id: str
    call_id: str
    task_name: str
    site: str
    status: str
    task_id: str = ""
    output: Mapping[str, Any] = field(default_factory=dict)
    error: str = ""


@dataclass(frozen=True)
class V2RunSummary:
    """What one :meth:`V2ExecutionSession.run` did. ``worker_runs`` lists, for a session
    with a ``batch_executor``, the worker process of each batch; ``op_results`` how each op
    of the plan ended, in plan order."""

    status_counts: Mapping[str, int]
    failed_ops: tuple[str, ...]
    errors: Mapping[str, str]
    quarantined_resources: tuple[str, ...]
    batches_executed: int
    peak_concurrency: int
    sessions_recreated: int
    worker_runs: tuple[WorkerRun, ...] = ()
    op_results: tuple[V2OpResult, ...] = ()

    @property
    def ok(self) -> bool:
        """Whether every op succeeded: none failed, and none was left unrun (an op whose
        resources were quarantined, say, stays ready)."""
        return not self.failed_ops and all(status == "succeeded" for status in self.status_counts)


def call_invocation(
    step_id: str,
    call_id: str,
    plan_digest: str | None,
    task_params: Mapping[str, Any],
    update_params: bool,
) -> TaskInvocation | None:
    """The planned call an op runs, as V1 records it on the op's task result: its step,
    call, plan version, and the run and input settings it runs with. ``None`` for an op
    that names no call (one built outside a step)."""
    if not call_id:
        return None
    settings = {
        RUN: thaw_value(task_params.get(RUN, {})),
        INPUT: thaw_value(task_params.get(INPUT, {})),
        UPDATE_CALIBRATION_PARAMETERS: update_params,
    }
    return TaskInvocation(
        step_id=step_id or None, call_id=call_id, plan_digest=plan_digest, settings=settings
    )


def plan_invocations(
    context: TaskRunContext,
    task_cls: type[BaseTask],
    invocations: Mapping[str, TaskInvocation | None],
) -> None:
    """Create each target's task result of ``task_cls`` in ``context`` before it runs,
    carrying the planned call it executes (as V1's step runner does), so its history and
    the execution graph group it by that call."""
    for site, invocation in invocations.items():
        if invocation is None:
            continue
        planned = context.state.ensure_task_exists(task_cls.name, task_cls.task_type, site)
        planned.invocation = invocation


def task_outputs(
    context: TaskRunContext, task_cls: type[BaseTask], sites: Iterable[str]
) -> dict[str, tuple[str, dict[str, Any]]]:
    """Each target's task result of ``task_cls`` in ``context``: its task ID and its output
    parameters, as V1 returns them to a step (the ID of a run that raised included, which
    no result carries); a target whose task never started has none."""
    found: dict[str, tuple[str, dict[str, Any]]] = {}
    for site in sites:
        try:
            task = context.state.get_task(task_cls.name, task_cls.task_type, site)
        except ValueError:
            continue
        if task.status != TaskStatusModel.SCHEDULED:
            found[site] = (task.task_id, dict(task.output_parameters))
    return found


class UnconfirmedWorkerError(RuntimeError):
    """A worker process was never seen to end: it may still measure or write, so nothing
    runs until an operator confirmed it ended (see
    :meth:`V2ExecutionSession.confirm_worker_finished`). ``workers`` maps each such batch to
    its fence path (``None``: unknown) and why it is held; ``action`` says what an operator
    does about it, where the session's own release does not apply."""

    def __init__(
        self, workers: Mapping[str, tuple[str | None, str]], *, action: str | None = None
    ) -> None:
        self.workers = dict(workers)
        listed = "; ".join(
            f"batch {batch_id} (fence {fence or 'unknown'}: {reason})"
            for batch_id, (fence, reason) in sorted(self.workers.items())
        )
        default = (
            "Check that each one ended (its fence is no longer held), then call "
            "confirm_worker_finished(batch_id) for each batch"
        )
        super().__init__(
            "the worker processes of these batches were never seen to end: "
            f"{listed}. {action or default}"
        )


class V2ExecutionSession:
    """Runs V2 plans on one backend with V1's task runner, keeping scheduling state across
    executions.

    The scheduler's store, quarantine (released only by :meth:`release_quarantine`), and
    clock carry over from one :meth:`run` to the next, and the session belongs to one
    project: ``project_id``, else the project of its first execution (``None``: unscoped,
    which may only measure). Up to ``max_workers`` non-conflicting batches run at once, on
    ``executor`` or worker threads; the backend must then be safe to use from several
    threads. With one worker, batches run inline. With a ``batch_executor``, each batch
    runs in a worker process of its own instead, with a backend session of that process
    (see :mod:`qdash.workflow.engine.v2_dask`); ``backend`` then serves only to plan.

    Memory stays bounded on long sessions: the store keeps only the current value of each
    key, and each run's event log ``10_000`` events.
    """

    def __init__(
        self,
        backend: BaseBackend,
        *,
        state_store: RevisionedCalibrationStateStore,
        history: TaskHistoryRecorder,
        username: str,
        chip_id: str,
        calib_dir: str,
        project_id: str | object | None = _UNBOUND,
        qid_to_mux: Mapping[str, int] | None = None,
        couplings: Iterable[tuple[str, str]] = (),
        device: Device | None = None,
        task_registry: Mapping[str, type[BaseTask]] | None = None,
        task_result_provider: TaskResultProvider | None = None,
        profile: HardwareProfile | None = None,
        policy: Policy | None = None,
        crosstalk: CrosstalkRule | None = None,
        max_workers: int = 1,
        executor: Executor | None = None,
        session_reuse: SessionReusePolicy = "none",
        hardware_sync_params: Sequence[str] = ("control_frequency", "readout_frequency"),
        recreate: Callable[[BaseBackend, SessionFingerprint], None] = _recreate,
        clock: Callable[[], float] = time.monotonic,
        batch_executor: RemoteBatchExecutor | None = None,
    ) -> None:
        self.backend = backend
        self.state_store = state_store
        self.history = history
        self.username = username
        self.chip_id = chip_id
        self.calib_dir = calib_dir
        self._bound = project_id is not _UNBOUND
        self._project = project_id if isinstance(project_id, str) else None
        self.task_registry = (
            dict(task_registry) if task_registry is not None else dict(backend_tasks(backend.name))
        )
        self.task_result_provider = task_result_provider
        self.device = device or device_from_backend(
            backend, qid_to_mux or {}, couplings=couplings, chip_id=chip_id
        )
        # Without a profile of its own, a step asking for native batching shares calls
        # of up to one MUX's qubits; every other op runs alone, as with no batching.
        self.profile = profile or NativeBatchProfile.for_layout(qid_to_mux or {})
        self.policy: Policy = policy or BatchPolicy()
        self.crosstalk = crosstalk
        self.max_workers = max_workers
        self.executor = executor
        if batch_executor is not None and recreate is not _recreate:
            # Worker processes set their own sessions up: a callback here would never run.
            raise ValueError(
                "a recreate callback cannot run with a batch_executor: worker processes set "
                "their backend sessions up again themselves"
            )
        self.freshness = SessionFreshness(session_reuse, tuple(hardware_sync_params))
        self.recreate = recreate
        self.batch_executor = batch_executor
        self.session_id = uuid.uuid4().hex
        """Tells this session's batches apart from another session's in a worker process."""
        self.store = ParamStore()
        self.last_revisions: dict[ParamKey, tuple[bool, int]] = {}
        """Each parameter's ``(present, data_revisions entry)`` as last read."""
        self.unverified: dict[ParamKey, str] = {}
        """Parameters a write that did not succeed may have reached, with why: the next
        read holds whatever revision landed as invalid (see :meth:`suspect`)."""
        self.lost_writes: dict[ParamKey, tuple[str, tuple[bool, int]]] = {}
        """Parameters a batch whose outcome was lost was planned to write, each with why and
        the ``(present, revision)`` state when it was sent: whatever revision past that a
        read finds is held invalid (and the record dropped)."""
        self.unverified_tasks: dict[ParamKey, dict[str, str]] = {}
        """Per parameter, the task IDs of writes that did not succeed, with why: a value
        carrying one is held invalid whenever it lands, however late."""
        self.last_units: dict[ParamKey, Any] = {}
        """Each parameter's unit as last read or written: the store holds bare values, so a
        unit change (5 GHz to 5 MHz) is a change even when the number is the same."""
        self.quarantined: set[str] = set()
        self.engine: Engine | None = None
        self.last_task_ids: dict[str, str] = {}
        """Per target, the task ID of its last recorded task result, failed or not: the
        upstream of its next task result in the history (as V1's runner chains them). It
        says nothing about which calibration values were published."""
        self._tracked: set[str] = set()
        self._unfinished = 0
        """Workers of an interrupted run still finishing: until they all have, the backend
        keeps that run's data provider and the session refuses to run."""
        self._unfinished_lock = threading.RLock()
        self.unconfirmed_workers: dict[str, str] = {}
        """Per batch, why its worker process was never seen to end (its outcome could not be
        followed): it may still measure or write, so the session refuses to run until an
        operator confirmed it ended (see :meth:`confirm_worker_finished`)."""
        self.unconfirmed_fences: dict[str, str] = {}
        """The fence path of each batch in :attr:`unconfirmed_workers` that has one: its
        worker holds it while it runs the batch, so an operator can check it ended."""
        self._clock = clock
        self._clock0 = clock()

    @property
    def project_id(self) -> str | None:
        return self._project

    def now(self) -> float:
        return self._clock() - self._clock0

    def release_quarantine(self, resource: str) -> None:
        """Operator action: the device behind ``resource`` was checked and may be used."""
        self.quarantined.discard(resource)

    def hold_unconfirmed_worker(
        self, batch_id: str, reason: str, fence_path: str | None = None
    ) -> None:
        """Refuse to run until the worker process of ``batch_id``, never seen to end, was
        confirmed ended (see :meth:`confirm_worker_finished`). ``fence_path`` is the fence
        the batch's worker holds while it runs it, which tells an operator whether it still
        does."""
        with self._unfinished_lock:
            self.unconfirmed_workers[batch_id] = reason
            if fence_path is not None:
                self.unconfirmed_fences[batch_id] = fence_path

    @contextmanager
    def admitting(self, request: DaskBatchRequest) -> Generator[bool]:
        """Whether ``request`` may be sent to a worker process: ``False`` once a worker
        process was never seen to end. No such worker is recorded until the block ends,
        so a batch decided on and sent within it was sent before any was."""
        with self._unfinished_lock:
            admitted = not self.unconfirmed_workers
            if not admitted:
                logger.warning(
                    "Batch %s withheld: a worker was never seen to end", request.batch_id
                )
            yield admitted

    def has_unconfirmed_workers(self) -> bool:
        """Whether a worker process was never seen to end: nothing more may start, in this
        run or the next, until it was confirmed ended."""
        with self._unfinished_lock:
            return bool(self.unconfirmed_workers)

    def unconfirmed_batches(self) -> tuple[str, ...]:
        """The batches whose worker process was never seen to end, sorted."""
        with self._unfinished_lock:
            return tuple(sorted(self.unconfirmed_workers))

    def unconfirmed_worker_details(self) -> dict[str, tuple[str | None, str]]:
        """Each batch whose worker process was never seen to end, with its fence path
        (``None``: unknown) and why it is held."""
        with self._unfinished_lock:
            return {
                batch_id: (self.unconfirmed_fences.get(batch_id), reason)
                for batch_id, reason in self.unconfirmed_workers.items()
            }

    def hold_interrupted_worker(self, batch_id: str, fence_path: str | None) -> None:
        """Hold the worker of ``batch_id``, still running when its run was interrupted,
        as unconfirmed (see :data:`INTERRUPTED_WORKER_REASON`), unless it is held already:
        a hold for a lost outcome is never replaced by this weaker one, which its worker's
        own outcome lifts (see :meth:`worker_seen_to_end`)."""
        with self._unfinished_lock:
            if batch_id in self.unconfirmed_workers:
                return
            self.unconfirmed_workers[batch_id] = INTERRUPTED_WORKER_REASON
            if fence_path is not None:
                self.unconfirmed_fences[batch_id] = fence_path

    def worker_seen_to_end(self, batch_id: str) -> None:
        """The worker process of ``batch_id``, held because its run was interrupted while
        it ran, returned its outcome: it ended, so that hold is lifted. A hold for any
        other reason (its outcome was lost) stays until an operator confirms it."""
        with self._unfinished_lock:
            if self.unconfirmed_workers.get(batch_id) == INTERRUPTED_WORKER_REASON:
                del self.unconfirmed_workers[batch_id]
                self.unconfirmed_fences.pop(batch_id, None)

    def confirm_worker_finished(self, batch_id: str) -> None:
        """Operator action: the worker process of ``batch_id`` was checked (its fence is no
        longer held, or its process is gone) and has ended, so the session may run again
        once no other worker is held.

        Raises:
            KeyError: No worker of ``batch_id`` is held, so nothing was confirmed (a typo
                must not look like a release).
        """
        with self._unfinished_lock:
            if batch_id not in self.unconfirmed_workers:
                held = ", ".join(sorted(self.unconfirmed_workers)) or "none"
                msg = f"no worker of batch {batch_id!r} is held (held: {held})"
                raise KeyError(msg)
            del self.unconfirmed_workers[batch_id]
            self.unconfirmed_fences.pop(batch_id, None)
        logger.warning("The worker of batch %s was confirmed ended by an operator", batch_id)

    def release_unconfirmed_worker(self, batch_id: str) -> None:
        """Operator action: the worker process of ``batch_id`` was checked and has ended
        (as :meth:`confirm_worker_finished`, but a batch not held is ignored)."""
        with self._unfinished_lock:
            self.unconfirmed_workers.pop(batch_id, None)
            self.unconfirmed_fences.pop(batch_id, None)

    def sync(self, project_id: str, targets: Iterable[str], names: Iterable[str] = ()) -> None:
        """Bring the scheduler's store in line with the database for ``targets`` (only
        ``names``, when given).

        A parameter whose presence or revision differs from the one last seen (a legacy
        revision-0 one included) is committed again with its stored value and revision, or
        as missing. Only a changed value or unit invalidates what V2 computed from it; the
        same value in the same unit is only a new revision.
        """
        self.sync_sites(project_id, dict.fromkeys(targets, frozenset(names) or None))

    def sync_sites(self, project_id: str, wanted: Mapping[str, frozenset[str] | None]) -> None:
        """:meth:`sync` each site of ``wanted`` for its names (every name for None)."""
        found = _read_targets(self.state_store, project_id, self.chip_id, wanted)
        known_by_site: dict[str, set[str]] = {}
        tracked = (
            *self.last_revisions,
            *self.unverified,
            *self.unverified_tasks,
            *self.lost_writes,
        )
        for site, name in tracked:
            known_by_site.setdefault(site, set()).add(name)
        for site in sorted(found):
            data, revisions = found[site]
            known = known_by_site.get(site, set())
            site_names = wanted[site]
            if site_names is not None:
                known &= site_names
            for name in sorted({*data, *known}):
                key = (site, name)
                state = (name in data, revisions.get(name, 0))
                lost = self.lost_writes.get(key)
                if lost is not None and state[0] and state != lost[1]:
                    # A write of a batch whose outcome was lost landed: never verified.
                    del self.lost_writes[key]
                    self.hold_unverified(key, data[name], state[1], by=lost[0])
                    continue
                # A value from a write that did not succeed, known by its task ID; else,
                # for a write whose value carried none, whatever landed since.
                failed = self._failed_task(key, data.get(name))
                by = failed if failed is not None else self.unverified.pop(key, None)
                if by is not None and state[0] and self.last_revisions.get(key) != state:
                    # Held invalid until the database moves past it.
                    self.hold_unverified(key, data[name], state[1], by=by)
                    continue
                if self.last_revisions.get(key) == state:
                    continue
                value, unit, _ = _parts(data.get(name))
                relabeled = key in self.last_units and self.last_units[key] != unit
                self._commit_stored(key, value, state[1] if state[0] else None, relabeled=relabeled)
                self.last_revisions[key] = state
                self.last_units[key] = unit
            self._tracked.add(site)

    def _restore_when_finished(
        self,
        abandoned: Sequence[Future[Any]],
        settle: Callable[[Future[Any]], None],
        restore: Callable[[], None],
    ) -> None:
        """``settle`` each abandoned worker once it finished, then run ``restore`` after the
        last one. Until then the session refuses to run (see :meth:`run`)."""
        with self._unfinished_lock:
            pending = [future for future in abandoned if not future.done()]
            for future in abandoned:
                if future not in pending:
                    settle(future)
            if not pending:
                restore()
                return
            self._unfinished = len(pending)

        def finished(future: Future[Any]) -> None:
            # Under the lock: settlements never overlap, and no run starts before the
            # provider is restored.
            with self._unfinished_lock:
                settle(future)
                self._unfinished -= 1
                if not self._unfinished:
                    restore()

        for future in pending:
            future.add_done_callback(finished)

    def _commit_stored(
        self, key: ParamKey, value: Any, revision: int | None, *, relabeled: bool = False
    ) -> None:
        """Hold what the database stores for ``key`` (``None``: nothing) at ``revision``,
        as learned now (``calibrated_at`` stays unknown). Only a different value, or one in
        another unit (``relabeled``), invalidates what was computed from the old one."""
        if value is None and self.store.current(key) is None:
            return
        try:
            self.store.commit(
                key,
                value,
                at=self.now(),
                source_op_id="database",
                tolerance=None if relabeled else 0.0,
                revision=revision,
            )
        except (TypeError, ValueError) as err:
            # A legacy value V2 cannot hold (a bool, NaN): what was computed from it is void.
            logger.warning("Not loading %s from the database: %s", key, err)
            self.store.invalidate(key, by="unreadable database value")

    def suspect(self, keys: Mapping[ParamKey, str | None], *, by: str) -> None:
        """Note that an unacknowledged write that did not succeed may have reached ``keys``
        (each with the task ID its value carries).

        A value carrying one of those task IDs is held invalid whenever it lands; one
        carrying another task ID is someone else's. For a write with no task ID, the next
        read holds whatever revision landed since as invalid."""
        for key, task_id in keys.items():
            if task_id is None:
                self.unverified[key] = by
                continue
            failed = self.unverified_tasks.setdefault(key, {})
            if len(failed) >= MAX_UNVERIFIED_TASKS_PER_KEY:
                del failed[next(iter(failed))]
            failed[task_id] = by

    def _failed_task(self, key: ParamKey, item: object) -> str | None:
        """Why the value ``item`` of ``key`` comes from a write that did not succeed, or
        ``None``; the record of that write is dropped once its value is seen."""
        task_id = _parts(item)[2]
        failed = self.unverified_tasks.get(key)
        if task_id is None or failed is None or task_id not in failed:
            return None
        by = failed.pop(task_id)
        if not failed:
            del self.unverified_tasks[key]
        return by

    def hold_unverified(self, key: ParamKey, item: Any, revision: int, *, by: str) -> None:
        """Hold what a write that did not succeed stored for ``key`` at ``revision``, as
        invalid: a reader never takes it for verified, and a later read of the same
        revision never turns it valid again. A new revision is read as any other."""
        value, unit, _ = _parts(item)
        self._commit_stored(key, value, revision)
        self.store.invalidate(key, by=by)
        self.last_revisions[key] = (True, revision)
        self.last_units[key] = unit

    def _check(
        self,
        plan: CalibrationPlan,
        execution_record: ExecutionRecord,
        max_concurrency: int | None,
        step_caps: Mapping[str, int] | None = None,
    ) -> None:
        check_limit("max_concurrency", max_concurrency)
        for step_id, cap in (step_caps or {}).items():
            check_limit(f"step {step_id!r} cap", cap)
        validate_plan(plan, self.task_registry)
        if execution_record.chip_id != self.chip_id:
            raise ValueError(
                f"execution {execution_record.execution_id} is on chip "
                f"{execution_record.chip_id!r}, the session on {self.chip_id!r}"
            )
        project_id = execution_record.project_id
        if self._bound and project_id != self._project:
            raise ValueError(
                f"execution {execution_record.execution_id} is in project {project_id!r}, "
                f"the session in {self._project!r}: its store holds that project's calibration"
            )
        if project_id is None:
            publishing = [op.op_id for op in plan.ops if op.update_params and op.writes]
            if publishing:
                raise ValueError(
                    f"execution {execution_record.execution_id} has no project, so its "
                    f"calibration cannot be written; ops {publishing} would publish (call "
                    "them with update_params=False to measure only)"
                )

    def ensure_idle(self) -> None:
        """Refuse to go on while workers of an interrupted run may still be measuring:
        nothing may run on the hardware, nor set it up, until they finished.

        Raises:
            RuntimeError: Abandoned workers are still finishing.
            UnconfirmedWorkerError: A worker process was never seen to end (see
                :attr:`unconfirmed_workers`); it names each batch and its fence path.
        """
        with self._unfinished_lock:
            if self._unfinished:
                raise RuntimeError("abandoned workers from an interrupted run are still finishing")
            if self.unconfirmed_workers:
                raise UnconfirmedWorkerError(self.unconfirmed_worker_details())

    def invalidate_hardware_session(self) -> None:
        """Make the next batch recreate the backend's session: the hardware was set up
        outside the session (a ConfigureAll, a hardware-mode step), so its configuration
        is no longer the one the session holds."""
        self.freshness.invalidate()

    def run(
        self,
        plan: CalibrationPlan,
        *,
        execution_record: ExecutionRecord,
        max_concurrency: int | None = None,
        plan_digest: str | None = None,
        step_caps: Mapping[str, int] | None = None,
    ) -> V2RunSummary:
        """Run ``plan`` and persist it on ``execution_record`` through V1's task runner.

        The execution's lifecycle (``start``, ``complete``, ``fail``) stays with the caller.
        ``max_concurrency`` caps how many ops run at once, over every batch and worker;
        ``step_caps`` how many ops of each step it names run at once (a step's
        ``max_parallel_ops``), while the step shares the plan with the others. Each
        op's task result records the planned call it ran (its step, call, and
        ``plan_digest``, the version of the plan it belongs to), as V1's step runner does.

        Raises:
            ValueError: The plan cannot run (see :func:`validate_plan`), or the execution is
                on another chip or in another project than the session, or has no project
                and the plan publishes calibration, or ``max_concurrency`` or a step cap is
                not ``None`` or an int of at least 1. Nothing reaches the hardware then.
            RuntimeError: Workers of an interrupted run are still finishing (see
                :meth:`ensure_idle`).
        """
        self.ensure_idle()
        self._check(plan, execution_record, max_concurrency, step_caps)
        project_id = execution_record.project_id
        self._bound, self._project = True, project_id
        targets = {site for op in plan.ops for site in (*op.qubits, *op.sites)}
        if project_id is not None:
            self.sync(project_id, self._tracked | targets)
        profile, workers = self.profile, self.max_workers
        if max_concurrency is not None:
            batch_size = min(profile.max_batch_size, max_concurrency)
            profile = replace(profile, max_batch_size=batch_size)
            workers = min(workers, max_concurrency)
        engine = Engine(
            self.device,
            profile,
            store=self.store,
            crosstalk=self.crosstalk,
            max_events=10_000,
            # One backend session serves the whole chip in one mode at a time.
            serial_modes=True,
            max_in_flight_ops=max_concurrency,
            step_caps=step_caps,
        )
        engine.tracker.quarantined.update(self.quarantined)
        self.engine = engine
        backend = self.backend
        previous = backend._calibration_data_provider
        provider = StoreCalibrationDataProvider(
            self.state_store, project_id, self.chip_id, self.task_result_provider
        )
        driver = _Driver(
            self, engine, execution_record, sorted(targets), provider, workers, plan_digest
        )

        def restore() -> None:
            if previous is not None:
                backend.bind_calibration_data_provider(previous)
            else:
                backend._calibration_data_provider = None

        backend.bind_calibration_data_provider(provider)
        try:
            engine.submit(plan.ops, self.now())
            driver.drive()
        finally:
            self.quarantined = set(engine.tracker.quarantined)
            for op_id in engine.drain_unsuccessful():
                driver.errors.setdefault(op_id, engine.failure_reason(op_id))
            # Before anything settles: a batch left running in a worker process is held
            # until it is seen to end, so a run leaving now never leaves it unguarded.
            driver.hold_interrupted_workers()
            self._restore_when_finished(driver.abandoned, driver.settle, restore)
        return driver.summary()


# --- Cancellation ----------------------------------------------------------------


class _Cancellation:
    """Set when a run is interrupted: from then on, a worker may only finish a write it
    had already started. ``lock`` is held only for these checks, never across a write.

    In a worker process, the driver's interrupt arrives as the cancel marker of the
    batch's ``fence_path`` instead (see :func:`~qdash.workflow.engine.execution_fence.\
cancel_execution`)."""

    def __init__(self, fence_path: str | None = None) -> None:
        self.event = threading.Event()
        self.owner = threading.get_ident()
        self.lock = threading.Lock()
        self.fence_path = fence_path

    def refuses(self, persisting: bool) -> bool:
        if persisting:
            return False
        if self.fence_path is not None and execution_cancelled(self.fence_path):
            return True
        return self.event.is_set() and threading.get_ident() != self.owner


@dataclass
class _Writes:
    """Whether a job started writing its results: it then finishes them, even after the
    run was interrupted, so the database and its history agree. ``applied`` is what each
    of its writes to a target did, as the database reported it, whatever V1 makes of the
    run afterwards."""

    persisting: bool = False
    applied: dict[str, CalibrationWriteResult] = field(default_factory=dict)
    attempted: dict[str, dict[str, str | None]] = field(default_factory=dict)
    """Per target, the parameters it asked the database to write, each with the task ID
    the value carries, recorded before asking: a write whose acknowledgment was lost may
    have landed all the same, or may land later still."""


class _GuardedHistory(TaskHistoryRecorder):
    """The session's history recorder, closed to a job of an interrupted run that had not
    started persisting, so it can never turn a result recorded as failed into a completed
    one, nor record a run that starts after the interrupt. A run it already recorded may
    still end as failed, so none is left running."""

    def __init__(
        self, inner: TaskHistoryRecorder, cancellation: _Cancellation, writes: _Writes
    ) -> None:
        super().__init__(
            inner.task_result_history_repo, inner.chip_history_repo, inner.provenance_recorder
        )
        self._cancellation = cancellation
        self._writes = writes
        self._recorded: set[str] = set()

    def _check(self) -> None:
        if self._cancellation.refuses(self._writes.persisting):
            raise RuntimeError("run cancelled")

    @override
    def record_task_result(
        self, task: BaseTaskResultModel, execution_model: ExecutionModel
    ) -> None:
        recorded = task.task_id in self._recorded
        if self._cancellation.refuses(self._writes.persisting) and not (
            recorded and task.status == TaskStatusModel.FAILED
        ):
            if recorded and task.status == TaskStatusModel.COMPLETED:
                # A run that measured only, cancelled before it completed: it ends failed.
                failed = task.model_copy(
                    update={"status": TaskStatusModel.FAILED, "message": "run cancelled"}
                )
                super().record_task_result(failed, execution_model)
            raise RuntimeError("run cancelled")
        super().record_task_result(task, execution_model)
        self._recorded.add(task.task_id)

    @override
    def update_progress(
        self, *, project_id: str | None, task_ids: Sequence[str], progress: TaskProgress
    ) -> None:
        self._check()
        super().update_progress(project_id=project_id, task_ids=task_ids, progress=progress)

    @override
    def update_raw_data_path(
        self, *, project_id: str | None, task_id: str, raw_data_path: list[str]
    ) -> None:
        self._check()
        super().update_raw_data_path(
            project_id=project_id, task_id=task_id, raw_data_path=raw_data_path
        )

    @override
    def checkpoint_native_export(
        self,
        task: BaseTaskResultModel,
        execution_model: ExecutionModel,
        expected: NativeExportRecord | None = None,
    ) -> bool:
        self._check()
        return super().checkpoint_native_export(task, execution_model, expected)


@dataclass(frozen=True)
class _GuardedStore:
    """The calibration state store, closed to a job of an interrupted run that had not
    started writing; one that had may finish."""

    inner: RevisionedCalibrationStateStore
    cancellation: _Cancellation
    writes: _Writes
    verify: Callable[[], None] = lambda: None
    """Raises when the job may no longer write (its outputs would land elsewhere than
    planned); called before every write."""

    def read_parameters(
        self, target: CalibrationTarget, names: Sequence[str] | None = None
    ) -> dict[str, Any] | None:
        return self.inner.read_parameters(target, names)

    def _begin(self) -> None:
        with self.cancellation.lock:
            if self.cancellation.refuses(self.writes.persisting):
                raise RuntimeError("run cancelled")
            self.writes.persisting = True

    def apply_parameters(
        self,
        target: CalibrationTarget,
        parameters: Mapping[str, Any],
        options: CalibrationWriteOptions,
    ) -> CalibrationWriteResult:
        self.verify()
        self._begin()
        attempted = self.writes.attempted.setdefault(target.qid, {})
        attempted.update({name: _parts(item)[2] for name, item in parameters.items()})
        written = self.inner.apply_parameters(target, parameters, options)
        if written.applied:
            self.writes.applied[target.qid] = written
        return written

    def delete_parameter(
        self, target: CalibrationTarget, name: str, options: CalibrationWriteOptions
    ) -> CalibrationWriteResult:
        self._begin()
        return self.inner.delete_parameter(target, name, options)


def remote_batch_guards(
    store: RevisionedCalibrationStateStore,
    history: TaskHistoryRecorder,
    *,
    fence_path: str,
    verify: Callable[[], None],
) -> tuple[_GuardedStore, _GuardedHistory, _Writes]:
    """``store`` and ``history`` for a batch that runs in a worker process, closed as a
    driver's thread closes them once the batch of ``fence_path`` is cancelled (unless it
    already began writing), with ``verify`` called before every write; and the record of
    what its writes asked and did."""
    writes, cancellation = _Writes(), _Cancellation(fence_path)
    return (
        _GuardedStore(store, cancellation, writes, verify=verify),
        _GuardedHistory(history, cancellation, writes),
        writes,
    )


class RemoteBatchError(RuntimeError):
    """A batch failed in a worker process; it ends the batch, as an ambiguous device state
    would, when ``ambiguous`` (a lost worker, a batch started twice)."""

    def __init__(self, message: str, *, ambiguous: bool) -> None:
        super().__init__(message)
        self.abort_batch_retry = ambiguous


# --- One run ---------------------------------------------------------------------


@dataclass
class _Job:
    """One admitted batch, run on its own V1 task context."""

    batch: Batch
    task_cls: type[BaseTask]
    context: TaskRunContext
    record: ExecutionRecord
    writes: _Writes
    latest_start: float | None = None
    """It must not start measuring at or after this time: a bound input would expire
    before its acquisition ends (see ``Engine.batch_latest_start``)."""
    expected: tuple[tuple[ParamKey, tuple[bool, int]], ...] = ()
    """The database states of what it was bound to, upstream values and absent keys
    included."""
    expected_hw: tuple[tuple[ParamKey, tuple[bool, int]], ...] = ()
    """The database states of the session's hardware settings it was started with."""
    expired: bool = False
    started_hardware: bool = False
    """Set by V1, through :meth:`_Driver._before_run`, right before it measures."""
    prior: dict[str, dict[str, Any] | None] = field(default_factory=dict)
    """Per target, what the run's execution record held for it before the batch ran
    (``None``: nothing): an op that does not succeed leaves it so, whatever V1 merged
    into the record, planned outputs or not."""
    fence_path: str | None = None
    """For a batch run in a worker process: the fence it claims before it measures."""
    request: DaskBatchRequest | None = None
    """For a batch run in a worker process: what it is sent, built when it starts."""
    remote_calib: CalibDataModel | None = None
    """For a batch run in a worker process: the calibration data it collected there."""
    lost: bool = False
    """For a batch run in a worker process: its outcome never came back."""
    write_baseline: dict[ParamKey, tuple[bool, int]] = field(default_factory=dict)
    """For a batch run in a worker process: the database states of what it was planned to
    write, when it was sent."""


@dataclass
class _Done:
    job: _Job
    results: dict[str, TaskExecutionResult] = field(default_factory=dict)
    error: Exception | None = None
    expired: bool = False
    stale: bool = False
    hw_stale: bool = False
    started_hardware: bool = False
    withheld: bool = False
    """Never sent: a worker process was never seen to end meanwhile (see
    :meth:`V2ExecutionSession.has_unconfirmed_workers`)."""
    outputs: dict[str, tuple[str, dict[str, Any]]] = field(default_factory=dict)
    """Each target's task ID and output parameters, as V1 recorded its task result."""


@dataclass(frozen=True)
class _Sent:
    """A batch sent to a worker process: what its executor follows it by."""

    future: Any


class _Driver:
    """One run: dispatch, execute on V1, report back, until nothing more can run."""

    def __init__(
        self,
        session: V2ExecutionSession,
        engine: Engine,
        record: ExecutionRecord,
        targets: Sequence[str],
        provider: StoreCalibrationDataProvider,
        workers: int,
        plan_digest: str | None = None,
    ) -> None:
        self.session = session
        self.engine = engine
        self.record = record
        self.plan_digest = plan_digest
        self.task_ids: dict[str, str] = {}
        """The task ID of each op's V1 task result, once it ran."""
        self.outputs: dict[str, dict[str, Any]] = {}
        """The output parameters of each op that succeeded."""
        self.targets = tuple(targets)
        self.provider = provider
        sync = session.freshness.hardware_sync_params
        self.hw_sync_keys = tuple((site, name) for site in self.targets for name in sync)
        """The hardware settings of every target, which configure the backend session."""
        # A batch in a worker process is followed on a thread of its own, even alone: an
        # interrupt of the driver must leave it tracked until it finished there.
        self.pool: WorkerPool[_Done] = WorkerPool(
            workers, session.executor, threaded=session.batch_executor is not None
        )
        self.admitted: deque[_Job] = deque()
        self.running: dict[Future[_Done], _Job] = {}
        self.cancellation = _Cancellation()
        self.abandoned: list[Future[_Done]] = []
        self.unsettled: dict[Future[_Done], _Job] = {}
        self.errors: dict[str, str] = {}
        self.batches = 0
        self.peak = 0
        self.recreated = 0
        self.remote = session.batch_executor
        self.worker_runs: list[WorkerRun] = []
        self.late_writes: dict[Future[_Done], _Job] = {}
        """Batches abandoned while they measured in a worker process: once each finished
        there, whatever its writes stored is held unverified (see :meth:`settle`)."""
        self.left_running: dict[Future[_Done], _Job] = {}
        """Batches sent to a worker process and not revoked when the run was interrupted:
        each one not yet followed to its end is held unconfirmed as the run leaves."""

    def drive(self) -> None:
        try:
            self._loop()
        except BaseException as err:
            # Interrupted or broken. First stop every worker that has not started writing;
            # then end what was still measuring, whose device state is unknown. A finished
            # job is settled now, and one still writing once it finished (see settle).
            with self.cancellation.lock:
                self.cancellation.event.set()
                revoked = self._revoke_unstarted()
                self.unsettled = {
                    future: job
                    for future, job in self.running.items()
                    if future not in revoked and (future.done() or job.writes.persisting)
                }
            self.session.freshness.spoil()
            measuring = [
                job
                for f, job in self.running.items()
                if f not in self.unsettled and f not in revoked
            ]
            if measuring:
                self._abandon(measuring, err)
                if self.remote is not None:
                    self.late_writes = {
                        future: job for future, job in self.running.items() if job in measuring
                    }
            for job in revoked.values():
                # Its worker never started it, and never will: its ops are not running.
                self.engine.cancel(job.batch.batch_id, self.session.now())
            for future in [future for future in self.unsettled if future.done()]:
                self.settle(future)
            self.left_running = {
                future: job for future, job in self.running.items() if future not in revoked
            }
            self.abandoned = list(self.running)
            self.running.clear()
            # Release the batches admitted but never started.
            now = self.session.now()
            while self.admitted:
                self.engine.cancel(self.admitted.popleft().batch.batch_id, now)
            self.pool.shutdown(wait=False)
            raise
        self.pool.shutdown()

    def hold_interrupted_workers(self) -> None:
        """Hold as unconfirmed every batch the interrupted run left running in a worker
        process, with its fence: nothing has yet seen that worker end, and it may still
        measure. Its own outcome lifts the hold once it comes back (see :meth:`settle`)."""
        for future, job in self.left_running.items():
            if job.fence_path is not None and not future.done():
                self.session.hold_interrupted_worker(job.batch.batch_id, job.fence_path)

    def _revoke_unstarted(self) -> dict[Future[_Done], _Job]:
        """The batches sent to worker processes that none started yet, each now kept from
        ever starting: claiming its fence here makes its worker refuse it. One that started
        is cancelled instead: it measures nothing more, and writes only what it already
        began writing.

        A batch whose revocation fails is cancelled through its fence directly and followed
        as one still measuring: whether it started is unknown, and the other batches are
        revoked all the same."""
        remote = self.remote
        if remote is None:
            return {}
        revoked: dict[Future[_Done], _Job] = {}
        for future, job in self.running.items():
            if future.done() or job.fence_path is None:
                continue
            try:
                kept = remote.revoke(job.fence_path)
            except Exception:
                logger.exception("Batch %s was not revoked", job.batch.batch_id)
                try:
                    cancel_execution(job.fence_path)
                except Exception:
                    logger.exception("Batch %s was not cancelled", job.batch.batch_id)
                continue
            if kept:
                revoked[future] = job
        return revoked

    def settle(self, future: Future[_Done]) -> None:
        """Report a job of an interrupted run that finished: one that raised is abandoned,
        so neither its V1 runs nor its ops are left running."""
        late = self.late_writes.pop(future, None)
        if late is not None:
            self._hold_late_writes(late, future)
            return
        job = self.unsettled.pop(future, None)
        if job is None:
            return
        try:
            try:
                done = future.result()
            except BaseException as err:
                self._abandon([job], err)
            else:
                self._complete(done)
                if done.error is not None:
                    self._fail_running(job, done.error)
            self.session.quarantined |= self.engine.tracker.quarantined
        except Exception:
            logger.exception("The interrupted batch %s was not settled", job.batch.batch_id)

    def _unsent(self, job: _Job) -> None:
        """Release a batch that started but could not be handed to a worker: it never
        runs, its ops are ready again, and its fence, if it has one, is closed."""
        remote, fence_path = self.remote, job.fence_path
        try:
            if remote is not None and fence_path is not None:
                try:
                    remote.revoke(fence_path)
                except Exception:
                    # Never sent, so it cannot start: the error that stopped it is the one
                    # raised, and its fence is closed all the same.
                    logger.exception("Batch %s was not revoked", job.batch.batch_id)
                finally:
                    remote.release(fence_path)
        finally:
            self.engine.cancel(job.batch.batch_id, self.session.now())

    def _hold_late_writes(self, job: _Job, future: Future[_Done]) -> None:
        """Hold what a batch abandoned while it measured in a worker process stored, now
        that it finished there (its ops already ended ambiguous): its outcome tells which
        writes landed; a lost one, every write it was planned to make."""
        try:
            future.result()
        except BaseException as err:
            # Its outcome is unknown: every write it was planned to make may have landed,
            # and its worker may still run.
            logger.exception("Batch %s ended without an outcome", job.batch.batch_id)
            job.lost = True
            self.session.hold_unconfirmed_worker(
                job.batch.batch_id, f"{type(err).__name__}: {err}", job.fence_path
            )
        else:
            # Its outcome came back, lost or not, only once its worker no longer ran it
            # (see RemoteBatchExecutor.outcome): that worker was seen to end. A lost track
            # of it instead holds it under its own reason (see _execute_remote), which
            # this lifts never: only the interruption hold is lifted.
            self.session.worker_seen_to_end(job.batch.batch_id)
        for op in job.batch.ops:
            try:
                self._hold_unverified(job, op)
            except Exception:
                logger.exception("The writes of %s were not held", op.op_id)

    def _loop(self) -> None:
        engine, session = self.engine, self.session
        while True:
            if session.has_unconfirmed_workers():
                # A worker may still drive the hardware: start nothing more, not even a
                # session set up again; only what was sent already is followed to its end.
                if self._withhold():
                    return
                self._settle_completed()
                continue
            free = self.pool.free - len(self.admitted)
            if free > 0:
                for batch in engine.dispatch(session.policy, session.now(), max_batches=free):
                    self.admitted.append(self._job(batch))
            withdrew = False
            while self.admitted:
                if session.has_unconfirmed_workers():
                    break
                started = self._start(self.admitted[0])
                if started is None:
                    break
                job = self.admitted.popleft()
                if not started:
                    # Its ops are ready again, to be admitted with what is valid now.
                    withdrew = True
                    continue
                run = self._execute if self.remote is None else self._execute_remote
                try:
                    future = self.pool.submit(lambda job=job, run=run: run(job))
                except BaseException:
                    self._unsent(job)
                    raise
                self.running[future] = job
                self.peak = max(self.peak, self.pool.in_flight)
            if not self.pool.in_flight:
                if self.admitted or withdrew:
                    continue
                return
            self._settle_completed()

    def _settle_completed(self) -> None:
        """Wait for some batch in flight to complete, and report every one that did."""
        for future in self.pool.wait_any():
            job = self.running.pop(future)
            try:
                done = future.result()
            except BaseException:
                # Abandoned with the rest, once every worker was told to stop.
                self.running[future] = job
                raise
            self._complete(done)

    def _withhold(self) -> bool:
        """Start none of the batches admitted, as a worker process was never seen to end;
        ``True`` once nothing is in flight either, every op that did not run failing with
        why."""
        now = self.session.now()
        while self.admitted:
            self.engine.cancel(self.admitted.popleft().batch.batch_id, now)
        if self.pool.in_flight:
            return False
        reason = f"not started: {UnconfirmedWorkerError(self.session.unconfirmed_worker_details())}"
        for op in self.engine.ops():
            if self.engine.status(op.op_id) in ("pending", "ready"):
                self.errors.setdefault(op.op_id, reason)
        return True

    def _start(self, job: _Job) -> bool | None:
        """Prepare ``job`` to measure now: ``True`` to start it, ``False`` when it was
        withdrawn instead, ``None`` to wait for the backend session to be free.

        Its inputs, everything upstream of them, and its own targets' hardware settings are
        read again; every target's settings only around a recreate, which sets the new
        session up with them. Its bound inputs are then checked once more, so nothing that
        expired or changed meanwhile reaches the hardware.
        """
        engine, session, batch = self.engine, self.session, job.batch
        drift = self._batch_drift(job)
        if drift:
            # Its writes would land where the plan does not expect them: never run it.
            failure = OpOutcome("failed", error=drift)
            engine.complete_batch(
                batch.batch_id, dict.fromkeys(batch.op_ids, failure), session.now()
            )
            for op in batch.ops:
                self.errors[op.op_id] = engine.failure_reason(op.op_id)
            return False
        self._sync_inputs(batch)
        fingerprint = self._fingerprint(batch)
        freshness = session.freshness
        if freshness.admits(fingerprint):
            freshness.claim(fingerprint)
        elif self.pool.in_flight:
            return None
        else:
            # Spoiled until the new session is up: a failed recreate leaves nothing to reuse.
            freshness.spoil()
            self._sync_inputs(batch, every_target=True)
            fingerprint = self._fingerprint(batch)
            if self.remote is None:
                session.recreate(session.backend, fingerprint)
            # Worker processes set their own sessions up again: the epoch tells them to.
            freshness.recreated(fingerprint)
            self.recreated += 1
            # Recreating may have taken a while, or changed the database.
            self._sync_inputs(batch, every_target=True)
            if self._fingerprint(batch) != fingerprint:
                # The session was set up with settings changed meanwhile: set it up again.
                freshness.spoil()
                return self._withdraw_one(batch, spend_attempt=True)
        now = session.now()
        if not engine.batch_bound_inputs_valid(batch.batch_id, now):
            changed = engine.batch_inputs_changed(batch.batch_id)
            return self._withdraw_one(batch, spend_attempt=changed)
        job.latest_start = engine.batch_latest_start(batch.batch_id)
        # A key never seen is expected absent, so one that appears is a change too.
        seen = session.last_revisions
        upstream = self._upstream(engine.batch_relevant_reads(batch.batch_id))
        job.expected = tuple(sorted((key, seen.get(key, (False, 0))) for key in upstream))
        job.expected_hw = tuple(
            (key, seen.get(key, (False, 0))) for key in sorted(self._hw_keys(batch))
        )
        if self.remote is not None:
            job.request = self._request(job, fingerprint)
            job.write_baseline = {
                key: seen.get(key, (False, 0)) for op in batch.ops for key in op.writes
            }
        return True

    @staticmethod
    def _batch_drift(job: _Job) -> str:
        """Why some op of ``job`` would publish elsewhere than planned, or ``""``."""
        return next((d for op in job.batch.ops if (d := _drift(op, job.task_cls))), "")

    def _hw_keys(self, batch: Batch) -> set[ParamKey]:
        """The hardware settings of the batch's own targets and their qubits."""
        sync = self.session.freshness.hardware_sync_params
        sites = {site for op in batch.ops for site in (*op.sites, *op.qubits)}
        return {(site, name) for site in sites for name in sync}

    def _withdraw_one(self, batch: Batch, *, spend_attempt: bool) -> bool:
        engine = self.engine
        engine.cancel(batch.batch_id, self.session.now(), spend_attempt=spend_attempt)
        for op in batch.ops:
            if engine.status(op.op_id) == "failed":
                self.errors[op.op_id] = engine.failure_reason(op.op_id)
        return False

    def _upstream(self, keys: Iterable[ParamKey]) -> set[ParamKey]:
        """``keys`` and, transitively, everything their stored values were computed from."""
        reachable: set[ParamKey] = set()
        pending = list(keys)
        while pending:
            key = pending.pop()
            if key in reachable:
                continue
            reachable.add(key)
            record = self.session.store.current(key)
            if record is not None:
                pending.extend(record.dependency_versions)
        return reachable

    def _sync_inputs(self, batch: Batch, *, every_target: bool = False) -> None:
        """Read from the database the batch's inputs, everything they were computed from,
        and the hardware settings of its own targets (of every target when
        ``every_target``), so a change anywhere upstream invalidates what the batch would
        read, and a changed setting the session."""
        session = self.session
        project_id = session.project_id
        if project_id is None:
            return
        reachable = self._upstream(key for op in batch.ops for key in op.reads)
        reachable.update(self.hw_sync_keys if every_target else self._hw_keys(batch))
        wanted: dict[str, set[str]] = {}
        for site, name in reachable:
            wanted.setdefault(site, set()).add(name)
        session.sync_sites(project_id, {site: frozenset(names) for site, names in wanted.items()})

    def _read(self, expected: Iterable[tuple[ParamKey, tuple[bool, int]]]) -> _Snapshot | None:
        """Read the ``expected`` keys from the database (read only): what it holds for them,
        or ``None`` when one is no longer in its expected ``(present, revision)`` state."""
        session = self.session
        return read_snapshot(session.state_store, session.project_id, session.chip_id, expected)

    def _fingerprint(self, batch: Batch) -> SessionFingerprint:
        session = self.session
        seen = session.last_revisions
        revisions = tuple(sorted((key, seen[key]) for key in self.hw_sync_keys if key in seen))
        duration = content_key(batch.ops[0].run_value("readout_duration"))
        return SessionFingerprint(session.chip_id, batch.mode, duration, self.targets, revisions)

    def _job(self, batch: Batch) -> _Job:
        session, first = self.session, batch.ops[0]
        writes = _Writes()
        job: _Job | None = None

        def before_run(stage: BeforeRunStage) -> None:
            if job is not None:
                self._before_run(job, stage)

        def verify() -> None:
            drift = self._batch_drift(job) if job is not None else ""
            if drift:
                raise RuntimeError(f"not written: {drift}")

        context = TaskRunContext(
            username=session.username,
            execution_id=self.record.execution_id,
            qids=[op.sites[0] for op in batch.ops],
            calib_dir=session.calib_dir,
            history_recorder=_GuardedHistory(session.history, self.cancellation, writes),
            update_calibration_parameters=first.update_params,
            calibration_state=_GuardedStore(
                session.state_store, self.cancellation, writes, verify=verify
            ),
            before_run=before_run,
        )
        context.set_upstream_task_ids_by_qid(session.last_task_ids)
        task_cls = session.task_registry[first.task_name]
        plan_invocations(
            context,
            task_cls,
            {
                op.sites[0]: call_invocation(
                    op.step_id, op.call_id, self.plan_digest, op.task_params(), op.update_params
                )
                for op in batch.ops
            },
        )
        # Concurrent batches never share a record; only their own results are merged back.
        # The copy starts without the calibration data the run collected so far, which only
        # grows and which the batch neither reads nor persists, so a batch costs the same
        # however many came before it.
        record = (
            ExecutionRecord(
                deepcopy(
                    self.record.state.model_copy(
                        update={"calib_data": CalibDataModel(qubit={}, coupling={})}
                    )
                ),
                self.record.repository,
                backend=self.record.backend,
                qids=self.record.qids,
            )
            if self.pool.max_workers > 1 or self.remote is not None
            else self.record
        )
        job = _Job(batch, task_cls, context, record, writes)
        for op in batch.ops:
            site = op.sites[0]
            held = _calib_section(self.record, site).get(site)
            job.prior[site] = dict(held) if held is not None else None
        return job

    def _before_run(self, job: _Job, stage: BeforeRunStage) -> None:
        """Called by V1 before the backend's pre-measurement checks, then right before it
        touches the hardware: never once the run was interrupted, nor once a bound input
        would expire before its acquisition ends (resolving the inputs, preparing the run,
        and the backend's checks may each have taken a while).

        Under the cancellation lock, so a run interrupted meanwhile sees the batch either
        refused here or already measuring."""
        with self.cancellation.lock:
            if self.cancellation.event.is_set():
                raise RuntimeError("run cancelled")
            if job.latest_start is not None and self.session.now() >= job.latest_start:
                job.expired = True
                raise RuntimeError("inputs expired before measurement")
            # A task changed since the batch started (while the session was set up, say).
            drift = self._batch_drift(job)
            if drift:
                raise RuntimeError(f"not measured: {drift}")
            if stage == "measure":
                job.started_hardware = True

    def _execute(self, job: _Job) -> _Done:
        """Run one batch on V1's task runner (on a worker thread with several workers), with
        its inputs pinned to the snapshot checked here; nothing once the run was interrupted,
        the database moved past what it was bound to, or a bound input would expire."""
        ops, first = job.batch.ops, job.batch.ops[0]
        backend, runner = self.session.backend, job.context.runner
        done = _Done(job)
        if self.cancellation.event.is_set():
            return done
        try:
            if self._read(job.expected_hw) is None:
                done.hw_stale = True
                return done
            snapshot = self._read(job.expected)
            if snapshot is None:
                done.stale = True
                return done
            task = job.task_cls(params=first.task_params())
            if job.latest_start is not None and self.session.now() >= job.latest_start:
                done.expired = True
                return done
            with self.provider.pinned(snapshot):
                if len(ops) == 1:
                    _, result = runner.execute(task, backend, first.sites[0], job.record)
                    done.results = {first.sites[0]: result}
                else:
                    qids = [op.sites[0] for op in ops]
                    _, results = runner.execute_batch(task, backend, qids, job.record)
                    done.results = dict(results)
        except TaskPersistenceError as err:
            # Targets the batch completed before the failure keep their results.
            done.error, done.results = err, dict(err.results)
        except Exception as err:
            done.error = err
        done.outputs = task_outputs(job.context, job.task_cls, (op.sites[0] for op in ops))
        done.expired, done.started_hardware = job.expired, job.started_hardware
        return done

    def _request(self, job: _Job, fingerprint: SessionFingerprint) -> DaskBatchRequest:
        """What a worker process needs to run ``job``, read now on the driver's thread,
        with a fence of its own; the fence is released when building it fails."""
        remote = self.remote
        if remote is None:
            raise RuntimeError(f"batch {job.batch.batch_id} has no worker process to run on")
        # Made only now, as the batch is sent: a batch refused or withdrawn before holds none.
        fence_path = job.fence_path = remote.fence_path()
        try:
            return self._built_request(job, fingerprint, fence_path, remote)
        except BaseException:
            remote.release(fence_path)
            raise

    def _built_request(
        self,
        job: _Job,
        fingerprint: SessionFingerprint,
        fence_path: str,
        remote: RemoteBatchExecutor,
    ) -> DaskBatchRequest:
        # v2_dask builds on this module, so it is imported where it is needed.
        from qdash.workflow.engine.v2_dask import DaskBatchRequest, PlannedOp

        session, batch, first = self.session, job.batch, job.batch.ops[0]
        # The worker's clock is not the session's: the deadline is wall-clock time.
        left = None if job.latest_start is None else job.latest_start - session.now()
        return DaskBatchRequest(
            batch_id=batch.batch_id,
            mode=batch.mode,
            task_name=first.task_name,
            sites=tuple(op.sites[0] for op in batch.ops),
            op_ids=batch.op_ids,
            task_params=first.task_params(),
            update_params=first.update_params,
            fingerprint=fingerprint,
            session_id=session.session_id,
            session_epoch=session.freshness.epoch,
            session_reuse=session.freshness.policy,
            fence_path=fence_path,
            expected=job.expected,
            expected_hw=job.expected_hw,
            execution_id=self.record.execution_id,
            username=session.username,
            chip_id=session.chip_id,
            project_id=session.project_id,
            calib_dir=session.calib_dir,
            upstream_task_ids=dict(session.last_task_ids),
            execution_state=job.record.state,
            deadline=None if left is None else time.time() + left,
            worker_factory=remote.worker_factory,
            planned=tuple(PlannedOp.of(op) for op in batch.ops),
            plan_digest=self.plan_digest,
        )

    def _execute_remote(self, job: _Job) -> _Done:
        """Run one batch in a worker process of the session's ``batch_executor``, which
        reads the database states it is bound to and measures with a session of its own;
        nothing once the run was interrupted. A worker that died, or a batch started twice,
        comes back as an ambiguous outcome, never as a retry."""
        done = _Done(job)
        remote, request = self.remote, job.request
        if remote is None or request is None:
            return done
        sent = self._send(remote, request, done)
        if sent is None:
            return done
        try:
            # Followed without the session's lock: a worker found never to end meanwhile
            # is recorded at once.
            outcome = remote.outcome(request, sent.future)
        except Exception as err:
            # The batch's outcome is unknown here: fail closed, as for a lost one.
            logger.exception("Batch %s was lost track of", request.batch_id)
            job.lost = True
            # Nor is it known whether its worker ended: the session runs nothing more until
            # an operator confirmed it did.
            self.session.hold_unconfirmed_worker(
                request.batch_id, f"{type(err).__name__}: {err}", request.fence_path
            )
            done.error = RemoteBatchError(f"{type(err).__name__}: {err}", ambiguous=True)
            done.started_hardware = True
            return done
        self.worker_runs.append(
            WorkerRun(
                request.batch_id, request.op_ids, outcome.worker_pid, outcome.session_recreated
            )
        )
        if outcome.lost:
            # Its outcome never came back: every write it was planned to make may have
            # landed (see _hold_unverified).
            job.lost = True
        else:
            job.writes.attempted = {site: dict(names) for site, names in outcome.attempted.items()}
            job.writes.applied = dict(outcome.applied)
        job.remote_calib = outcome.calib_data
        task_type = job.task_cls.task_type
        done.results = {
            op.site: TaskExecutionResult(
                task_name=request.task_name,
                task_type=task_type,
                qid=op.site,
                success=op.success,
                message=op.message,
                task_id=op.task_id,
                published=op.published,
                calibration_write=op.calibration_write,
            )
            for op in outcome.ops
        }
        done.outputs = {site: (task_id, {}) for site, task_id in outcome.recorded_task_ids.items()}
        done.outputs.update(
            {op.site: (op.task_id, dict(op.output_parameters)) for op in outcome.ops}
        )
        if outcome.error_type is not None:
            message = f"{outcome.error_type}: {outcome.error_message}"
            done.error = RemoteBatchError(message, ambiguous=outcome.ambiguous)
        done.expired, done.stale, done.hw_stale = outcome.expired, outcome.stale, outcome.hw_stale
        done.started_hardware = outcome.started_hardware
        return done

    def _send(
        self, remote: RemoteBatchExecutor, request: DaskBatchRequest, done: _Done
    ) -> _Sent | None:
        """Send ``request``, unless the run was interrupted or a worker process was never
        seen to end: decided and sent under the session's lock that records such a worker,
        so none is recorded between the decision and the send. ``None`` when it was not
        sent, ``done`` then telling why."""
        with self.session.admitting(request) as admitted:
            if self.cancellation.event.is_set():
                return None
            if admitted:
                try:
                    future = remote.submit(request)
                except Exception as err:
                    # Never sent: a failure before the hardware, its fence already released.
                    logger.exception("Batch %s could not be sent", request.batch_id)
                    message = f"{type(err).__name__}: {err}"
                    done.error = RemoteBatchError(message, ambiguous=False)
                    return None
                return _Sent(future)
        # Handed over just before a worker was found never to end: never sent.
        try:
            remote.revoke(request.fence_path)
        except Exception:
            logger.exception("Batch %s was not revoked", request.batch_id)
        finally:
            remote.release(request.fence_path)
        done.withheld = True
        return None

    def _merge(self, job: _Job) -> None:
        """Merge only what this batch produced into the shared execution record."""
        if job.record is not self.record:
            remote = job.remote_calib
            self.record.merge_calib_data(
                remote if remote is not None else job.context.state.calib_data
            )

    def _complete(self, done: _Done) -> None:
        """Report a finished batch to the engine: one that never measured is withdrawn;
        otherwise each op ends as its V1 result says, publishing the values and revisions
        its write stored, with no further read."""
        engine, session, job = self.engine, self.session, done.job
        batch, now, error = job.batch, session.now(), done.error
        if done.expired or done.withheld:
            # Never measured: its ops are admitted again with what is valid now.
            engine.cancel(batch.batch_id, now)
            return
        if done.stale or done.hw_stale:
            # The database changed while it waited: load the change, then admit it again,
            # on a session set up again when a hardware setting changed.
            if done.hw_stale:
                session.freshness.spoil()
            self._sync_inputs(batch)
            self._withdraw_one(batch, spend_attempt=True)
            return
        if done.started_hardware:
            self.batches += 1
        self._merge(job)
        self._note_results(done)
        if error is not None and ends_batch(error):
            # The device state is unknown: quarantine, never replay.
            self._quarantine(job, f"ambiguous: {error!r}")
            return
        outcomes: dict[str, OpOutcome] = {}
        for op in batch.ops:
            result = done.results.get(op.sites[0])
            # A target that completed stands even when the batch failed after it (a later
            # target's persistence): it was measured and its result persisted.
            if result is None or not result.success:
                fallback = repr(error) if error is not None else "no result"
                message = result.message if result is not None and result.message else fallback
                outcomes[op.op_id] = OpOutcome("failed", error=message)
                continue
            outcomes[op.op_id] = _published(op, result, session.last_units)
        engine.complete_batch(batch.batch_id, outcomes, now)
        failed = False
        for op in batch.ops:
            if engine.status(op.op_id) != "succeeded":
                failed = True
                self.errors[op.op_id] = engine.failure_reason(op.op_id)
                self._hold_unverified(job, op)
                self._restore_record(job, op)
                continue
            # The store now holds what the database stored, at these revisions.
            result = done.results[op.sites[0]]
            written = result.calibration_write
            for key, revision in outcomes[op.op_id].revisions.items():
                session.last_revisions[key] = (True, revision)
                # Calibrated again and verified: a lost write before no longer matters.
                session.lost_writes.pop(key, None)
                if written is not None:
                    session.last_units[key] = _parts(written.updated_values.get(key[1]))[1]
        if error is not None and not failed:
            # Raised after every target completed (the execution record, say): nothing to
            # fail, but the run did not end cleanly.
            logger.warning("Batch %s completed, then raised: %r", batch.batch_id, error)
        if (failed or error is not None) and done.started_hardware:
            session.freshness.spoil()

    def _note_results(self, done: _Done) -> None:
        """Keep the task ID of each op of ``done`` that V1 recorded, and the outputs of
        each one that succeeded, for the run's summary. A recorded task result, failed or
        not, is the upstream of its target's next one (``last_task_ids``)."""
        for op in done.job.batch.ops:
            site = op.sites[0]
            result = done.results.get(site)
            recorded_id, outputs = done.outputs.get(site, ("", {}))
            task_id = result.task_id if result is not None and result.task_id else recorded_id
            if task_id:
                self.task_ids[op.op_id] = task_id
                self.session.last_task_ids[site] = task_id
            if result is not None and result.success:
                self.outputs[op.op_id] = dict(outputs)

    def _hold_unverified(self, job: _Job, op: TaskRun) -> None:
        """Hold what ``op``'s write stored, as invalid, since the op did not succeed: an
        acknowledged write at the revisions it reported; an unacknowledged one is suspected
        and read back now (or by the next read, if this one fails)."""
        session, site = self.session, op.sites[0]
        by = f"{op.op_id}: written but not verified"
        if job.lost:
            self._hold_lost(job, op, by)
            return
        written = job.writes.applied.get(site)
        if written is not None:
            for name in sorted(written.updated_values):
                session.hold_unverified(
                    (site, name),
                    written.updated_values[name],
                    written.revisions.get(name, 0),
                    by=by,
                )
            return
        attempted = job.writes.attempted.get(site)
        if attempted is None or session.project_id is None:
            return
        session.suspect({(site, name): task_id for name, task_id in attempted.items()}, by=by)
        try:
            session.sync_sites(session.project_id, {site: frozenset(attempted)})
        except Exception:
            logger.exception("The unacknowledged write of %s was not read back", op.op_id)

    def _hold_lost(self, job: _Job, op: TaskRun, by: str) -> None:
        """Hold every write ``op`` was planned to make, in a batch whose outcome was lost
        (its worker no longer runs, so nothing lands later), as unverified: any revision
        past the one seen when it was sent, now or at any later read."""
        session, project_id = self.session, self.session.project_id
        if project_id is None or not op.writes:
            return
        for key in op.writes:
            session.lost_writes[key] = (by, job.write_baseline.get(key, (False, 0)))
        sites: dict[str, set[str]] = {}
        for site, name in op.writes:
            sites.setdefault(site, set()).add(name)
        try:
            session.sync_sites(project_id, {s: frozenset(names) for s, names in sites.items()})
        except Exception:
            logger.exception("The lost writes of %s were not read back", op.op_id)

    def _restore_record(self, job: _Job, op: TaskRun) -> None:
        """Put back what the run's execution record held for ``op``'s parameters before
        its batch: an op that did not succeed (a history V1 could not record, say) leaves
        no value there, though V1 merged it in first."""
        site = op.sites[0]
        if site not in job.prior:
            return
        section, previous = _calib_section(self.record, site), job.prior[site]
        if previous is None:
            section.pop(site, None)
        else:
            section[site] = dict(previous)

    def _quarantine(self, job: _Job, reason: str) -> None:
        engine, batch = self.engine, job.batch
        before = set(engine.tracker.quarantined)
        engine.complete_batch(batch.batch_id, {}, self.session.now(), ambiguous=True)
        for op in batch.ops:
            self.errors[op.op_id] = reason
            self._hold_unverified(job, op)
            self._restore_record(job, op)
        self._note_quarantine(tuple(sorted(engine.tracker.quarantined - before)), reason)
        self.session.freshness.spoil()

    def _abandon(self, jobs: Sequence[_Job], error: BaseException) -> None:
        """End batches whose measurement was interrupted: quarantine their resources, fail
        their V1 runs still recorded as running, and spoil the backend session."""
        for job in jobs:
            self._merge(job)
            if self.engine.status(job.batch.ops[0].op_id) == "running":
                self._quarantine(job, f"interrupted: {error!r}")
            self._fail_running(job, error)

    def _fail_running(self, job: _Job, error: BaseException) -> None:
        """Fail ``job``'s V1 runs still recorded as running (none twice)."""
        failure = error if isinstance(error, Exception) else RuntimeError(f"interrupted: {error!r}")
        try:
            job.context.runner.fail_running_tasks(
                job.task_cls.name,
                job.task_cls.task_type,
                [op.sites[0] for op in job.batch.ops],
                failure,
                job.record,
                backend=self.session.backend,
            )
        except Exception:
            logger.exception("Interrupted runs of %s were not recorded", job.task_cls.name)

    def _note_quarantine(self, resources: tuple[str, ...], reason: str) -> None:
        if not resources:
            return
        event = {"resources": list(resources), "reason": reason, "store_time": self.session.now()}

        def append(model: ExecutionModel) -> None:
            existing = model.note.get(QUARANTINE_NOTE_KEY)
            events = list(existing) if isinstance(existing, list) else []
            model.note[QUARANTINE_NOTE_KEY] = [*events, event]

        record = self.record
        try:
            updated = record.repository.update_with_optimistic_lock(
                execution_id=record.execution_id,
                update_func=append,
                initial_model=record.to_datamodel(),
            )
        except Exception:
            logger.exception("Quarantine of %s was not noted on the execution", resources)
            return
        record.state.note.extra[QUARANTINE_NOTE_KEY] = deepcopy(
            updated.note.get(QUARANTINE_NOTE_KEY)
        )

    def summary(self) -> V2RunSummary:
        engine = self.engine
        return V2RunSummary(
            status_counts=engine.counts(),
            failed_ops=tuple(
                op.op_id for op in engine.ops() if engine.status(op.op_id) in UNSUCCESSFUL
            ),
            errors=dict(self.errors),
            quarantined_resources=tuple(sorted(engine.tracker.quarantined)),
            batches_executed=self.batches,
            peak_concurrency=self.peak,
            sessions_recreated=self.recreated,
            worker_runs=tuple(self.worker_runs),
            op_results=tuple(self._op_result(op) for op in engine.ops() if not op.is_barrier),
        )

    def _op_result(self, op: TaskRun) -> V2OpResult:
        engine = self.engine
        status = engine.status(op.op_id)
        succeeded = status == "succeeded"
        return V2OpResult(
            op_id=op.op_id,
            step_id=op.step_id,
            call_id=op.call_id,
            task_name=op.task_name,
            site=op.sites[0],
            status=status,
            task_id=self.task_ids.get(op.op_id, ""),
            output=self.outputs.get(op.op_id, {}) if succeeded else {},
            error="" if succeeded else self.errors.get(op.op_id) or engine.failure_reason(op.op_id),
        )


def _published(
    op: TaskRun, result: TaskExecutionResult, units: Mapping[ParamKey, Any]
) -> OpOutcome:
    """The outcome of ``op``, whose V1 run succeeded: every parameter its write stored, with
    its revision (nothing for a run that published nothing).

    Every name written is reported, planned or not, so the engine fails an op that wrote an
    undeclared parameter. A name stored in another unit than ``units`` last saw is
    ``relabeled``: a change, whatever the number.
    """
    write = result.calibration_write
    if not result.published or write is None:
        return OpOutcome("succeeded")
    site = op.sites[0]
    published: dict[ParamKey, Any] = {}
    revisions: dict[ParamKey, int] = {}
    relabeled: set[ParamKey] = set()
    for name in sorted(write.updated_values):
        key = (site, name)
        published[key], unit, _ = _parts(write.updated_values[name])
        revisions[key] = write.revisions.get(name, 0)
        if key in units and units[key] != unit:
            relabeled.add(key)
    return OpOutcome(
        "succeeded", published=published, revisions=revisions, relabeled=frozenset(relabeled)
    )


def _calib_section(record: ExecutionRecord, site: str) -> dict[str, dict[str, Any]]:
    """The calib_data section of ``record`` a target's parameters are in."""
    calib = record.calib_data
    return calib.coupling if TargetId(site).kind == "coupling" else calib.qubit


class Publication(Protocol):
    """What an op was planned to publish: a :class:`~qdash.workflow.v2.TaskRun`, or its
    record sent to a worker process."""

    @property
    def op_id(self) -> str: ...

    @property
    def sites(self) -> tuple[str, ...]: ...

    @property
    def update_params(self) -> bool: ...

    @property
    def writes(self) -> frozenset[ParamKey]: ...

    @property
    def output_writes(self) -> tuple[tuple[str, tuple[ParamKey, ...]], ...]: ...


def publication_drift(op: Publication, task_cls: type[BaseTask]) -> str:
    """Why ``op`` would publish elsewhere than it was planned to, or ``""``.

    The task's outputs decide where V1 stores them, so an ``output_spec`` that changed
    since planning would write parameters the plan, and every op ordered by it, does not
    know of. An op that only measures publishes nothing and cannot drift.
    """
    if not op.update_params:
        return ""
    site = op.sites[0]
    try:
        current = {
            name: frozenset(
                key for ref in output_refs(task_cls, name) for key in resolve_param(site, ref)
            )
            for name in task_cls.output_spec
        }
    except ValueError as err:
        return f"{op.op_id}: {task_cls.name} publishes nowhere valid: {err}"
    keys = set().union(*current.values())
    if keys != op.writes:
        added, removed = sorted(keys - op.writes), sorted(op.writes - keys)
        return (
            f"{op.op_id}: {task_cls.name} publishes elsewhere than planned: undeclared "
            f"{added}, no longer published {removed}"
        )
    # The same parameters, each from the output it was planned to come from.
    planned = {name: frozenset(refs) for name, refs in op.output_writes}
    if op.output_writes and planned != current:
        moved = sorted(
            n for n in planned.keys() | current.keys() if planned.get(n) != current.get(n)
        )
        return f"{op.op_id}: {task_cls.name} publishes its outputs {moved} elsewhere than planned"
    return ""


_drift = publication_drift
