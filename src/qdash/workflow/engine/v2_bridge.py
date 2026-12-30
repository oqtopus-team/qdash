"""Persist Workflow Core V2 runs the way QDash persists V1 executions.

The V2 core (:mod:`qdash.workflow.v2`) imports no database. This module connects it to QDash
through the two hooks V2 offers, which differ in what a failure means:

* :class:`QDashCommitSink` is V2's mandatory :class:`~qdash.workflow.v2.CommitSink`. Before a
  result is stored in the V2 :class:`~qdash.workflow.v2.ParamStore`, it saves the figures and
  raw data, writes the calibration parameters through the authoritative
  :class:`~qdash.repository.calibration_state.CalibrationStateStore`, and records the task
  result (and its W3C PROV-DM provenance) through :class:`TaskHistoryRecorder`. If any write
  fails, the targets already written are rolled back and it raises: V2 then stores nothing,
  fails the op, and blocks its dependents.
* :class:`QDashRunObserver` is a best-effort :class:`~qdash.workflow.v2.RunObserver`: it
  records failed, blocked, and ambiguous ops in the task history and quarantine events in the
  execution note.

:class:`HistoryTaskResultProvider` lets tasks look up the recorded parameters of earlier
results, also across process restarts; :func:`seed_store_from_chip` loads stored calibration,
with its provenance, units, and remaining TTL, into a V2 store. :class:`V2ExecutionSession`
keeps one V2 :class:`~qdash.workflow.v2.Runner` for a backend across executions, so its
quarantine, clock, and store carry over; :func:`run_v2_execution` runs one plan through one.

Every accepted result gets one UUID task ID, from V2's ``task_id_factory``: the V2 store,
the calibration state, the task history, and provenance all name it the same way.
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable, Iterable, Mapping, MutableMapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Final, Literal, Protocol
from uuid import uuid4

from pydantic import BaseModel
from typing_extensions import override

from qdash.common.utils.datetime import now as wall_clock_now
from qdash.datamodel.task import (
    CalibDataModel,
    CouplingTaskModel,
    QubitTaskModel,
    TaskStatusModel,
)
from qdash.datamodel.task_invocation import TaskInvocation
from qdash.plugin_sdk import (
    CalibrationNoteCapability,
    ParameterModel,
    TaskTypes,
    TaskWarning,
)
from qdash.repository.calibration_state import (
    CalibrationRollbackResult,
    CalibrationSettleResult,
    CalibrationTarget,
    CalibrationWriteOptions,
)
from qdash.repository.filesystem import FIGURE_SAVE_FAILED, RAW_DATA_SAVE_FAILED
from qdash.workflow.backends.adapters import backend_params_updater, resolve_backend_capability
from qdash.workflow.calibtasks import backend_tasks
from qdash.workflow.calibtasks.raw_data import to_raw_data_artifacts
from qdash.workflow.engine.task.results.result_saver import BACKEND_PARAMS_EXPORT_FAILED
from qdash.workflow.v2 import (
    ParamStore,
    Runner,
    RunObserver,
    TargetId,
    device_from_backend,
)
from qdash.workflow.v2.adapter import published_names
from qdash.workflow.v2.model import content_key, freeze_value

if TYPE_CHECKING:
    from qdash.datamodel.execution import ExecutionModel
    from qdash.datamodel.task import BaseTaskResultModel
    from qdash.plugin_sdk import BaseBackend, BaseTask, OutputParameterModel, PostProcessResult
    from qdash.plugin_sdk.backend import TaskResultParameters
    from qdash.repository.calibration_state import (
        CalibrationWriteResult,
        DeferrableCalibrationStateStore,
        PendingWrite,
    )
    from qdash.repository.protocols import CalibDataSaver, ChipRepository
    from qdash.workflow.engine.execution.record import ExecutionRecord
    from qdash.workflow.engine.task.results.history_recorder import TaskHistoryRecorder
    from qdash.workflow.v2 import (
        CalibrationPlan,
        CrosstalkRule,
        Device,
        HardwareProfile,
        Policy,
        RunSummary,
        TaskResultProvider,
        TaskRun,
    )
    from qdash.workflow.v2.model import Batch, ParamKey

__all__ = [
    "CALIBRATION_NOTE_FAILED",
    "CALIBRATION_SETTLE_FAILED",
    "CALIBRATION_SUPERSEDED",
    "QUARANTINE_NOTE_KEY",
    "V2_STORE_NOT_UPDATED",
    "HistoryTaskResultProvider",
    "PersistenceError",
    "QDashCommitSink",
    "QDashRunObserver",
    "StoredTaskResult",
    "TaskResultLookup",
    "V2ExecutionSession",
    "run_v2_execution",
    "seed_store_from_chip",
    "validate_plan",
]

logger = logging.getLogger(__name__)

QUARANTINE_NOTE_KEY: Final = "v2_quarantine"
"""Execution note key under which the quarantine events of V2 runs are listed."""
CALIBRATION_NOTE_FAILED: Final = "calibration_note_failed"
"""Task warning code of a result the backend's calibration note did not receive."""
CALIBRATION_SUPERSEDED: Final = "calibration_superseded"
"""Task warning code of a persisted result another write was confirmed over meanwhile."""
CALIBRATION_SETTLE_FAILED: Final = "calibration_settle_failed"
"""Task warning code of a persisted result whose calibration write could not be confirmed."""
V2_STORE_NOT_UPDATED: Final = "v2_store_not_updated"
"""Task warning code of a result persisted to the database that the V2 store did not take."""

TargetKind = Literal["qubit", "coupling"]


class PersistenceError(RuntimeError):
    """A result could not be persisted; whatever it had written was rolled back."""


def _target_kind(target: str) -> TargetKind | None:
    kind = TargetId(target).kind
    return kind if kind in ("qubit", "coupling") else None


def _as_mapping(value: Any) -> Any:
    return value.model_dump() if isinstance(value, BaseModel) else deepcopy(value)


# --- Restart recovery ---------------------------------------------------------------


def _calibrated_at(record: Mapping[str, Any]) -> datetime | None:
    stamp = record.get("calibrated_at")
    if isinstance(stamp, datetime):
        return stamp
    if isinstance(stamp, str) and stamp:
        try:
            return datetime.fromisoformat(stamp)
        except ValueError:
            return None
    return None


def _age_s(wall: datetime, calibrated_at: datetime | None) -> float:
    """Seconds since ``calibrated_at``; unknown is infinite. A naive time (a legacy
    record) is read in the wall clock's time zone."""
    if calibrated_at is None:
        return math.inf
    if (calibrated_at.tzinfo is None) != (wall.tzinfo is None):
        calibrated_at = calibrated_at.replace(tzinfo=wall.tzinfo)
    return (wall - calibrated_at).total_seconds()


def _valid_from(
    at: float, ttl: float | None, wall: datetime, calibrated_at: datetime | None
) -> float:
    """When a stored value became valid on the store's clock (``at`` is now): since it was
    calibrated, when it has a TTL; an unknown calibration time counts as expired."""
    if ttl is None:
        return at
    return at - min(max(_age_s(wall, calibrated_at), 0.0), ttl)


def _seed_record(
    record: object,
) -> tuple[Any, str, str, datetime | None]:
    """A stored entry's value, unit, task ID, and calibration time; a legacy entry may be
    a bare value. Raises for a malformed entry."""
    if not isinstance(record, Mapping):
        return record, "", "", None
    unit = record.get("unit")
    if unit is not None and not isinstance(unit, str):
        raise TypeError(f"unit {unit!r} is not a string")
    task_id = record.get("task_id")
    if task_id is not None and not isinstance(task_id, str):
        raise TypeError(f"task_id {task_id!r} is not a string")
    return record.get("value"), unit or "", task_id or "", _calibrated_at(record)


def seed_store_from_chip(
    state_store: DeferrableCalibrationStateStore,
    *,
    project_id: str,
    chip_id: str,
    qids: Iterable[str] = (),
    couplings: Iterable[str] = (),
    chip_repo: ChipRepository | None = None,
    at: float = 0.0,
    store: ParamStore | None = None,
    units: MutableMapping[ParamKey, str] | None = None,
    ttl_s: float | Mapping[str, float] | None = None,
    wall_now: Callable[[], datetime] = wall_clock_now,
) -> ParamStore:
    """A V2 store holding the chip's current calibration parameters, as after a restart.

    Reads only the qubits in ``qids`` and couplings in ``couplings`` (all of the chip's,
    from ``chip_repo``, when both are empty) and commits each stored value with
    ``source_op_id="seed"`` and the ``task_id`` it was recorded with, so tasks can still
    look up its provenance. ``units`` (when given) receives each value's unit.

    ``ttl_s`` (one TTL, or one per parameter name) restores how long a value stays usable:
    it became valid at its ``calibrated_at`` on the store's clock (``at`` is now) and
    expires ``ttl_s`` after that, so a calibration that expired while the process was down
    is not treated as fresh. A value whose calibration time is unknown counts as expired.

    Scientific semantics are kept: a measured ``0`` stays ``0``; a missing value (``None``)
    is skipped; a malformed legacy entry (a non-string name, unit, or task ID, a bool, NaN,
    an infinity, an unfreezable value) is skipped with a warning, never coerced and never
    fatal, and the entries after it are still seeded.
    """
    store = store if store is not None else ParamStore()
    qubit_ids = list(dict.fromkeys(qids))
    coupling_ids = list(dict.fromkeys(couplings))
    if not qubit_ids and not coupling_ids and chip_repo is not None:
        qubit_ids = chip_repo.get_qubit_ids(project_id, chip_id)
        coupling_ids = chip_repo.get_coupling_ids(project_id, chip_id)
    targets: list[tuple[str, TargetKind]] = [
        *((qid, "qubit") for qid in qubit_ids),
        *((qid, "coupling") for qid in coupling_ids),
    ]
    wall = wall_now() if ttl_s is not None else None
    for qid, kind in targets:
        target = CalibrationTarget(project_id, chip_id, qid, kind)
        # Only confirmed values: a write still pending may yet be rolled back.
        data = state_store.read_settled_parameters(target)
        named: list[tuple[str, object]] = []
        for name, record in (data or {}).items():
            if isinstance(name, str):
                named.append((name, record))
            else:
                logger.warning("Not seeding %s %s parameter named %r", kind, qid, name)
        for name, record in sorted(named, key=lambda item: item[0]):
            try:
                value, unit, task_id, calibrated_at = _seed_record(record)
                if value is None:
                    continue
                ttl = ttl_s.get(name) if isinstance(ttl_s, Mapping) else ttl_s
                valid_from = at if wall is None else _valid_from(at, ttl, wall, calibrated_at)
                store.commit(
                    (qid, name),
                    value,
                    at=valid_from,
                    source_op_id="seed",
                    ttl_s=ttl,
                    task_id=task_id,
                )
            except Exception as err:
                logger.warning("Not seeding %s %s %s: %s", kind, qid, name, err)
                continue
            if units is not None:
                units[(qid, name)] = unit
    return store


# --- Provenance lookups ---------------------------------------------------------------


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
    """A V2 :class:`~qdash.workflow.v2.TaskResultProvider` over the task-result history.

    A V2 runner asks it only for a task ID a task looks up and the runner did not record,
    such as the provenance of a value seeded after a restart. Task IDs are unique within a
    project, so the lookup does not filter by chip.
    """

    lookup: TaskResultLookup
    project_id: str

    def get_task_result_parameters(self, task_id: str) -> TaskResultParameters | None:
        found = self.lookup.find_by_task_id(project_id=self.project_id, task_id=task_id)
        if found is None:
            return None
        return {
            "input_parameters": {
                name: _as_mapping(value) for name, value in found.input_parameters.items()
            },
            "run_parameters": {
                name: _as_mapping(value) for name, value in found.run_parameters.items()
            },
        }


# --- Plan validation --------------------------------------------------------------


def validate_plan(plan: CalibrationPlan, task_registry: Mapping[str, type[BaseTask]]) -> None:
    """Refuse a plan V2 cannot run, before anything reaches the hardware.

    Every op other than a barrier must name a registered qubit or coupling task that is not
    MUX-level and run on exactly one target of its task's kind: a qubit task on a qubit, a
    coupling task on a coupling. MUX and other targets are refused.

    Raises:
        ValueError: The first op that breaks a rule, with the reason.
    """
    for op in plan.ops:
        if op.is_barrier:
            continue
        task_cls = task_registry.get(op.task_name)
        if task_cls is None:
            raise ValueError(f"{op.op_id}: task {op.task_name!r} is not registered")
        if task_cls.is_mux_level:
            raise ValueError(f"{op.op_id}: MUX-level task {op.task_name} is not supported in V2")
        if task_cls.task_type == TaskTypes.QUBIT:
            expected: TargetKind = "qubit"
        elif task_cls.task_type == TaskTypes.COUPLING:
            expected = "coupling"
        else:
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


def _plan_targets(plan: CalibrationPlan) -> tuple[list[str], list[str]]:
    qubits: dict[str, None] = {}
    couplings: dict[str, None] = {}
    for op in plan.ops:
        qubits.update(dict.fromkeys(op.qubits))
        couplings.update(dict.fromkeys(s for s in op.sites if TargetId(s).kind == "coupling"))
    return list(qubits), list(couplings)


# --- Persistence -------------------------------------------------------------------


_REJECTED_PREFIX: Final = "analysis failed:"
"""How a V2 runner reports a measured result its analysis rejected (as opposed to an op
that never ran, was blocked, or left the device in an unknown state)."""


@dataclass(frozen=True)
class _Unpersisted:
    """What a result that failed to persist left behind, for its failed task record."""

    task_id: str
    figure_path: list[str]
    json_figure_path: list[str]
    raw_data_path: list[str]
    warnings: list[TaskWarning]


@dataclass(frozen=True)
class _Window:
    """When a measured value is valid, and what it was computed from, as V2 commits it."""

    valid_from: float
    ttl_s: float | None
    dependency_versions: Mapping[ParamKey, int]
    source_op_id: str


def _dependencies_current(store: ParamStore, dependencies: Mapping[ParamKey, int]) -> bool:
    """Whether every input a value was computed from is still the valid version it used;
    an input it found absent (version 0) must still be absent."""
    for key, version in dependencies.items():
        if version == 0:
            if store.version(key) != 0:
                return False
            continue
        record = store.current(key)
        if record is None or record.invalidated_by is not None or record.version != version:
            return False
    return True


def _relevant_reads(op: TaskRun, present: Callable[[ParamKey], bool]) -> list[ParamKey]:
    """The reads that decided ``op``'s inputs, as ``Engine.relevant_reads`` selects them:
    every plain read, and in each alternatives group the keys up to and including the
    first one holding a value; lower-priority alternatives are shadowed."""
    grouped = {key for group in op.alternatives for key in group}
    relevant = {key for key in op.reads if key not in grouped}
    for group in op.alternatives:
        for key in group:
            relevant.add(key)
            if present(key):
                break
    return sorted(relevant)


def _bound_inputs(store: ParamStore, op: TaskRun) -> dict[ParamKey, tuple[int, bool]]:
    return {key: (store.version(key), store.value(key) is not None) for key in op.reads}


@dataclass
class _Persisted:
    """A result recorded as completed, which V2 may still fail to store.

    ``task`` is the live record, so every later warning extends the one saved last;
    ``handled`` means the sink already reported V2 not storing it. ``window`` is how V2
    would have committed it, so a later read-back keeps that validity and lineage.
    """

    task: QubitTaskModel | CouplingTaskModel
    keys: tuple[ParamKey, ...]
    window: _Window | None = None
    handled: bool = False


@dataclass
class _RunState:
    """State the sink and the observer of one run share."""

    started: dict[str, datetime] = field(default_factory=dict)
    unpersisted: dict[str, _Unpersisted] = field(default_factory=dict)
    persisted: dict[str, _Persisted] = field(default_factory=dict)
    unresolved: set[ParamKey] = field(default_factory=set)
    """Keys whose stored value V2 may no longer match: the session reads them again from
    the calibration state store before its next run."""
    failed_rollbacks: list[PendingWrite] = field(default_factory=list)
    """Writes whose rollback did not finish: the session retries them before its next run."""
    failed_settlements: list[PendingWrite] = field(default_factory=list)
    """Persisted writes not yet confirmed: the session settles them before its next run."""
    input_versions: dict[str, dict[ParamKey, tuple[int, bool]]] = field(default_factory=dict)
    """By op, the store version of each read and whether it held a value when its batch
    started, as the op was bound (version 0: absent)."""
    windows: dict[tuple[ParamKey, str], _Window] = field(default_factory=dict)
    """By key and task ID, how persisted values V2 did not store were measured: the
    session commits the value with that window when it reads the very value back."""


def _refuse_unconfirmed(
    op: TaskRun, task: BaseTaskResultModel, unconfirmed: list[str], superseded: list[str]
) -> None:
    """Warn on the persisted record, then fail the commit: V2 must not store a value the
    database has not confirmed, nor one it confirmed another write over."""
    if unconfirmed:
        task.warnings = [
            *task.warnings,
            TaskWarning(
                code=CALIBRATION_SETTLE_FAILED,
                message=f"The calibration write of {op.task_name} was recorded but not "
                f"confirmed for {', '.join(unconfirmed)}; it is confirmed before the next run",
            ),
        ]
        raise PersistenceError(
            f"{op.op_id}: calibration write not confirmed for {', '.join(unconfirmed)}"
        )
    task.warnings = [
        *task.warnings,
        TaskWarning(
            code=CALIBRATION_SUPERSEDED,
            message=f"The calibration write of {op.task_name} was recorded, but a newer "
            f"write was confirmed over it for {', '.join(superseded)}",
        ),
    ]
    raise PersistenceError(
        f"{op.op_id}: calibration write superseded by a newer confirmed value for "
        f"{', '.join(superseded)}"
    )


def _not_stored(
    run_state: _RunState,
    param_store: ParamStore | None,
    history: TaskHistoryRecorder,
    record: ExecutionRecord,
    persisted: _Persisted,
    reason: str,
) -> None:
    """Report a persisted result V2 did not store: its keys are invalidated and read back
    before the next run, and its one completed record gains a warning."""
    _unresolve(run_state, param_store, persisted.keys, by="persisted but not stored")
    if persisted.window is not None:
        for key in persisted.keys:
            run_state.windows[(key, persisted.task.task_id)] = persisted.window
    persisted.handled = True
    task = persisted.task
    task.warnings = [
        *task.warnings,
        TaskWarning(
            code=V2_STORE_NOT_UPDATED,
            message=f"Persisted to the calibration database, but the V2 store kept its "
            f"previous values, now invalidated: {reason}",
        ),
    ]
    _resave(history, task, record)


def _unresolve(
    run_state: _RunState, param_store: ParamStore | None, keys: Iterable[ParamKey], by: str
) -> None:
    """Invalidate ``keys`` in V2 now and have the session read them again before its next
    run; a key V2 holds no record of cannot be invalidated, so it is only re-read."""
    for key in keys:
        run_state.unresolved.add(key)
        if param_store is not None:
            param_store.invalidate(key, by=by)


@dataclass(frozen=True)
class _SiteWrite:
    target: CalibrationTarget
    parameters: dict[str, dict[str, Any]]
    result: CalibrationWriteResult


@dataclass
class _Rollback:
    """How a rollback ended, parameter by parameter (``site/name``)."""

    restored: list[str] = field(default_factory=list)
    superseded: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)

    def describe(self) -> str:
        parts = []
        if self.restored:
            parts.append(f"rolled back {', '.join(self.restored)}")
        if self.superseded:
            parts.append(
                f"kept {', '.join(self.superseded)}, which a concurrent writer changed since"
            )
        if self.failed:
            parts.append(f"rollback failed for {'; '.join(self.failed)}")
        return f" ({'; '.join(parts)})" if parts else ""


@dataclass(frozen=True)
class _BackendHooks:
    """The backend's calibration note and parameter-file export, both best effort."""

    backend: BaseBackend | None
    task_registry: Mapping[str, type[BaseTask]]
    username: str
    calibration_note_dir: str | None = None
    task_manager_id: str = ""
    export_backend_params: bool = False

    def update_note(
        self,
        record: ExecutionRecord,
        op: TaskRun,
        target: str,
        measured: TaskResultParameters | None = None,
    ) -> TaskWarning | None:
        """Let the backend update its note for ``op``, when enabled; a warning on failure.

        The task the note sees holds the effective input and run parameters ``op`` was
        measured with: ``measured`` when the runner recorded them, else resolved again
        from the calibration snapshot the backend still serves, with ``op``'s input
        overrides on top, as the V2 runner resolved them.
        """
        if self.calibration_note_dir is None or self.backend is None:
            return None
        try:
            notes = resolve_backend_capability(self.backend, CalibrationNoteCapability)
            if notes is None:
                return None
            task = self._measured_task(op, target, measured)
            notes.update_note(
                username=self.username,
                chip_id=record.chip_id,
                calib_dir=self.calibration_note_dir,
                execution_id=record.execution_id,
                task_manager_id=self.task_manager_id or record.execution_id,
                project_id=record.project_id,
                qid=target,
                task=task,
            )
        except Exception as err:
            logger.warning("Calibration note of %s was not updated", op.op_id, exc_info=True)
            return TaskWarning(
                code=CALIBRATION_NOTE_FAILED,
                message=f"Calibration note of {op.task_name} was not updated "
                f"({type(err).__name__}: {err})",
            )
        return None

    def _measured_task(
        self, op: TaskRun, target: str, measured: TaskResultParameters | None
    ) -> BaseTask:
        task = self.task_registry[op.task_name](
            params={"run": dict(op.run_params), "input": dict(op.input_params)}
        )
        backend = self.backend
        if measured is None and backend is not None:
            task.resolve_inputs(backend, target)
            for name, value in task.input_overrides.items():
                if name in task.input_parameters:
                    task.input_parameters[name].value = value
            task.resolve_run_parameters(backend, target)
            return task
        if measured is not None:
            for models, recorded in (
                (task.input_parameters, measured["input_parameters"]),
                (task.run_parameters, measured["run_parameters"]),
            ):
                for name, item in recorded.items():
                    model = models.get(name)
                    if model is not None and isinstance(item, Mapping):
                        model.value = deepcopy(item.get("value"))
        return task

    def export(
        self, record: ExecutionRecord, op: TaskRun, written: Sequence[_SiteWrite]
    ) -> TaskWarning | None:
        """Export written qubit parameters to the backend's files, when enabled."""
        if not self.export_backend_params or self.backend is None or not written:
            return None
        try:
            updater = backend_params_updater(self.backend, record.chip_id)
            if updater is None:
                return None
            for write in written:
                if write.target.target_type == "qubit":
                    updater.update(write.target.qid, deepcopy(write.parameters))
        except Exception as err:
            logger.warning("Backend params of %s were not exported", op.op_id, exc_info=True)
            return TaskWarning(
                code=BACKEND_PARAMS_EXPORT_FAILED,
                message=f"Outputs of {op.task_name} were saved to the calibration database "
                f"but not exported to the {self.backend.name} parameter files "
                f"({type(err).__name__}: {err})",
            )
        return None


def _task_model(
    op: TaskRun,
    kind: TargetKind,
    target: str,
    *,
    project_id: str | None,
    task_id: str,
    status: TaskStatusModel,
    start: datetime | None,
    end: datetime,
) -> QubitTaskModel | CouplingTaskModel:
    fields: dict[str, Any] = {
        "project_id": project_id,
        "task_id": task_id,
        "name": op.task_name,
        "status": status,
        "qid": target,
        "start_at": start,
        "end_at": end,
        "elapsed_time": end - start if start is not None else None,
        "invocation": TaskInvocation(step_id=op.step_id, call_id=op.call_id),
    }
    if kind == "coupling":
        return CouplingTaskModel(**fields)
    return QubitTaskModel(**fields)


def _resave(
    history: TaskHistoryRecorder, task: BaseTaskResultModel, record: ExecutionRecord
) -> None:
    """Store a recorded task result again (its provenance stays as recorded); best effort."""
    try:
        history.task_result_history_repo.save(task, record.to_datamodel())
    except Exception:
        logger.warning("Task result %s was not updated", task.task_id, exc_info=True)


@dataclass
class QDashCommitSink:
    """Mandatory persistence of each accepted V2 result (a V2 ``CommitSink``).

    Figures and raw data are saved first (a file that cannot be saved becomes a
    ``TaskWarning``, as in V1). Then, as one compensated transaction: the committed outputs
    are written through ``state_store``, one target at a time, after every target was
    checked to exist; and the task result is recorded through ``history`` (with provenance
    when it has a ``ProvenanceRecorder``). Each output records whether it reached the
    database, the value it replaced, and one update per published name, as V1's
    ``ResultSaver`` records them; each input names its stored parameter and qubit role, so
    provenance links the parameters it used.

    If either step fails, or is interrupted, every parameter written is restored exactly,
    while it still holds what this result wrote, and the failure is raised (an interrupt as
    itself, anything else as :class:`PersistenceError` naming what was rolled back, kept
    because a concurrent writer changed it, or could not be restored): V2 then stores
    nothing and fails the op. A kept parameter is invalidated in ``param_store``, since the
    database no longer holds what V2 has.

    Only once both succeeded are the written values merged into the execution's
    ``calib_data``, and the backend's calibration note and parameter files updated, all
    best effort: a failure there is logged and added to the recorded result as a warning,
    never undoing an already persisted result.

    A call with ``update_params=False`` writes no calibration, marks every output
    ``database_updated=False``, and is still recorded with its files and provenance.
    """

    execution_record: ExecutionRecord
    state_store: DeferrableCalibrationStateStore
    history: TaskHistoryRecorder
    hooks: _BackendHooks
    data_saver: CalibDataSaver | None = None
    param_store: ParamStore | None = None
    now_fn: Callable[[], datetime] = wall_clock_now
    run_state: _RunState = field(default_factory=_RunState)

    def persist_commit(
        self,
        op: TaskRun,
        target: str,
        result: PostProcessResult,
        committed: Mapping[ParamKey, Any],
        *,
        task_id: str,
        task_result: TaskResultParameters,
        now: float,
    ) -> None:
        # Before anything that may run other code (a history callback) and move the inputs.
        window = self._window(op, committed, now)
        kind = _target_kind(target)
        if kind is None:
            raise PersistenceError(f"{op.op_id}: {target!r} is not a qubit or coupling")
        task_cls = self.hooks.task_registry[op.task_name]
        record = self.execution_record
        end = self.now_fn()
        warnings = list(result.warnings)
        figure_path, json_figure_path = self._save_figures(op, kind, target, result, warnings)
        raw_data_path = self._save_raw_data(op, kind, target, result, warnings)
        outputs = {
            name: self._stamped(model, name, task_id, end)
            for name, model in result.output_parameters.items()
        }
        names = {
            name: published_names(task_cls, name) if name in task_cls.output_spec else (name,)
            for name in outputs
        }
        written: list[_SiteWrite] = []
        try:
            self._write_calibration(op, committed, outputs, names, written)
            task = _task_model(
                op,
                kind,
                target,
                project_id=record.project_id,
                task_id=task_id,
                status=TaskStatusModel.COMPLETED,
                start=self.run_state.started.get(op.op_id),
                end=end,
            )
            task.put_output_parameter(self._history_outputs(outputs, names, committed, written))
            task.put_input_parameter(_history_inputs(task_cls, task_result["input_parameters"]))
            task.put_run_parameter(dict(task_result["run_parameters"]))
            task.quality_metrics = dict(result.quality_metrics)
            task.warnings = warnings
            task.figure_path = figure_path
            task.json_figure_path = json_figure_path
            task.raw_data_path = raw_data_path
            self.history.record_task_result(task, record.to_datamodel())
        except BaseException as err:
            self.run_state.unpersisted[op.op_id] = _Unpersisted(
                task_id, figure_path, json_figure_path, raw_data_path, warnings
            )
            rollback = self._rollback(written)
            if not isinstance(err, Exception):
                raise
            raise PersistenceError(
                f"{op.op_id}: {type(err).__name__}: {err}{rollback.describe()}"
            ) from err
        # Persisted from here on: whatever happens next, it is reported on this one record.
        persisted = _Persisted(task, tuple(committed), window)
        self.run_state.persisted[op.op_id] = persisted
        self.run_state.started.pop(op.op_id, None)
        settled = False
        try:
            unconfirmed, superseded = self._settle(written)
            settled = True
            if unconfirmed or superseded:
                _refuse_unconfirmed(op, task, unconfirmed, superseded)
            self._merge_calib_data(op, written)
            later = [
                warning
                for warning in (
                    self.hooks.export(record, op, written),
                    self.hooks.update_note(record, op, target, task_result),
                )
                if warning is not None
            ]
            if later:
                task.warnings = [*task.warnings, *later]
                _resave(self.history, task, record)
        except BaseException as err:
            # Failed or interrupted after the result was persisted: V2 will not store it,
            # so its keys are read back from the database before the next run.
            if not settled:
                self._settle(written)
            _not_stored(
                self.run_state,
                self.param_store,
                self.history,
                record,
                persisted,
                f"{type(err).__name__} after persisting: {err}",
            )
            raise

    def _window(self, op: TaskRun, committed: Mapping[ParamKey, Any], now: float) -> _Window:
        """The window V2 commits ``op``'s values with: from ``now``, for the op's TTL, on
        the inputs it was bound to when its batch started (else, as the commit was just
        checked not to be stale, the current ones). As the engine records them, these are
        the reads that decided its inputs (shadowed aliases excluded), an absent one at
        version 0, minus the keys it writes."""
        bound = self.run_state.input_versions.pop(op.op_id, None)
        store = self.param_store
        if bound is None:
            bound = _bound_inputs(store, op) if store is not None else {}
        relevant = _relevant_reads(op, lambda key: bound.get(key, (0, False))[1])
        dependencies = {
            key: bound.get(key, (0, False))[0] for key in relevant if key not in committed
        }
        return _Window(now, op.validity_ttl_s, MappingProxyType(dependencies), op.op_id)

    def _settle(self, written: Sequence[_SiteWrite]) -> tuple[list[str], list[str]]:
        """Confirm the writes now that their history is recorded; never raises.

        Returns the ``site/name`` of every parameter left unconfirmed, whose write is kept
        for the session to settle before the next run, and of every parameter another
        write was confirmed over meanwhile, which has nothing left to settle.
        """
        unconfirmed: list[str] = []
        superseded: list[str] = []
        for write in written:
            pending = write.result.pending
            if pending is None:
                continue
            site = write.target.qid
            try:
                result = self.state_store.settle_write(pending)
            except Exception:
                logger.warning("Write to %s was not settled", site, exc_info=True)
                result = CalibrationSettleResult(failed=pending.names)
            if result.failed:
                self.run_state.failed_settlements.append(pending)
                unconfirmed.extend(f"{site}/{name}" for name in result.failed)
            superseded.extend(f"{site}/{name}" for name in result.superseded)
        return unconfirmed, superseded

    def _stamped(
        self, model: OutputParameterModel, name: str, task_id: str, end: datetime
    ) -> dict[str, Any]:
        return model.model_copy(
            update={
                "parameter_name": model.parameter_name or name,
                "execution_id": self.execution_record.execution_id,
                "task_id": task_id,
                "calibrated_at": end,
            },
            deep=True,
        ).model_dump()

    def _write_calibration(
        self,
        op: TaskRun,
        committed: Mapping[ParamKey, Any],
        outputs: Mapping[str, dict[str, Any]],
        names: Mapping[str, tuple[str, ...]],
        written: list[_SiteWrite],
    ) -> None:
        """Write the committed outputs target by target, appending each success."""
        owner = {published: name for name, targets in names.items() for published in targets}
        by_site: dict[str, dict[str, dict[str, Any]]] = {}
        for site, published in committed:
            output = owner.get(published)
            if output is None:
                raise PersistenceError(f"{op.op_id}: {published!r} is no output's name")
            item = deepcopy(outputs[output])
            item["parameter_name"] = published
            by_site.setdefault(site, {})[published] = item
        targets: list[tuple[CalibrationTarget, dict[str, dict[str, Any]]]] = []
        for site, parameters in sorted(by_site.items()):
            kind = _target_kind(site)
            if kind is None:
                raise PersistenceError(f"{op.op_id}: {site!r} is not a qubit or coupling")
            target = CalibrationTarget(
                self.execution_record.project_id, self.execution_record.chip_id, site, kind
            )
            if self.state_store.read_parameters(target, names=list(parameters)) is None:
                raise PersistenceError(f"{op.op_id}: calibration target {site!r} does not exist")
            targets.append((target, parameters))
        # Pending until the history record succeeds, so overlapping failed writes unwind to
        # the last confirmed value, never to one another's.
        options = CalibrationWriteOptions(
            username=self.hooks.username, source="workflow", defer_settlement=True
        )
        for target, parameters in targets:
            result = self.state_store.apply_parameters(target, parameters, options)
            written.append(_SiteWrite(target, parameters, result))

    def _rollback(self, written: Sequence[_SiteWrite]) -> _Rollback:
        """Roll each pending write back exactly, newest first.

        A parameter goes back to the latest write still standing before this one (the last
        confirmed value, never another failed write's); one a later write holds is kept.
        Every written key is read back before the session's next run (a restored one may
        be another session's value confirmed meanwhile); a kept or uncertain one is also
        invalidated in ``param_store`` at once, and a write whose rollback did not finish
        is retried before that run.
        """
        outcome = _Rollback()
        for write in reversed(written):
            site = write.target.qid
            reported = len(outcome.failed)
            result = self._roll_back_one(write, outcome)
            if len(outcome.failed) == reported:
                outcome.failed.extend(f"{site}/{name}" for name in result.failed)
            outcome.restored.extend(f"{site}/{name}" for name in result.restored)
            outcome.superseded.extend(f"{site}/{name}" for name in result.superseded)
            if result.failed and write.result.pending is not None:
                self.run_state.failed_rollbacks.append(write.result.pending)
            # A restored key may hold another session's value confirmed meanwhile: read back.
            self.run_state.unresolved.update((site, name) for name in write.parameters)
            _unresolve(
                self.run_state,
                self.param_store,
                ((site, name) for name in result.superseded),
                by="superseded during rollback",
            )
            _unresolve(
                self.run_state,
                self.param_store,
                ((site, name) for name in result.failed),
                by="rollback failed",
            )
        return outcome

    def _roll_back_one(self, write: _SiteWrite, outcome: _Rollback) -> CalibrationRollbackResult:
        """Roll one target's write back; a write that cannot be, fails every parameter."""
        site, names = write.target.qid, tuple(sorted(write.parameters))
        pending = write.result.pending
        if pending is None:
            outcome.failed.extend(f"{site}/{name}: the write is not pending" for name in names)
            return CalibrationRollbackResult(failed=names)
        try:
            return self.state_store.roll_back_write(pending)
        except Exception as err:
            logger.exception("Could not roll back %s", site)
            outcome.failed.extend(f"{site}/{name}: {err!r}" for name in names)
            return CalibrationRollbackResult(failed=names)

    @staticmethod
    def _history_outputs(
        outputs: Mapping[str, dict[str, Any]],
        names: Mapping[str, tuple[str, ...]],
        committed: Mapping[ParamKey, Any],
        written: Sequence[_SiteWrite],
    ) -> dict[str, Any]:
        """Outputs as task history records them, with V1's ``database_updated``,
        ``previous_database_value``, and one ``database_updates`` entry per published name."""
        site_of = {published: site for site, published in committed}
        results = {write.target.qid: write.result for write in written}
        history: dict[str, Any] = {}
        for name, item in outputs.items():
            current = deepcopy(item)
            updates = []
            for published in names[name]:
                site = site_of.get(published)
                result = results.get(site) if site is not None else None
                previous = result.previous_values.get(published) if result is not None else None
                updates.append(
                    {
                        "parameter_name": published,
                        "previous_value": deepcopy(
                            previous.get("value") if isinstance(previous, Mapping) else previous
                        ),
                        "updated_value": deepcopy(current.get("value")),
                        "updated": result is not None,
                    }
                )
            current["database_updated"] = all(u["updated"] for u in updates)
            current["previous_database_value"] = (
                updates[0]["previous_value"] if current["database_updated"] else None
            )
            current["database_updates"] = updates
            history[name] = current
        return history

    def _merge_calib_data(self, op: TaskRun, written: Sequence[_SiteWrite]) -> None:
        """Merge the written values into the execution's ``calib_data``; best effort, since
        the result is already persisted."""
        try:
            calib = CalibDataModel()
            for write in written:
                for name, item in write.parameters.items():
                    merged = ParameterModel.model_validate(
                        write.result.updated_values.get(name, item)
                    )
                    if write.target.target_type == "coupling":
                        calib.put_coupling_data(write.target.qid, name, merged)
                    else:
                        calib.put_qubit_data(write.target.qid, name, merged)
            if calib.qubit or calib.coupling:
                self.execution_record.merge_calib_data(calib)
        except Exception:
            logger.warning("calib_data of %s was not merged", op.op_id, exc_info=True)

    def _save_figures(
        self,
        op: TaskRun,
        kind: TargetKind,
        target: str,
        result: PostProcessResult,
        warnings: list[TaskWarning],
    ) -> tuple[list[str], list[str]]:
        if self.data_saver is None or not result.figures:
            return [], []
        try:
            png, json = self.data_saver.save_figures(
                result.figures, op.task_name, kind, target, warnings=warnings
            )
        except Exception as err:
            logger.warning("Figures of %s were not saved", op.op_id, exc_info=True)
            warnings.append(
                TaskWarning(
                    code=FIGURE_SAVE_FAILED,
                    message=f"Figures of {op.task_name} were not saved "
                    f"({type(err).__name__}: {err})",
                )
            )
            return [], []
        return list(png), list(json)

    def _save_raw_data(
        self,
        op: TaskRun,
        kind: TargetKind,
        target: str,
        result: PostProcessResult,
        warnings: list[TaskWarning],
    ) -> list[str]:
        if self.data_saver is None or not result.raw_data:
            return []
        saved: list[str] = []
        try:
            self.data_saver.save_raw_data(
                to_raw_data_artifacts(result.raw_data), op.task_name, kind, target, saved=saved
            )
        except Exception as err:
            logger.warning("Raw data of %s was not fully saved", op.op_id, exc_info=True)
            warnings.append(
                TaskWarning(
                    code=RAW_DATA_SAVE_FAILED,
                    message=f"Raw data of {op.task_name} was not fully saved "
                    f"({type(err).__name__}: {err})",
                )
            )
        return saved


def _history_inputs(task_cls: type[BaseTask], inputs: Mapping[str, Any]) -> dict[str, Any]:
    """Inputs as task history records them: each names the stored parameter it read and
    the qubit role it was read on, so provenance resolves, for a coupling task, the
    control's ``qubit_frequency`` rather than a ``control_frequency`` of the coupling."""
    recorded: dict[str, Any] = {}
    for name, item in inputs.items():
        entry = dict(item) if isinstance(item, Mapping) else {"value": item}
        spec = task_cls.input_spec.get(name)
        if spec is not None:
            entry.setdefault("parameter_name", spec.parameter_name or name)
            entry.setdefault("qid_role", spec.qid_role)
        recorded[name] = entry
    return recorded


@dataclass
class QDashRunObserver(RunObserver):
    """Best-effort notifications of a V2 run: failed task records and quarantine notes.

    Each failed, blocked, or ambiguous op becomes a ``FAILED`` task result in ``history``.
    A result that failed to persist keeps the task ID, files, and warnings its sink left,
    and its message carries the persistence error. A result that was persisted but that V2
    then could not store (the store changed while it was persisted) keeps its one completed
    record, which gains a warning; its values are invalidated in ``param_store``, since the
    database holds them and V2 does not. A measured result the analysis rejected also lets
    the backend update its calibration note, as V1 does. Quarantine events are appended to
    the execution note under :data:`QUARANTINE_NOTE_KEY` with an optimistic lock, against
    the latest stored note, so concurrent note updates never overwrite each other.
    """

    execution_record: ExecutionRecord
    history: TaskHistoryRecorder
    hooks: _BackendHooks | None = None
    param_store: ParamStore | None = None
    now_fn: Callable[[], datetime] = wall_clock_now
    task_id_fn: Callable[[], str] = field(default=lambda: str(uuid4()))
    run_state: _RunState = field(default_factory=_RunState)

    @override
    def on_batch_start(self, batch: Batch, now: float) -> None:
        started = self.now_fn()
        store = self.param_store
        for op in batch.ops:
            self.run_state.started[op.op_id] = started
            if store is not None:
                self.run_state.input_versions[op.op_id] = _bound_inputs(store, op)

    @override
    def on_task_result(
        self,
        op: TaskRun,
        target: str,
        result: PostProcessResult,
        committed: Mapping[ParamKey, Any],
        now: float,
    ) -> None:
        self.run_state.persisted.pop(op.op_id, None)
        self.run_state.input_versions.pop(op.op_id, None)

    @override
    def on_task_error(
        self, op: TaskRun, target: str, error: str, *, ambiguous: bool, now: float
    ) -> None:
        if not target:
            logger.info("V2 barrier %s ended: %s", op.op_id, error)
            return
        kind = _target_kind(target)
        if kind is None:
            logger.warning("Not recording %s: %r is not a qubit or coupling", op.op_id, target)
            return
        self.run_state.input_versions.pop(op.op_id, None)
        persisted = self.run_state.persisted.pop(op.op_id, None)
        if persisted is not None:
            if not persisted.handled:
                _not_stored(
                    self.run_state,
                    self.param_store,
                    self.history,
                    self.execution_record,
                    persisted,
                    error,
                )
            return
        left = self.run_state.unpersisted.pop(op.op_id, None)
        task = _task_model(
            op,
            kind,
            target,
            project_id=self.execution_record.project_id,
            task_id=left.task_id if left is not None else self.task_id_fn(),
            status=TaskStatusModel.FAILED,
            start=self.run_state.started.pop(op.op_id, None),
            end=self.now_fn(),
        )
        task.message = f"[ambiguous hardware state] {error}" if ambiguous else error
        if left is not None:
            task.figure_path = left.figure_path
            task.json_figure_path = left.json_figure_path
            task.raw_data_path = left.raw_data_path
            task.warnings = left.warnings
        if self.hooks is not None and error.startswith(_REJECTED_PREFIX):
            warning = self.hooks.update_note(self.execution_record, op, target)
            if warning is not None:
                task.warnings = [*task.warnings, warning]
        self.history.record_task_result(task, self.execution_record.to_datamodel())

    @override
    def on_quarantine(self, resources: tuple[str, ...], reason: str, now: float) -> None:
        event = {
            "resources": list(resources),
            "reason": reason,
            "store_time": now,
            "recorded_at": self.now_fn().isoformat(),
        }

        def append(model: ExecutionModel) -> None:
            existing = model.note.get(QUARANTINE_NOTE_KEY)
            events = list(existing) if isinstance(existing, list) else []
            model.note[QUARANTINE_NOTE_KEY] = [*events, event]

        record = self.execution_record
        updated = record.repository.update_with_optimistic_lock(
            execution_id=record.execution_id,
            update_func=append,
            initial_model=record.to_datamodel(),
        )
        record.state.note.extra[QUARANTINE_NOTE_KEY] = deepcopy(
            updated.note.get(QUARANTINE_NOTE_KEY)
        )


# --- Sessions ---------------------------------------------------------------------


def _new_task_id() -> str:
    return str(uuid4())


_UNBOUND: Final = object()


class V2ExecutionSession:
    """One V2 :class:`Runner` for a backend, reused for every execution it runs.

    The runner keeps its quarantine (released only by
    ``session.runner.release_quarantine``), its clock epoch, and its parameter store across
    :meth:`run` calls, so a resource quarantined in one execution stays quarantined in the
    next and TTLs never reset. Every accepted result is named by a UUID.

    A session belongs to one project: ``project_id``, else the project of its first
    execution (``None`` for an unscoped one). Its store holds that project's calibration
    only, so an execution of another project is refused.

    The device is ``device``, else the backend's wiring for ``chip_id``. When the session
    creates its own store, each target a plan touches is seeded from ``state_store`` once,
    at the runner's current time (see :func:`seed_store_from_chip` for ``seed_ttl_s``).
    ``task_result_provider`` (for example a :class:`HistoryTaskResultProvider`) answers
    provenance lookups for results recorded before this session.

    ``calibration_note_dir`` enables the backend's calibration note updates, and
    ``export_backend_params`` its parameter-file exports; both are off by default.
    """

    def __init__(
        self,
        backend: BaseBackend,
        *,
        state_store: DeferrableCalibrationStateStore,
        history: TaskHistoryRecorder,
        username: str,
        chip_id: str,
        project_id: str | object | None = _UNBOUND,
        qid_to_mux: Mapping[str, int] | None = None,
        couplings: Iterable[tuple[str, str]] = (),
        device: Device | None = None,
        data_saver: CalibDataSaver | None = None,
        task_registry: Mapping[str, type[BaseTask]] | None = None,
        task_result_provider: TaskResultProvider | None = None,
        store: ParamStore | None = None,
        units: Mapping[ParamKey, str] | None = None,
        seed_ttl_s: float | Mapping[str, float] | None = None,
        profile: HardwareProfile | None = None,
        policy: Policy | None = None,
        crosstalk: CrosstalkRule | None = None,
        clean_errors: tuple[type[Exception], ...] = (),
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], datetime] = wall_clock_now,
        calibration_note_dir: str | None = None,
        task_manager_id: str = "",
        export_backend_params: bool = False,
    ) -> None:
        self.backend = backend
        self.state_store = state_store
        self.history = history
        self.chip_id = chip_id
        self._bound = project_id is not _UNBOUND
        self._project = project_id if isinstance(project_id, str) else None
        self.data_saver = data_saver
        self.seed_ttl_s = seed_ttl_s
        self.wall_clock = wall_clock
        self._seeds = store is None
        self._seeded: set[str] = set()
        self._unresolved: set[ParamKey] = set()
        self._failed_rollbacks: list[PendingWrite] = []
        self._failed_settlements: list[PendingWrite] = []
        self._windows: dict[tuple[ParamKey, str], _Window] = {}
        registry = task_registry if task_registry is not None else backend_tasks(backend.name)
        self.hooks = _BackendHooks(
            backend=backend,
            task_registry=registry,
            username=username,
            calibration_note_dir=calibration_note_dir,
            task_manager_id=task_manager_id,
            export_backend_params=export_backend_params,
        )
        if device is None:
            device = device_from_backend(
                backend, qid_to_mux or {}, couplings=couplings, chip_id=chip_id
            )
        self.runner = Runner(
            device,
            backend,
            registry,
            profile=profile,
            policy=policy,
            crosstalk=crosstalk,
            store=store if store is not None else ParamStore(),
            clean_errors=clean_errors,
            units=units,
            clock=clock,
            task_id_factory=_new_task_id,
            task_result_provider=task_result_provider,
        )

    @property
    def project_id(self) -> str | None:
        """The project the session is bound to (``None``: unscoped, or not bound yet)."""
        return self._project

    @property
    def unresolved_keys(self) -> frozenset[ParamKey]:
        """Keys the next run reads again from the calibration state store first."""
        return frozenset(self._unresolved)

    def _reconcile(self, project_id: str) -> None:
        """Read every unresolved key from the calibration state store into the V2 store.

        Settlements and rollbacks that did not finish are retried first. Then a key a failed or unstored
        result left uncertain gets the confirmed stored value (and its provenance and unit),
        or becomes missing when nothing is confirmed, so the next run never measures from,
        or publishes over, a value the database no longer holds, nor one still pending. A
        key whose V2 record already holds that very value keeps its record, validity
        window, and dependencies, so an expired value is never revived.

        Raises:
            ValueError: A settlement or rollback still does not finish, or a target cannot
                be read; nothing reaches the hardware then.
        """
        self._retry_settlements()
        self._retry_rollbacks()
        if not self._unresolved:
            return
        by_site: dict[str, set[str]] = {}
        for site, name in self._unresolved:
            by_site.setdefault(site, set()).add(name)
        at = self.runner.now()
        wall = self.wall_clock()
        for site, names in sorted(by_site.items()):
            data = self._read_back(project_id, site, names)
            for name in sorted(names):
                if self._commit_measured(site, name, data.get(name)) or self._keep_identical(
                    site, name, data.get(name)
                ):
                    self._forget_windows((site, name))
                    self._unresolved.discard((site, name))
                    continue
                try:
                    value, unit, task_id, calibrated_at = _seed_record(data.get(name))
                    ttl = (
                        self.seed_ttl_s.get(name)
                        if isinstance(self.seed_ttl_s, Mapping)
                        else self.seed_ttl_s
                    )
                    self.runner.store.commit(
                        (site, name),
                        value,
                        at=_valid_from(at, ttl, wall, calibrated_at) if value is not None else at,
                        source_op_id="reconcile",
                        ttl_s=ttl if value is not None else None,
                        task_id=task_id,
                    )
                except Exception as err:
                    raise ValueError(f"cannot read back {site} {name}: {err}") from err
                self.runner.units[(site, name)] = unit
                self._forget_windows((site, name))
                self._unresolved.discard((site, name))

    def _retry_settlements(self) -> None:
        unfinished: list[PendingWrite] = []
        problems: list[str] = []
        for pending in self._failed_settlements:
            try:
                failed = self.state_store.settle_write(pending).failed
            except Exception as err:
                unfinished.append(pending)
                problems.append(f"{pending.target.qid}: {err!r}")
                continue
            if failed:
                unfinished.append(pending)
                problems.append(f"{pending.target.qid} {list(failed)}")
        self._failed_settlements[:] = unfinished
        if problems:
            raise ValueError(
                "an earlier result's calibration write is still not settled: " + "; ".join(problems)
            )

    def _retry_rollbacks(self) -> None:
        unfinished: list[PendingWrite] = []
        problems: list[str] = []
        for pending in self._failed_rollbacks:
            try:
                result = self.state_store.roll_back_write(pending)
            except Exception as err:
                unfinished.append(pending)
                problems.append(f"{pending.target.qid}: {err!r}")
                continue
            if result.failed:
                unfinished.append(pending)
                problems.append(f"{pending.target.qid} {list(result.failed)}")
        self._failed_rollbacks[:] = unfinished
        if problems:
            raise ValueError(
                "an earlier result's calibration write is still not rolled back: "
                + "; ".join(problems)
            )

    def _commit_measured(self, site: str, name: str, record: object) -> bool:
        """Commit a read-back value V2 did not store when it was measured, with the window
        it was measured with, when ``record`` is that very value (same task ID).

        It then expires when it would have, and is invalidated at once if an input it was
        computed from changed since. Returns whether it was committed.
        """
        key = (site, name)
        try:
            value, unit, task_id, _ = _seed_record(record)
        except Exception:
            return False
        window = self._windows.get((key, task_id)) if task_id else None
        if window is None or value is None:
            return False
        store = self.runner.store
        store.commit(
            key,
            value,
            at=window.valid_from,
            source_op_id=window.source_op_id,
            ttl_s=window.ttl_s,
            dependency_versions=window.dependency_versions,
            task_id=task_id,
        )
        self.runner.units[key] = unit
        if not _dependencies_current(store, window.dependency_versions):
            store.invalidate(key, by="an input changed since it was measured")
        return True

    def _forget_windows(self, key: ParamKey) -> None:
        """Drop the saved windows of ``key`` once it was read back successfully."""
        for stale in [k for k in self._windows if k[0] == key]:
            del self._windows[stale]

    def _keep_identical(self, site: str, name: str, record: object) -> bool:
        """Keep V2's record of ``(site, name)`` when it holds the stored ``record`` already.

        A valid record is left as it is. One invalidated only because its rollback could
        not finish at first is committed again with its own validity window, dependencies,
        and task ID, so an expired value stays expired, but only while every input it was
        computed from is still that valid version; one invalidated for any other reason
        (an input changed) stays invalidated. Returns whether V2 holds ``record`` now.
        """
        key = (site, name)
        current = self.runner.store.current(key)
        if current is None:
            return False
        try:
            value, unit, task_id, _ = _seed_record(record)
            same = content_key(freeze_value(value)) == content_key(current.value)
        except Exception:
            return False
        if not (
            same
            and unit == self.runner.units.get(key, "")
            and (not task_id or task_id == current.task_id)
        ):
            return False
        if current.invalidated_by is None:
            return True
        if current.invalidated_by != "rollback failed" or not _dependencies_current(
            self.runner.store, current.dependency_versions
        ):
            return True
        ttl = None if current.expires_at is None else current.expires_at - current.valid_from
        if ttl is not None and ttl <= 0:
            return True
        self.runner.store.commit(
            key,
            current.value,
            at=current.valid_from,
            source_op_id=current.source_op_id,
            ttl_s=ttl,
            dependency_versions=current.dependency_versions,
            task_id=current.task_id,
        )
        return True

    def _read_back(self, project_id: str, site: str, names: Iterable[str]) -> dict[str, Any]:
        kind = _target_kind(site)
        if kind is None:
            raise ValueError(f"cannot read back {site!r}: not a qubit or coupling")
        target = CalibrationTarget(project_id, self.chip_id, site, kind)
        try:
            data = self.state_store.read_settled_parameters(target, names=sorted(names))
        except Exception as err:
            raise ValueError(f"cannot read back {site}: {err}") from err
        if data is None:
            raise ValueError(f"cannot read back {site}: the calibration target does not exist")
        return data

    def _seed(self, plan: CalibrationPlan, project_id: str) -> None:
        qubits, couplings = _plan_targets(plan)
        new_qubits = [q for q in qubits if q not in self._seeded]
        new_couplings = [c for c in couplings if c not in self._seeded]
        if not new_qubits and not new_couplings:
            return
        seed_store_from_chip(
            self.state_store,
            project_id=project_id,
            chip_id=self.chip_id,
            qids=new_qubits,
            couplings=new_couplings,
            at=self.runner.now(),
            store=self.runner.store,
            units=self.runner.units,
            ttl_s=self.seed_ttl_s,
            wall_now=self.wall_clock,
        )
        self._seeded.update((*new_qubits, *new_couplings))

    def _check(self, plan: CalibrationPlan, execution_record: ExecutionRecord) -> None:
        """Refuse what must never reach the hardware; see :meth:`run`."""
        runner = self.runner
        validate_plan(plan, runner.task_registry)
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
        if any(isinstance(o, QDashRunObserver) for o in runner.observers):
            raise ValueError("the runner already has a QDashRunObserver")
        if runner.commit_sink is not None:
            raise ValueError("the runner already has a commit sink")

    def run(
        self,
        plan: CalibrationPlan,
        *,
        execution_record: ExecutionRecord,
        observers: Sequence[RunObserver] = (),
    ) -> RunSummary:
        """Validate ``plan``, then run it and persist it on ``execution_record``.

        The execution's lifecycle (``start``, ``complete``, ``fail``) stays with the caller;
        as in V1, the merged ``calib_data`` lives on the record in memory.

        Raises:
            ValueError: The plan cannot run (see :func:`validate_plan`); the execution is
                on another chip or in another project than the session; it has no project
                and the plan publishes calibration; or persistence is already attached (a
                :class:`QDashRunObserver` among the observers, or a commit sink on the
                runner). Nothing reaches the hardware then.
        """
        if any(isinstance(o, QDashRunObserver) for o in observers):
            raise ValueError(
                "observers already hold a QDashRunObserver; a second one would record "
                "every failure twice"
            )
        self._check(plan, execution_record)
        project_id = execution_record.project_id
        self._bound, self._project = True, project_id
        runner = self.runner
        if project_id is not None:
            self._reconcile(project_id)
            if self._seeds:
                self._seed(plan, project_id)
        run_state = _RunState(
            unresolved=self._unresolved,
            failed_rollbacks=self._failed_rollbacks,
            failed_settlements=self._failed_settlements,
            windows=self._windows,
        )
        runner.commit_sink = QDashCommitSink(
            execution_record=execution_record,
            state_store=self.state_store,
            history=self.history,
            hooks=self.hooks,
            data_saver=self.data_saver,
            param_store=runner.store,
            now_fn=self.wall_clock,
            run_state=run_state,
        )
        own = runner.observers
        runner.observers = (
            QDashRunObserver(
                execution_record=execution_record,
                history=self.history,
                hooks=self.hooks,
                param_store=runner.store,
                now_fn=self.wall_clock,
                run_state=run_state,
            ),
            *own,
            *observers,
        )
        try:
            return runner.run(plan)
        finally:
            runner.observers = own
            runner.commit_sink = None


def run_v2_execution(
    plan: CalibrationPlan,
    backend: BaseBackend,
    execution_record: ExecutionRecord,
    *,
    state_store: DeferrableCalibrationStateStore,
    history: TaskHistoryRecorder,
    username: str,
    qid_to_mux: Mapping[str, int] | None = None,
    couplings: Iterable[tuple[str, str]] = (),
    device: Device | None = None,
    data_saver: CalibDataSaver | None = None,
    task_registry: Mapping[str, type[BaseTask]] | None = None,
    task_result_provider: TaskResultProvider | None = None,
    seed_ttl_s: float | Mapping[str, float] | None = None,
    profile: HardwareProfile | None = None,
    policy: Policy | None = None,
    crosstalk: CrosstalkRule | None = None,
    observers: Sequence[RunObserver] = (),
    clean_errors: tuple[type[Exception], ...] = (),
    clock: Callable[[], float] = time.monotonic,
) -> RunSummary:
    """Run one V2 plan on a connected ``backend`` and persist it on ``execution_record``.

    A one-execution :class:`V2ExecutionSession` on the execution's chip and project; keep a
    session instead to carry quarantine, clock, and store over to the next execution.
    """
    session = V2ExecutionSession(
        backend,
        state_store=state_store,
        history=history,
        username=username,
        chip_id=execution_record.chip_id,
        project_id=execution_record.project_id,
        qid_to_mux=qid_to_mux,
        couplings=couplings,
        device=device,
        data_saver=data_saver,
        task_registry=task_registry,
        task_result_provider=task_result_provider,
        seed_ttl_s=seed_ttl_s,
        profile=profile,
        policy=policy,
        crosstalk=crosstalk,
        clean_errors=clean_errors,
        clock=clock,
    )
    return session.run(plan, execution_record=execution_record, observers=observers)
