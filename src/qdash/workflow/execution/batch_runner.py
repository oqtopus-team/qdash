"""The batch runner the execution session shares between its driver and worker processes.

A scheduled batch runs on the ``TaskRunner`` the same way wherever it runs, on a driver thread
(:mod:`qdash.workflow.execution.session`) or in a Dask worker process
(:mod:`qdash.workflow.execution.dask_executor`):

1. The database states the batch is bound to are read again (:func:`read_snapshot`); a
   batch whose inputs moved on measures nothing.
2. Its task context is built with guarded writes and history (see
   :mod:`qdash.workflow.execution.guards`), its planned calls recorded on its task results
   (:func:`batch_context`), and a :func:`before_run_gate` refusing to measure once the run
   was cancelled, an input would expire, or the task would publish elsewhere than planned.
3. It runs on ``execute`` (one target) or ``execute_batch`` (several) with the snapshot
   pinned (:func:`run_on_v1`), and each target's task ID and outputs are read back
   (:func:`task_outputs`).

Only where the batch runs differs: what cancels it, the clock its deadline is on, the
backend session it measures with, and how its outcome travels back.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager, nullcontext
from copy import deepcopy
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, Protocol

from pydantic import BaseModel

from qdash.datamodel.task import TaskStatusModel
from qdash.datamodel.task_invocation import TaskInvocation
from qdash.repository.calibration_state import BulkRevisionReader, CalibrationTarget
from qdash.workflow.core import TargetId
from qdash.workflow.core.operation import thaw_value
from qdash.workflow.execution.task.context import TaskRunContext
from qdash.workflow.execution.task.errors import ends_batch, is_run_ending
from qdash.workflow.execution.task.types import TaskPersistenceError
from qdash.workflow.planning.task_parameters import INPUT, RUN, UPDATE_CALIBRATION_PARAMETERS

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterable, Mapping, Sequence
    from contextlib import AbstractContextManager

    from qdash.common.mux_mapping import MuxMapping
    from qdash.plugin_sdk import (
        BaseBackend,
        BaseTask,
        BatchCapability,
        ParamsApplyRecord,
        TaskResultProvider,
    )
    from qdash.plugin_sdk.backend import TaskResultParameters
    from qdash.plugin_sdk.batch_runner import BatchTargetKind
    from qdash.repository.calibration_state import (
        CalibrationWriteResult,
        RevisionedCalibrationStateStore,
    )
    from qdash.workflow.core.operation import ParamKey
    from qdash.workflow.execution.guards import GuardedStore
    from qdash.workflow.execution.record.record import ExecutionRecord
    from qdash.workflow.execution.task.inputs.snapshot_loader import SnapshotRecord
    from qdash.workflow.execution.task.results.history_recorder import TaskHistoryRecorder
    from qdash.workflow.execution.task.runner import BeforeRunStage
    from qdash.workflow.execution.task.types import TaskExecutionResult

__all__ = [
    "BatchProgress",
    "BatchRun",
    "HistoryTaskResultProvider",
    "OpResult",
    "Snapshot",
    "StoreCalibrationDataProvider",
    "TaskResultLookup",
    "batch_context",
    "batch_refusal",
    "before_run_gate",
    "call_invocation",
    "plan_invocations",
    "read_snapshot",
    "read_targets",
    "run_on_v1",
    "stored_parts",
    "task_outputs",
]


def stored_parts(item: object) -> tuple[Any, Any, str | None]:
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


class TaskResultLookup(Protocol):
    """Finds one stored task result, as ``MongoTaskResultHistoryRepository`` does."""

    def find_by_task_id(self, *, project_id: str, task_id: str) -> SnapshotRecord | None: ...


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


Snapshot = dict[str, tuple[dict[str, Any], frozenset[str]]]
"""Per site, what the database held for some parameter names (absent ones left out)."""


class _Pins(threading.local):
    def __init__(self) -> None:
        self.snapshot: Snapshot = {}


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
    def pinned(self, snapshot: Snapshot) -> Generator[None]:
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


def read_targets(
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
) -> Snapshot | None:
    """What ``store`` holds for the ``expected`` keys (read only), per site, or ``None`` when
    one is no longer in its expected ``(present, revision)`` state. Without a project,
    nothing is read and nothing is expected."""
    snapshot: Snapshot = {}
    if project_id is None:
        return snapshot
    by_site: dict[str, dict[str, tuple[bool, int]]] = {}
    for (site, name), state in expected:
        by_site.setdefault(site, {})[name] = state
    wanted = {site: frozenset(states) for site, states in by_site.items()}
    found = read_targets(store, project_id, chip_id, wanted)
    for site, (data, revisions) in found.items():
        states = by_site[site]
        if any((name in data, revisions.get(name, 0)) != s for name, s in states.items()):
            return None
        snapshot[site] = (data, wanted[site])
    return snapshot


# --- The V1 task context of a batch ------------------------------------------------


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


@dataclass
class BatchProgress:
    """How far a batch got: whether it reached the hardware, or was refused first because an
    input would expire or the run was cancelled. Set by its :func:`before_run_gate`."""

    started_hardware: bool = False
    expired: bool = False
    cancelled: bool = False


def batch_refusal(
    task: BaseTask,
    sites: Sequence[str],
    capability: BatchCapability | None,
    *,
    planned_disjoint: bool,
) -> str:
    """Why ``sites`` must not be measured together in one call of ``task``, or ``""``.

    The last check before the hardware, wherever the batch runs, on the task instance that
    measures it (built with the batch's own parameters, which may bound its runner): its
    runner must batch targets of their kind (``BatchSpec.target_kind``) and at most
    ``max_targets`` of them; a runner that needs disjoint resources only targets the plan
    kept apart (``planned_disjoint``: every op of the batch was planned so); and the backend
    measuring it must declare a ``BatchCapability`` (one that declares none measures one
    target per call, whatever profile the session was given) and measures at most its own
    bound of that kind. A single target is never refused here.
    """
    if len(sites) <= 1:
        return ""
    if capability is None:
        return (
            f"the backend declares no BatchCapability, so it measures one target per call, "
            f"not {len(sites)}"
        )
    couples = any(TargetId(site).kind == "coupling" for site in sites)
    kind: BatchTargetKind = "two_qubit" if couples else "one_qubit"
    name, runner = task.name, task.batch_runner
    if runner is None:
        return f"{name} has no batch execution, yet {len(sites)} targets share a call"
    spec = runner.batch_spec
    if spec.target_kind not in ("any", kind):
        return f"{name} batches {spec.target_kind} targets, not {kind} ones"
    if len(sites) > spec.max_targets:
        return f"{name} batches at most {spec.max_targets} targets, not {len(sites)}"
    if spec.disjoint_resources and not planned_disjoint:
        return f"{name} needs disjoint resources, which the plan did not keep its targets on"
    if len(sites) > capability.max_targets_for(kind):
        bound = capability.max_targets_for(kind)
        return f"the backend measures at most {bound} {kind} targets per call, not {len(sites)}"
    return ""


def before_run_gate(
    progress: BatchProgress,
    *,
    cancelled: Callable[[], bool],
    expired: Callable[[], bool],
    drift: Callable[[], str],
    lock: AbstractContextManager[Any] | None = None,
) -> Callable[[BeforeRunStage], None]:
    """The ``before_run`` V1 calls before the backend's pre-measurement checks, then right
    before it touches the hardware: it refuses once the run was ``cancelled``, once an input
    has ``expired`` (or would before the acquisition ends), and while the task would publish
    elsewhere than planned (``drift``: why, or ``""``). Checked under ``lock`` when given,
    so a run interrupted meanwhile sees the batch either refused or already measuring."""

    def before_run(stage: BeforeRunStage) -> None:
        with lock if lock is not None else nullcontext():
            if cancelled():
                progress.cancelled = not progress.started_hardware
                raise RuntimeError("run cancelled")
            if expired():
                progress.expired = True
                raise RuntimeError("inputs expired before measurement")
            # A task changed since the batch started (while the session was set up, say).
            why = drift()
            if why:
                raise RuntimeError(f"not measured: {why}")
            if stage == "measure":
                progress.started_hardware = True

    return before_run


def batch_context(
    *,
    username: str,
    execution_id: str,
    sites: Sequence[str],
    calib_dir: str,
    history: TaskHistoryRecorder,
    store: GuardedStore,
    update_params: bool,
    before_run: Callable[[BeforeRunStage], None],
    on_note: Callable[[str, Mapping[str, Any]], None],
    upstream_task_ids: Mapping[str, str],
    task_cls: type[BaseTask],
    invocations: Mapping[str, TaskInvocation | None],
    mux_mapping: MuxMapping | None = None,
) -> TaskRunContext:
    """The V1 task context one batch of ``task_cls`` runs on, its targets' planned calls
    recorded on their task results before anything runs. ``on_note`` receives the calibration
    note entries of each target, which the driver publishes once it accepted the result.
    ``mux_mapping`` is the run's MUX membership, which a MUX-level task fans its result out
    with; each member records its representative's planned call."""
    context = TaskRunContext(
        username=username,
        execution_id=execution_id,
        qids=list(sites),
        calib_dir=calib_dir,
        history_recorder=history,
        update_calibration_parameters=update_params,
        calibration_state=store,
        before_run=before_run,
        on_note=on_note,
        mux_mapping=mux_mapping,
    )
    context.set_upstream_task_ids_by_qid(dict(upstream_task_ids))
    plan_invocations(context, task_cls, invocations)
    return context


class OpResult(Protocol):
    """One target's result of a batch, as V1 reports it in this process or as a worker
    process sends it back (``TaskExecutionResult`` or ``DaskOpOutcome``)."""

    @property
    def success(self) -> bool: ...

    @property
    def message(self) -> str: ...

    @property
    def task_id(self) -> str: ...

    @property
    def published(self) -> bool: ...

    @property
    def calibration_write(self) -> CalibrationWriteResult | None: ...

    @property
    def native_export_undo(self) -> ParamsApplyRecord | None: ...


@dataclass
class BatchRun:
    """What one batch did on V1's task runner: the result of each target, and of each MUX
    member one's result was distributed to, the error that ended it (a persistence error keeps
    the results of the targets completed before it, one that leaves the device state unknown
    those of every target as far as each got, and any error the members'), and their
    task IDs and output parameters as V1 recorded them."""

    results: dict[str, TaskExecutionResult] = field(default_factory=dict)
    error: BaseException | None = None
    outputs: dict[str, tuple[str, dict[str, Any]]] = field(default_factory=dict)


def run_on_v1(
    *,
    task: BaseTask,
    backend: BaseBackend,
    context: TaskRunContext,
    record: ExecutionRecord,
    sites: Sequence[str],
    provider: StoreCalibrationDataProvider,
    snapshot: Snapshot,
    fan_out: Mapping[str, Sequence[str]],
) -> BatchRun:
    """Run a batch on ``task`` (built with its parameters, the instance
    :func:`batch_refusal` checked) on V1's task runner, with the backend reading
    ``snapshot`` pinned: ``execute`` for one target, ``execute_batch`` for several. A
    MUX-level task's result goes to the members ``fan_out`` names for its target, and to no
    other. Whatever it raises ends it, and is reported, never raised: a cancellation or
    termination of the run too (see :func:`is_run_ending`), so its caller learns what was
    written before it ends the run. Only an interrupt of the process is raised."""
    run = BatchRun()
    members: dict[str, TaskExecutionResult] = {}
    targets: dict[str, TaskExecutionResult] = {}
    try:
        with provider.pinned(snapshot):
            if len(sites) == 1:
                _, result = context.runner.execute(
                    task,
                    backend,
                    sites[0],
                    record,
                    members=fan_out.get(sites[0], ()),
                    member_results=members,
                    target_results=targets,
                )
                run.results = {sites[0]: result}
            else:
                _, found = context.runner.execute_batch(
                    task,
                    backend,
                    list(sites),
                    record,
                    fan_out,
                    member_results=members,
                    target_results=targets,
                )
                run.results = dict(found)
    except TaskPersistenceError as err:
        # Targets the batch completed before the failure keep their results.
        run.error, run.results = err, dict(err.results)
    except BaseException as err:
        if not isinstance(err, Exception) and not is_run_ending(err):
            raise
        run.error = err
        if ends_batch(err):
            # What each target stored and exported before it is to be taken back.
            run.results = targets
    run.results.update(members)
    run.outputs = task_outputs(
        context, type(task), [*sites, *(site for group in fan_out.values() for site in group)]
    )
    return run
