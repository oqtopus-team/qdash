"""What keeps a scheduled batch from writing what it must not.

- :func:`validate_plan` refuses a plan the session cannot run, before anything reaches the hardware.
- :func:`check_members` refuses a MUX-level call that would not measure exactly its own MUX's
  qubits, each once.
- :func:`publication_drift` tells when a task would publish elsewhere than its op was
  planned to (its ``output_spec`` changed since planning): such a batch neither measures nor
  writes.
- :class:`Cancellation`, :class:`GuardedStore` and :class:`GuardedHistory` close the
  calibration state store and the task history to a batch of an interrupted run that had
  not started writing, while one that had may finish (:class:`Writes`), so the database
  and its history agree. On a driver thread the run's interrupt cancels; in a worker
  process the cancel marker of the batch's fence does.
"""

from __future__ import annotations

import threading
from concurrent.futures import CancelledError
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from typing_extensions import override

from qdash.datamodel.task import TaskStatusModel
from qdash.plugin_sdk import TaskTypes
from qdash.workflow.core import TargetId
from qdash.workflow.core.plan import resolve_param
from qdash.workflow.execution.batch_runner import stored_parts
from qdash.workflow.execution.execution_fence import execution_cancelled
from qdash.workflow.execution.task.results.history_recorder import TaskHistoryRecorder
from qdash.workflow.planning.lowering import output_refs

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from qdash.common.mux_mapping import MuxMapping
    from qdash.datamodel.execution import ExecutionModel
    from qdash.datamodel.task import BaseTaskResultModel, NativeExportRecord
    from qdash.plugin_sdk import BaseTask, TaskProgress
    from qdash.repository.calibration_state import (
        CalibrationTarget,
        CalibrationWriteOptions,
        CalibrationWriteResult,
        RevisionedCalibrationStateStore,
    )
    from qdash.workflow.core import CalibrationPlan, TaskRun
    from qdash.workflow.execution.dask_executor import PlannedOp

__all__ = [
    "Cancellation",
    "GuardedHistory",
    "GuardedStore",
    "RemoteBatchError",
    "RemoteRunCancelledError",
    "Writes",
    "batch_guards",
    "check_members",
    "publication_drift",
    "validate_members",
    "validate_plan",
]


# --- Plan checks -----------------------------------------------------------------


def validate_plan(plan: CalibrationPlan, task_registry: Mapping[str, type[BaseTask]]) -> None:
    """Refuse a plan the session cannot run, before anything reaches the hardware.

    Every op other than a barrier must name a registered qubit or coupling task and run on
    exactly one target of its task's kind; only a MUX-level task's op may leave its target to
    another op's call (``TaskRun.measured_by``). An op that publishes must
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
        if op.measured_by is not None and not task_cls.is_mux_level:
            raise ValueError(
                f"{op.op_id}: {op.task_name} is not MUX-level, so {op.measured_by} cannot "
                "measure its target"
            )
        expected = kinds.get(task_cls.task_type)
        if expected is None:
            raise ValueError(
                f"{op.op_id}: {task_cls.task_type} task {op.task_name} is not supported by the scheduler"
            )
        if len(op.sites) != 1:
            raise ValueError(
                f"{op.op_id}: a scheduled task runs on one target, not {list(op.sites)}"
            )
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


def validate_members(
    plan: CalibrationPlan, task_registry: Mapping[str, type[BaseTask]], muxes: MuxMapping | None
) -> None:
    """Refuse a plan (one :func:`validate_plan` passed) with a MUX-level call that
    :func:`check_members` refuses under ``muxes``, the run's pinned MUX membership, or with an
    op measured by one that makes no such call itself. An op measured by none of the plan is
    left unmeasured.

    Raises:
        ValueError: The first such op, or every MUX-level op when no membership is pinned.
    """
    mux_level = [
        op for op in plan.ops if not op.is_barrier and task_registry[op.task_name].is_mux_level
    ]
    if not mux_level:
        return
    if muxes is None:
        raise ValueError(
            f"ops {[op.op_id for op in mux_level]} are MUX-level, but no MUX mapping is pinned"
        )
    measuring = {op.op_id for op in mux_level if op.measured_by is None}
    planned = {op.op_id for op in plan.ops}
    delegated: dict[str, list[TaskRun]] = {}
    for op in mux_level:
        if op.measured_by is None:
            continue
        if op.measured_by in planned - measuring:
            raise ValueError(f"{op.op_id}: {op.measured_by} makes no MUX-level call of its own")
        delegated.setdefault(op.measured_by, []).append(op)
    for op in mux_level:
        if op.measured_by is None:
            members = delegated.get(op.op_id, [])
            check_members(op, members, muxes)
            for member in members:
                if (member.task_name, member.task_params()) != (op.task_name, op.task_params()):
                    raise ValueError(f"{member.op_id}: {op.op_id} makes another call than it")


def check_members(
    measuring: TaskRun | PlannedOp, members: Sequence[TaskRun | PlannedOp], muxes: MuxMapping
) -> None:
    """Refuse a MUX-level op (or its record sent to a worker process) that is not on its
    MUX's representative, or whose ``members`` are not delegated ops of the same planned call
    on other qubits of that MUX, one each.

    Raises:
        ValueError: The first rule broken, with the op that breaks it.
    """
    site = measuring.sites[0]
    representative = muxes.representatives_of([site]).get(site)
    if representative != site:
        raise ValueError(
            f"{measuring.op_id}: a MUX-level call runs on its MUX's representative "
            f"({representative}), not on {site}"
        )
    seen = {site}
    for member in members:
        if len(member.sites) != 1:
            raise ValueError(f"{member.op_id}: a member is one target, not {list(member.sites)}")
        other = member.sites[0]
        if member.measured_by != measuring.op_id:
            raise ValueError(
                f"{member.op_id}: measured by {member.measured_by}, not {measuring.op_id}"
            )
        if muxes.representatives_of([other]).get(other) != site:
            raise ValueError(f"{member.op_id}: {other} is not in the MUX that {site} measures")
        if other in seen:
            raise ValueError(f"{member.op_id}: {measuring.op_id} measures {other} twice")
        planned = (measuring.step_id, measuring.call_id, measuring.update_params)
        if (member.step_id, member.call_id, member.update_params) != planned:
            raise ValueError(f"{member.op_id}: {measuring.op_id} makes another call than it")
        seen.add(other)


def publication_drift(op: TaskRun | PlannedOp, task_cls: type[BaseTask]) -> str:
    """Why ``op`` (a planned op, or its record sent to a worker process) would publish
    elsewhere than it was planned to, or ``""``.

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


# --- Cancellation and guarded writes -----------------------------------------------


class Cancellation:
    """Set when a run is interrupted: from then on, a worker may only finish a write it
    had already started. ``lock`` is held only for these checks, never across a write.

    In a worker process, the driver's interrupt arrives as the cancel marker of the
    batch's ``fence_path`` instead (see :func:`~qdash.workflow.execution.execution_fence.\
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
class Writes:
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
    notes: dict[str, Mapping[str, Any]] = field(default_factory=dict)
    """Per target, the calibration note entries of its result, accepted or rejected, which
    nobody has published yet."""


class GuardedHistory(TaskHistoryRecorder):
    """The session's history recorder, closed to a job of an interrupted run that had not
    started persisting, so it can never turn a result recorded as failed into a completed
    one, nor record a run that starts after the interrupt. A run it already recorded may
    still end as failed, so none is left running."""

    def __init__(
        self, inner: TaskHistoryRecorder, cancellation: Cancellation, writes: Writes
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
class GuardedStore:
    """The calibration state store, closed to a job of an interrupted run that had not
    started writing; one that had may finish."""

    inner: RevisionedCalibrationStateStore
    cancellation: Cancellation
    writes: Writes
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
        attempted.update({name: stored_parts(item)[2] for name, item in parameters.items()})
        written = self.inner.apply_parameters(target, parameters, options)
        if written.applied:
            self.writes.applied[target.qid] = written
        return written

    def delete_parameter(
        self, target: CalibrationTarget, name: str, options: CalibrationWriteOptions
    ) -> CalibrationWriteResult:
        self._begin()
        return self.inner.delete_parameter(target, name, options)


def batch_guards(
    store: RevisionedCalibrationStateStore,
    history: TaskHistoryRecorder,
    cancellation: Cancellation,
    *,
    verify: Callable[[], None],
) -> tuple[GuardedStore, GuardedHistory, Writes]:
    """``store`` and ``history`` for one batch, closed once ``cancellation`` refuses it
    (unless it already began writing), with ``verify`` called before every write; and the
    record of what its writes asked and did."""
    writes = Writes()
    return (
        GuardedStore(store, cancellation, writes, verify=verify),
        GuardedHistory(history, cancellation, writes),
        writes,
    )


class RemoteBatchError(RuntimeError):
    """A batch failed in a worker process; it ends the batch, as an ambiguous device state
    would, when ``ambiguous`` (a lost worker, a batch started twice)."""

    def __init__(self, message: str, *, ambiguous: bool) -> None:
        super().__init__(message)
        self.abort_batch_retry = ambiguous


class RemoteRunCancelledError(RemoteBatchError, CancelledError):
    """A batch's run was cancelled or terminated in its worker process: it ends the whole run
    (see :func:`~qdash.workflow.execution.task.errors.is_run_ending`), not the batch alone."""

    def __init__(self, message: str) -> None:
        super().__init__(message, ambiguous=True)
