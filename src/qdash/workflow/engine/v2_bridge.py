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
from collections import deque
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final, Literal, Protocol

from pydantic import BaseModel
from typing_extensions import override

from qdash.datamodel.task import CalibDataModel
from qdash.plugin_sdk import TaskTypes
from qdash.repository.calibration_state import BulkRevisionReader, CalibrationTarget
from qdash.workflow.calibtasks import backend_tasks
from qdash.workflow.engine.execution.record import ExecutionRecord
from qdash.workflow.engine.task.context import TaskRunContext
from qdash.workflow.engine.task.errors import ends_batch
from qdash.workflow.engine.task.results.history_recorder import TaskHistoryRecorder
from qdash.workflow.engine.task.types import TaskPersistenceError
from qdash.workflow.engine.worker_pool import WorkerPool
from qdash.workflow.v2 import (
    Engine,
    HardwareProfile,
    ParamStore,
    TargetId,
    WavefrontPolicy,
    device_from_backend,
)
from qdash.workflow.v2.adapter import output_refs
from qdash.workflow.v2.engine import UNSUCCESSFUL, OpOutcome
from qdash.workflow.v2.model import content_key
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
    from qdash.workflow.engine.task.types import TaskExecutionResult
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
    "V2ExecutionSession",
    "V2RunSummary",
    "validate_plan",
]

logger = logging.getLogger(__name__)

QUARANTINE_NOTE_KEY: Final = "v2_quarantine"
MAX_UNVERIFIED_TASKS_PER_KEY: Final = 64
"""How many writes that did not succeed are remembered per parameter (the oldest go)."""
"""Execution note key under which the quarantine events of V2 runs are listed."""

SessionReusePolicy = Literal["none", "safe"]
"""``none`` recreates the backend session between batches; ``safe`` reuses it while its
freshness invariants hold (see :class:`SessionFreshness`)."""

_UNBOUND: Final = object()


def _value(item: object) -> Any:
    """A stored or reported parameter's value; a legacy entry may be a bare value."""
    if isinstance(item, BaseModel):
        return item.model_dump().get("value")
    if isinstance(item, dict):
        return item.get("value")
    return item


def _task_id(item: object) -> str | None:
    """The task-result ID a stored or reported parameter carries, if any."""
    if isinstance(item, BaseModel):
        item = item.model_dump()
    found = item.get("task_id") if isinstance(item, dict) else None
    return found if isinstance(found, str) and found else None


def _unit(item: object) -> Any:
    """A stored or reported parameter's unit; ``None`` for a bare value or none given."""
    if isinstance(item, BaseModel):
        return item.model_dump().get("unit")
    if isinstance(item, dict):
        return item.get("unit")
    return None


# --- What tasks read ---------------------------------------------------------------


class TaskResultProvider(Protocol):
    """Where the recorded input and run parameters of earlier measurements come from,
    by task-result ID (a database, for QDash); asked only for the IDs a task looks up."""

    def get_task_result_parameters(self, task_id: str) -> TaskResultParameters | None: ...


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


def _only(read: _Read, names: frozenset[str] | None) -> _Read:
    """``read`` restricted to ``names`` (all of it for None)."""
    if names is None:
        return read
    data = {name: value for name, value in read[0].items() if name in names}
    return data, {name: read[1].get(name, 0) for name in data}


def _read_targets(
    store: RevisionedCalibrationStateStore,
    project_id: str,
    chip_id: str,
    wanted: Mapping[str, frozenset[str] | None],
) -> dict[str, _Read | None]:
    """Each qubit and coupling of ``wanted`` with its stored parameters and revisions, as
    ``read_parameters_with_revisions`` reads them: only its wanted names (every name for
    None), or None when the target is absent. Other sites are left out.

    A store that reads many targets together reads each target type in one call, for the
    names any of its sites wants; any other store is read site by site.
    """
    qubits = [site for site in wanted if TargetId(site).kind == "qubit"]
    couplings = [site for site in wanted if TargetId(site).kind == "coupling"]
    found: dict[str, _Read | None] = {}
    for kind, sites in (("qubit", qubits), ("coupling", couplings)):
        if not sites:
            continue
        if isinstance(store, BulkRevisionReader):
            every = any(wanted[site] is None for site in sites)
            names = None if every else sorted({n for site in sites for n in wanted[site] or ()})
            many = store.read_many_parameters_with_revisions(
                project_id=project_id, chip_id=chip_id, target_type=kind, qids=sites, names=names
            )
            for site in sites:
                read = many.get(site)
                found[site] = None if read is None else _only(read, wanted[site])
            continue
        for site in sites:
            site_names = wanted[site]
            found[site] = store.read_parameters_with_revisions(
                CalibrationTarget(project_id, chip_id, site, kind),
                None if site_names is None else sorted(site_names),
            )
    return found


# --- Plan checks -----------------------------------------------------------------


def validate_plan(plan: CalibrationPlan, task_registry: Mapping[str, type[BaseTask]]) -> None:
    """Refuse a plan V2 cannot run, before anything reaches the hardware.

    Every op other than a barrier must name a registered qubit or coupling task that is not
    MUX-level and run on exactly one target of its task's kind. An op that publishes must
    write its own target only: V1 stores every output of a task on the task's target, so an
    output planned for another one (a coupling task's ``qid_role="control"`` output) would
    land elsewhere in the database than in the scheduler.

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


def _targets(plan: CalibrationPlan) -> set[str]:
    return {site for op in plan.ops for site in (*op.qubits, *op.sites)}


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
    for the session to be free and recreates it.
    """

    policy: SessionReusePolicy = "none"
    hardware_sync_params: tuple[str, ...] = ("control_frequency", "readout_frequency")
    active: SessionFingerprint | None = field(default=None, init=False)
    spoiled: bool = field(default=False, init=False)

    def admits(self, fingerprint: SessionFingerprint) -> bool:
        if self.active is None:
            return True
        return self.policy == "safe" and not self.spoiled and fingerprint == self.active

    def claim(self, fingerprint: SessionFingerprint) -> None:
        if self.active is None:
            self.active = fingerprint

    def recreated(self, fingerprint: SessionFingerprint) -> None:
        self.active, self.spoiled = fingerprint, False

    def spoil(self) -> None:
        self.spoiled = True


def _recreate(backend: BaseBackend, fingerprint: SessionFingerprint) -> None:
    """Reconnect ``backend``; one whose session depends on ``fingerprint`` applies it in a
    ``recreate`` of its own."""
    backend.disconnect()
    backend.connect()


# --- Sessions --------------------------------------------------------------------


@dataclass(frozen=True)
class V2RunSummary:
    """What one :meth:`V2ExecutionSession.run` did."""

    status_counts: Mapping[str, int]
    failed_ops: tuple[str, ...]
    errors: Mapping[str, str]
    quarantined_resources: tuple[str, ...]
    batches_executed: int
    peak_concurrency: int
    sessions_recreated: int


class V2ExecutionSession:
    """Runs V2 plans on one backend with V1's task runner, keeping scheduling state across
    executions.

    The scheduler's store, quarantine (released only by :meth:`release_quarantine`), and
    clock carry over from one :meth:`run` to the next, and the session belongs to one
    project: ``project_id``, else the project of its first execution (``None``: unscoped,
    which may only measure). Up to ``max_workers`` non-conflicting batches run at once, on
    ``executor`` or worker threads; the backend must then be safe to use from several
    threads. With one worker, batches run inline.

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
        self.profile = profile or HardwareProfile("conservative")
        self.policy: Policy = policy or WavefrontPolicy()
        self.crosstalk = crosstalk
        self.max_workers = max_workers
        self.executor = executor
        self.freshness = SessionFreshness(session_reuse, tuple(hardware_sync_params))
        self.recreate = recreate
        self.store = ParamStore()
        self.last_revisions: dict[ParamKey, tuple[bool, int]] = {}
        """Each parameter's ``(present, data_revisions entry)`` as last read."""
        self.unverified: dict[ParamKey, str] = {}
        """Parameters a write that did not succeed may have reached, with why: the next
        read holds whatever revision landed as invalid (see :meth:`suspect`)."""
        self.unverified_tasks: dict[ParamKey, dict[str, str]] = {}
        """Per parameter, the task IDs of writes that did not succeed, with why: a value
        carrying one is held invalid whenever it lands, however late."""
        self.last_units: dict[ParamKey, Any] = {}
        """Each parameter's unit as last read or written: the store holds bare values, so a
        unit change (5 GHz to 5 MHz) is a change even when the number is the same."""
        self.quarantined: set[str] = set()
        self.engine: Engine | None = None
        self.last_task_ids: dict[str, str] = {}
        self._tracked: set[str] = set()
        self._unfinished = 0
        """Workers of an interrupted run still finishing: until they all have, the backend
        keeps that run's data provider and the session refuses to run."""
        self._unfinished_lock = threading.RLock()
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

    def sync(self, project_id: str, targets: Iterable[str], names: Iterable[str] = ()) -> None:
        """Bring the scheduler's store in line with the database for ``targets``.

        A parameter whose presence or revision differs from the one last seen (written,
        changed, or deleted by anyone, a legacy revision-0 one included) is committed again
        with its stored value and revision, or as missing. A changed value or unit
        invalidates what V2 computed from it; a value written again unchanged, in the same
        unit (a re-calibration to the same result), is only a new revision. One whose
        revision V2 already holds is left alone.
        ``names`` limits the read to those parameters.
        """
        self.sync_sites(project_id, dict.fromkeys(targets, frozenset(names) or None))

    def sync_sites(self, project_id: str, wanted: Mapping[str, frozenset[str] | None]) -> None:
        """:meth:`sync` each site of ``wanted`` for its names (every name for None).

        With a store that reads many targets together, all qubits are read in one query and
        all couplings in another, however many sites there are.
        """
        found = _read_targets(self.state_store, project_id, self.chip_id, wanted)
        known_by_site: dict[str, set[str]] = {}
        for site, name in (*self.last_revisions, *self.unverified, *self.unverified_tasks):
            known_by_site.setdefault(site, set()).add(name)
        for site in sorted(found):
            read = found[site]
            data, revisions = read if read is not None else ({}, {})
            known = known_by_site.get(site, set())
            site_names = wanted[site]
            if site_names is not None:
                known &= site_names
            for name in sorted({*data, *known}):
                key = (site, name)
                state = (name in data, revisions.get(name, 0))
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
                item = data.get(name)
                unit = _unit(item)
                relabeled = key in self.last_units and self.last_units[key] != unit
                self._commit_stored(
                    key, _value(item), state[1] if state[0] else None, relabeled=relabeled
                )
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
        """Hold what the database stores for ``key`` (``None``: nothing) at ``revision``.

        The read time is when V2 learned the value, never when it was calibrated, which a
        read does not tell (``calibrated_at`` stays unknown). Only a different value, or a
        value in another unit (``relabeled``), is a change for what was computed from the
        old one.
        """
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
        """Note that a write that did not succeed may have reached ``keys`` (each with the
        task ID its value carries), though the database never acknowledged it.

        A value carrying one of those task IDs is held invalid whenever it lands, even
        after a read that found the key unchanged; a value carrying another task ID is
        someone else's and is read as valid. Only for a write whose value carried no task
        ID does the next read hold whatever revision landed since as invalid."""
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
        task_id = _task_id(item)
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
        self._commit_stored(key, _value(item), revision)
        self.store.invalidate(key, by=by)
        self.last_revisions[key] = (True, revision)
        self.last_units[key] = _unit(item)

    def _check(self, plan: CalibrationPlan, execution_record: ExecutionRecord) -> None:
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

    def run(self, plan: CalibrationPlan, *, execution_record: ExecutionRecord) -> V2RunSummary:
        """Run ``plan`` and persist it on ``execution_record`` through V1's task runner.

        The execution's lifecycle (``start``, ``complete``, ``fail``) stays with the caller.

        Raises:
            ValueError: The plan cannot run (see :func:`validate_plan`), or the execution is
                on another chip or in another project than the session, or has no project
                and the plan publishes calibration. Nothing reaches the hardware then.
        """
        with self._unfinished_lock:
            if self._unfinished:
                raise RuntimeError("abandoned workers from an interrupted run are still finishing")
        self._check(plan, execution_record)
        project_id = execution_record.project_id
        self._bound, self._project = True, project_id
        if project_id is not None:
            self.sync(project_id, self._tracked | _targets(plan))
        engine = Engine(
            self.device,
            self.profile,
            store=self.store,
            crosstalk=self.crosstalk,
            max_events=10_000,
            # One backend session serves the whole chip in one mode at a time.
            serial_modes=True,
        )
        engine.tracker.quarantined.update(self.quarantined)
        self.engine = engine
        backend = self.backend
        previous = backend._calibration_data_provider
        provider = StoreCalibrationDataProvider(
            self.state_store, project_id, self.chip_id, self.task_result_provider
        )
        driver = _Driver(self, engine, execution_record, sorted(_targets(plan)), provider)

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
            driver.report_unsuccessful()
            self._restore_when_finished(driver.abandoned, driver.settle, restore)
        return driver.summary()


# --- Cancellation ----------------------------------------------------------------


class _Cancellation:
    """Set when a run is interrupted: from then on, a worker may only finish a write it
    had already started. ``lock`` is held only for these checks, never across a write."""

    def __init__(self) -> None:
        self.event = threading.Event()
        self.owner = threading.get_ident()
        self.lock = threading.Lock()

    def refuses(self, persisting: bool) -> bool:
        return self.event.is_set() and threading.get_ident() != self.owner and not persisting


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
    one."""

    def __init__(
        self, inner: TaskHistoryRecorder, cancellation: _Cancellation, writes: _Writes
    ) -> None:
        super().__init__(
            inner.task_result_history_repo, inner.chip_history_repo, inner.provenance_recorder
        )
        self._cancellation = cancellation
        self._writes = writes

    def _check(self) -> None:
        if self._cancellation.refuses(self._writes.persisting):
            raise RuntimeError("run cancelled")

    @override
    def record_task_result(
        self, task: BaseTaskResultModel, execution_model: ExecutionModel
    ) -> None:
        self._check()
        super().record_task_result(task, execution_model)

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
        attempted.update({name: _task_id(item) for name, item in parameters.items()})
        written = self.inner.apply_parameters(target, parameters, options)
        if written.applied:
            self.writes.applied[target.qid] = written
        return written

    def delete_parameter(
        self, target: CalibrationTarget, name: str, options: CalibrationWriteOptions
    ) -> CalibrationWriteResult:
        self._begin()
        return self.inner.delete_parameter(target, name, options)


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


@dataclass
class _Done:
    job: _Job
    results: dict[str, TaskExecutionResult] = field(default_factory=dict)
    error: Exception | None = None
    expired: bool = False
    stale: bool = False
    hw_stale: bool = False
    started_hardware: bool = False


class _Driver:
    """One run: dispatch, execute on V1, report back, until nothing more can run."""

    def __init__(
        self,
        session: V2ExecutionSession,
        engine: Engine,
        record: ExecutionRecord,
        targets: Sequence[str],
        provider: StoreCalibrationDataProvider,
    ) -> None:
        self.session = session
        self.engine = engine
        self.record = record
        self.targets = tuple(targets)
        self.provider = provider
        sync = session.freshness.hardware_sync_params
        self.hw_sync_keys = tuple((site, name) for site in self.targets for name in sync)
        """The hardware settings of every target, which configure the backend session."""
        self.pool: WorkerPool[_Done] = WorkerPool(session.max_workers, session.executor)
        self.admitted: deque[_Job] = deque()
        self.running: dict[Future[_Done], _Job] = {}
        self.cancellation = _Cancellation()
        self.abandoned: list[Future[_Done]] = []
        self.unsettled: dict[Future[_Done], _Job] = {}
        self.errors: dict[str, str] = {}
        self.batches = 0
        self.peak = 0
        self.recreated = 0

    def drive(self) -> None:
        try:
            self._loop()
        except BaseException as err:
            # Interrupted or broken. First stop every worker that has not started writing;
            # then end what was still measuring, whose device state is unknown. A finished
            # job is settled now, and one still writing once it finished (see settle).
            with self.cancellation.lock:
                self.cancellation.event.set()
                self.unsettled = {
                    future: job
                    for future, job in self.running.items()
                    if future.done() or job.writes.persisting
                }
            self.session.freshness.spoil()
            measuring = [job for f, job in self.running.items() if f not in self.unsettled]
            if measuring:
                self._abandon(measuring, err)
            for future in [future for future in self.unsettled if future.done()]:
                self.settle(future)
            self.abandoned = list(self.running)
            self.running.clear()
            self._withdraw()
            self.pool.shutdown(wait=False)
            raise
        self.pool.shutdown()

    def settle(self, future: Future[_Done]) -> None:
        """Report a job of an interrupted run that finished: one that raised is abandoned,
        so neither its V1 runs nor its ops are left running."""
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

    def _loop(self) -> None:
        engine, session = self.engine, self.session
        while True:
            free = self.pool.free - len(self.admitted)
            if free > 0:
                for batch in engine.dispatch(session.policy, session.now(), max_batches=free):
                    self.admitted.append(self._job(batch))
            withdrew = False
            while self.admitted:
                started = self._start(self.admitted[0])
                if started is None:
                    break
                job = self.admitted.popleft()
                if not started:
                    # Its ops are ready again, to be admitted with what is valid now.
                    withdrew = True
                    continue
                self.running[self.pool.submit(lambda job=job: self._execute(job))] = job
                self.peak = max(self.peak, self.pool.in_flight)
            if not self.pool.in_flight:
                if self.admitted or withdrew:
                    continue
                return
            for future in self.pool.wait_any():
                job = self.running.pop(future)
                try:
                    done = future.result()
                except BaseException:
                    # Abandoned with the rest, once every worker was told to stop.
                    self.running[future] = job
                    raise
                self._complete(done)

    def _start(self, job: _Job) -> bool | None:
        """Prepare ``job`` to measure now: ``True`` to start it, ``False`` when it was
        withdrawn instead, ``None`` to wait for the backend session to be free.

        Its inputs, everything upstream of them, and the hardware settings of its own
        targets are read again from the database. A batch that needs a fresh session reads
        the hardware settings of every target, which the new session is set up with, before
        and after recreating it. Last, right before measuring, its bound inputs are checked
        once more, so an input or a setting that expired or changed meanwhile never reaches
        the hardware.

        Reading every target's settings only around a recreate keeps a dispatch's reads to
        its own batch: a setting of another target that changes is read, and the session
        set up again, before the first batch on that target measures.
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
            session.recreate(session.backend, fingerprint)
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
        session, project_id = self.session, self.session.project_id
        snapshot: _Snapshot = {}
        if project_id is None:
            return snapshot
        by_site: dict[str, dict[str, tuple[bool, int]]] = {}
        for (site, name), state in expected:
            by_site.setdefault(site, {})[name] = state
        found_by_site = _read_targets(
            session.state_store,
            project_id,
            session.chip_id,
            {site: frozenset(states) for site, states in by_site.items()},
        )
        for site, states in by_site.items():
            if site not in found_by_site:
                continue
            found = found_by_site[site]
            data, revisions = found if found is not None else ({}, {})
            if any((name in data, revisions.get(name, 0)) != s for name, s in states.items()):
                return None
            snapshot[site] = (data, frozenset(states))
        return snapshot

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
            if session.max_workers > 1
            else self.record
        )
        job = _Job(batch, session.task_registry[first.task_name], context, record, writes)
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
        """Run one batch on V1's task runner (on a worker thread with several workers).

        It does nothing once the run was interrupted, nor when, by the time a worker took
        it, the database no longer holds the session's hardware settings or what the batch
        was bound to, or, right before measuring, a bound input would expire before its
        acquisition ends. V1 then resolves the inputs from the snapshot checked here.
        """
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
        done.expired, done.started_hardware = job.expired, job.started_hardware
        return done

    def _merge(self, job: _Job) -> None:
        """Merge only what this batch produced into the shared execution record."""
        if job.record is not self.record:
            self.record.merge_calib_data(job.context.state.calib_data)

    def _complete(self, done: _Done) -> None:
        """Report a finished batch to the engine from what V1 did.

        A batch that never measured is withdrawn. Otherwise each op ends as its V1 result
        says, and what an op published is taken from the write V1 made: its values and
        revisions, as the database stored them, reach the scheduler's store and the
        revisions the session last saw, with no further read.
        """
        engine, session, job = self.engine, self.session, done.job
        batch, now, error = job.batch, session.now(), done.error
        if done.expired:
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
            if result.task_id:
                session.last_task_ids[op.sites[0]] = result.task_id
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
                if written is not None:
                    session.last_units[key] = _unit(written.updated_values.get(key[1]))
        if error is not None and not failed:
            # Raised after every target completed (the execution record, say): nothing to
            # fail, but the run did not end cleanly.
            logger.warning("Batch %s completed, then raised: %r", batch.batch_id, error)
        if (failed or error is not None) and done.started_hardware:
            session.freshness.spoil()

    def _hold_unverified(self, job: _Job, op: TaskRun) -> None:
        """Hold what ``op``'s write stored, if it wrote anything, as invalid: the op did
        not succeed, so neither a reader nor a later sync may take it as verified.

        A write the database acknowledged is held at the revisions it reported. One it
        never acknowledged (the connection dropped after it landed, say) is read back now
        for whatever landed; if that read fails too, the next one resolves it."""
        session, site = self.session, op.sites[0]
        by = f"{op.op_id}: written but not verified"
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

    def _withdraw(self) -> None:
        """Release the batches admitted but never started."""
        now = self.session.now()
        while self.admitted:
            self.engine.cancel(self.admitted.popleft().batch.batch_id, now)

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

    def report_unsuccessful(self) -> None:
        for op_id in self.engine.drain_unsuccessful():
            self.errors.setdefault(op_id, self.engine.failure_reason(op_id))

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
        )


def _published(
    op: TaskRun, result: TaskExecutionResult, units: Mapping[ParamKey, Any]
) -> OpOutcome:
    """The outcome of ``op``, whose V1 run succeeded: every parameter its write stored on
    its target, with the revision the write gave it; nothing for a run that published
    nothing (``update_params=False``, or a backend that stores nothing).

    Every name written is reported, planned or not, so the engine fails an op whose write
    reached a parameter the plan did not declare instead of leaving it unseen. A name
    stored in another unit than ``units`` last saw is ``relabeled``: a change, whatever
    the number, as when the database is read.
    """
    write = result.calibration_write
    if not result.published or write is None:
        return OpOutcome("succeeded")
    site = op.sites[0]
    published: dict[ParamKey, Any] = {}
    revisions: dict[ParamKey, int] = {}
    relabeled: set[ParamKey] = set()
    for name in sorted(write.updated_values):
        key, item = (site, name), write.updated_values[name]
        published[key] = _value(item)
        revisions[key] = write.revisions.get(name, 0)
        if key in units and units[key] != _unit(item):
            relabeled.add(key)
    return OpOutcome(
        "succeeded", published=published, revisions=revisions, relabeled=frozenset(relabeled)
    )


def _calib_section(record: ExecutionRecord, site: str) -> dict[str, dict[str, Any]]:
    """The calib_data section of ``record`` a target's parameters are in."""
    calib = record.calib_data
    return calib.coupling if TargetId(site).kind == "coupling" else calib.qubit


def _drift(op: TaskRun, task_cls: type[BaseTask]) -> str:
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
