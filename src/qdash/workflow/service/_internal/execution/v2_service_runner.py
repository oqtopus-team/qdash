"""Run a calibration spec on Workflow Core V2, with the runtime's lifecycle and records.

Every calibration (``CalibrationSession.run`` and the calibration run flow) runs here. The
V1 step runtime that once ran a run's steps one after another is retired:
``QDASH_WORKFLOW_ENGINE`` may still say ``v2``, while ``v1`` is refused (see
:func:`workflow_engine`).

A run plans, identifies and reserves itself as the V1 runtime did: one
``calibration_plan`` and its ``plan_digest``, one run identity (``NOTE_RUN_KEY``,
``NOTE_SESSION_KEY``), one reservation of the whole plan, released however the run ends.
It then lowers the spec and runs it with :func:`~qdash.workflow.engine.v2_runner.run_spec`:

- Each calibration segment (consecutive steps V2 schedules op by op) runs in one owned
  Execution for its qubits, appended to ``runtime.run_execution_ids``. Its note records
  the steps it runs (``v2_segment``) and the target plan of each (``target_plan``); each
  task result records its planned call (``invocation``) and its upstream task.
- Each barrier (a filter, a CR schedule, a ConfigureAll, a hardware-mode step such as a
  MUX-level bring-up, ``parallel_batch`` or ``simultaneous_spectroscopy``) runs on the step
  runtime: a transform step in its own Execution, any other step in an owned Execution of
  its own.
- After a barrier every later step is planned again on the candidates it left and the
  calibration it wrote.

Each step's result is built from its ops as the step runtime records it (the calls in
order, a call skipped after a failure), so filters, the returned ``StepResultsDict`` and a
``CalibrationResult`` read as they always did. Batches run in Dask worker
processes, each with the resources a :class:`RuntimeWorkerFactory` builds; with
``V2RunOptions(in_process=True)`` they run on threads of this process instead.

Only steps a calibration spec can express run: a custom runtime ``Step`` subclass has no
spec to lower, and is refused before anything is reserved.
"""

from __future__ import annotations

import contextlib
import logging
import os
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Final, Literal

from prefect import get_run_logger

from qdash.common.execution_resources import UNCONFIRMED_WORKERS_NOTE_KEY
from qdash.plugin_sdk import TargetPlan, TopologyView, WiringCapability
from qdash.workflow.backends.adapters import resolve_backend_class_capability
from qdash.workflow.backends.registry import backend_class
from qdash.workflow.engine.v2_bridge import UnconfirmedWorkerError
from qdash.workflow.engine.v2_graph import BarrierSegment, CalibrationSegment, PlanningContext
from qdash.workflow.engine.v2_runner import run_spec
from qdash.workflow.service._internal.execution.call_results import (
    STOPPED_AFTER_FAILURE,
    failed_entry,
    skipped_entry,
    success_entry,
    summarize_target,
)
from qdash.workflow.service._internal.execution.step_records import (
    calibration_plan,
    configured_layout,
    run_transform_step,
    step_note,
    step_results,
)
from qdash.workflow.service._internal.execution.v2_worker_factory import RuntimeWorkerFactory
from qdash.workflow.service._internal.pair_planning import (
    calibration_state,
    chip_couplings,
    chip_topology,
    coupling_pair,
    resolve_pair_planner,
)
from qdash.workflow.v2 import TargetId

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from qdash.datamodel.calibration_spec import CalibrationSpec, CalibrationSpecTargets
    from qdash.plugin_sdk import BaseBackend, TargetPlanner
    from qdash.workflow.engine.execution.record import ExecutionRecord
    from qdash.workflow.engine.v2_bridge import (
        RemoteBatchExecutor,
        SessionReusePolicy,
        V2ExecutionSession,
        V2OpResult,
        V2RunSummary,
    )
    from qdash.workflow.engine.v2_dask import (
        DaskBatchExecutor,
        DaskBatchOutcome,
        DaskBatchRequest,
        WorkerFactory,
        WorkerResources,
    )
    from qdash.workflow.engine.v2_graph import ExecutionSegment
    from qdash.workflow.engine.v2_runner import SegmentOutcome
    from qdash.workflow.service._internal.plan_approval import ApprovedPlanCheck
    from qdash.workflow.service._internal.runtime import CalibrationRuntime
    from qdash.workflow.service._internal.settings import RuntimeSettings, WorkerSpec
    from qdash.workflow.service._internal.types import (
        CallResultDict,
        StepResultsDict,
        TargetCallSummaryDict,
    )
    from qdash.workflow.service.results import OneQubitResult, TwoQubitResult
    from qdash.workflow.service.steps.base import Step
    from qdash.workflow.service.steps.context import StepContext
    from qdash.workflow.service.targets import Target
    from qdash.workflow.v2 import HardwareProfile

__all__ = [
    "ENGINE_ENV",
    "NOTE_ENGINE_KEY",
    "NOTE_SEGMENT_KEY",
    "V2RunOptions",
    "WorkflowEngine",
    "run_spec_steps",
    "spec_of_steps",
    "spec_targets",
    "workflow_engine",
]

logger = logging.getLogger(__name__)

ENGINE_ENV: Final = "QDASH_WORKFLOW_ENGINE"
"""Environment variable naming the workflow engine: ``v2``, the only one (and the default);
``v1``, retired, is refused."""
NOTE_ENGINE_KEY: Final = "workflow_engine"
"""Execution note key naming the engine that ran the step (set on V2 runs only)."""
NOTE_SEGMENT_KEY: Final = "v2_segment"
"""Execution note key of a V2 calibration segment: its id and the keys of its steps."""

WorkflowEngine = Literal["v2"]

_KEEP_RESERVATION: Final = (
    "The run keeps its hardware reservation: check that each worker ended (its fence is "
    "no longer held, or its process is gone), then release the project's execution lock "
    "(POST /admin/execution-locks/{project_id}/release)"
)


def workflow_engine(value: str | None = None) -> WorkflowEngine:
    """The engine ``value`` names, else ``QDASH_WORKFLOW_ENGINE``: ``v2`` when unset or
    blank, the only engine there is. Case and surrounding spaces are ignored.

    Raises:
        ValueError: It names ``v1``, which is retired, or anything but ``v2``.
    """
    raw = os.environ.get(ENGINE_ENV) if value is None else value
    text = (raw or "").strip().lower()
    if text in ("", "v2"):
        return "v2"
    if text == "v1":
        msg = (
            f"{ENGINE_ENV}=v1 is retired: every calibration runs on Workflow Core V2. "
            f"Unset {ENGINE_ENV} (or set it to 'v2')"
        )
        raise ValueError(msg)
    raise ValueError(f"{ENGINE_ENV} must be 'v2' or unset, got {raw!r}")


@dataclass(frozen=True)
class V2RunOptions:
    """How a V2 run executes its batches.

    By default each batch runs in a Dask worker process of the run's cluster, at most
    ``max_workers`` at once (``QDASH_MAX_PARALLEL_WORKERS`` when omitted), with the
    resources the run's :class:`RuntimeWorkerFactory` builds there. ``in_process`` runs
    them on threads of this process instead (``max_workers``, default 1), with
    ``resources`` (by default built as a worker builds them). ``batch_executor`` sends
    the batches to worker processes of its own instead of the run's Dask cluster.
    ``planners`` replace target planners of the registry by name, and ``topology`` the
    chip's own (read from its qubit and coupling records).
    """

    in_process: bool = False
    max_workers: int | None = None
    session_reuse: SessionReusePolicy = "safe"
    profile: HardwareProfile | None = None
    resources: WorkerResources | None = None
    planners: Mapping[str, TargetPlanner] = field(default_factory=dict)
    topology: TopologyView | None = None
    batch_executor: RemoteBatchExecutor | None = None


def spec_targets(targets: Target) -> CalibrationSpecTargets:
    """The spec form of the runtime ``targets``.

    Raises:
        ValueError: ``targets`` have no spec form (only qubit, MUX and coupling targets do).
    """
    from qdash.datamodel.calibration_spec import CalibrationSpecTargets
    from qdash.workflow.service.targets import CouplingTargets, MuxTargets, QubitTargets

    if isinstance(targets, CouplingTargets):
        return CalibrationSpecTargets(pairs=[[c, t] for c, t in targets.pairs])
    if isinstance(targets, MuxTargets):
        return CalibrationSpecTargets(
            mux_ids=list(targets.mux_ids), exclude_qids=list(targets.exclude_qids)
        )
    if isinstance(targets, QubitTargets):
        return CalibrationSpecTargets(qids=list(targets.qids))
    msg = f"A calibration runs on qubit, MUX or coupling targets, not {type(targets).__name__}"
    raise ValueError(msg)


def spec_of_steps(targets: Target, steps: Sequence[Any]) -> CalibrationSpec:
    """The calibration spec of validated spec ``steps`` on ``targets``, as V2 lowers it.

    Raises:
        ValueError: A step is a runtime ``Step`` (a custom ``Step`` subclass, say), which has
            no spec to lower, or the targets have no spec form.
    """
    from qdash.datamodel.calibration_spec import CalibrationSpec
    from qdash.workflow.service.steps.base import Step

    runtime_only = [type(step).__name__ for step in steps if isinstance(step, Step)]
    if runtime_only:
        msg = (
            "A calibration runs only calibration spec steps (qdash.calibration definitions "
            f"or spec mappings); runtime steps {runtime_only} have no spec to lower. Custom "
            "Step subclasses are no longer supported: express the step with the built-in "
            "steps (OneQubit, TwoQubit, BringUp, filters, ConfigureAll)"
        )
        raise ValueError(msg)
    return CalibrationSpec.model_validate(
        {
            "spec_version": 3,
            "targets": spec_targets(targets),
            "steps": list(steps),
        }
    )


def run_spec_steps(
    runtime: CalibrationRuntime,
    spec: CalibrationSpec,
    targets: Target,
    steps: Sequence[Step],
    *,
    approved_plan: ApprovedPlanCheck | None = None,
    options: V2RunOptions | None = None,
) -> StepResultsDict:
    """Run ``spec`` on V2 in ``runtime``, reserving, planning and recording it (see the
    module docstring).

    ``steps`` are the runtime steps built from ``spec.steps``, in order; ``targets`` the
    run's targets (after any override). The run's ``default_run_parameters`` and per-task
    defaults are the runtime's.

    A worker process never seen to end (its batch's outcome was lost) fails the segment's
    Execution with :class:`~qdash.workflow.engine.v2_bridge.UnconfirmedWorkerError`, naming
    each batch, its fence path and why, and the run's reservation is then kept rather than
    released: it may still measure, so nothing else may run on its hardware until an
    operator confirmed it ended and released the execution lock. Any other ending releases
    the reservation.

    Raises:
        RuntimeError: ``runtime`` is a worker's.
        UnconfirmedWorkerError: A worker process was never seen to end.
        ValueError: ``steps`` are not the spec's, or the run is refused before anything is
            reserved (a step's preflight, or lowering and planning refuse the spec).
    """
    from qdash.workflow.service._internal.run_resources import plan_run_resources
    from qdash.workflow.service.steps.sequence import StepSequence

    if runtime.is_worker:
        raise RuntimeError("A worker session cannot run a calibration's steps")
    _check_steps(spec, steps)
    run_logger = get_run_logger()
    runtime.run_active = True
    original_settings = runtime.settings
    run = _V2Run(runtime, spec, targets, options or V2RunOptions())
    try:
        mux_mapping = runtime.mux_mapping
        wiring = resolve_backend_class_capability(
            backend_class(runtime.backend_name), WiringCapability
        )
        if wiring is not None:
            wiring.validate_mux_mapping(mux_mapping)
        qids = targets.to_qids(
            runtime.chip_id, mux_mapping=mux_mapping, backend_name=runtime.backend_name
        )
        sequence = StepSequence(steps)
        for step in sequence:
            step.preflight(runtime)
            step.preflight_targets(runtime, targets)
        _check_listed_pairs(runtime, targets, run.options.topology)
        if approved_plan is not None:
            approved_plan(
                targets=targets,
                qids=qids,
                steps=list(sequence),
                default_run_parameters=runtime.default_run_parameters,
                task_parameters=runtime.task_parameters,
            )
        plan = calibration_plan(runtime, list(sequence))
        runtime.plan_digest = plan["digest"]
        identity = runtime.calibration_note(original_settings.flow_name)
        runtime.run_identity = dict(identity)
        runtime.run_execution_ids = []
        run_note = {
            **(original_settings.note or {}),
            "calibration_plan": plan,
            **identity,
            NOTE_ENGINE_KEY: "v2",
        }
        runtime.acquire_resource_scope(
            plan_run_resources(
                runtime.chip_id,
                targets,
                steps,
                mux_mapping=mux_mapping,
                backend_name=runtime.backend_name,
            )
        )
        run_logger.info("Starting V2 calibration run with %s steps", len(sequence))
        run.execute(list(sequence), qids, run_note)
        run_logger.info("V2 calibration run completed successfully")
    except BaseException as exc:
        with contextlib.suppress(Exception):
            run_logger.exception("V2 calibration run aborted by %s", type(exc).__name__)
        raise
    finally:
        runtime.settings = original_settings
        runtime.configuration_mode = original_settings.configuration_mode
        runtime.plan_digest = None
        runtime.run_active = False
        runtime.transform_record = None
        held = run.unconfirmed_workers()
        if held:
            # A worker may still drive the hardware: the reservation stays held, so no
            # other run reaches these resources until an operator confirmed the worker
            # ended and released the execution lock.
            run_logger.error(
                "Keeping the hardware reservation: worker processes never seen to end: %s",
                held,
            )
        else:
            runtime.release_lock_if_acquired()
    return step_results(run.ctx, run.transform_results)


def _check_listed_pairs(
    runtime: CalibrationRuntime, targets: Target, topology: TopologyView | None
) -> None:
    """Refuse a listed ``(control, target)`` pair that is no directed coupling of the chip.

    A run plans on the chip's couplings in both directions (a planner picks the one it
    runs), but a listed pair runs exactly as written, so it must be a coupling the chip
    records in that direction: its coupling records, or the couplings of the run's own
    ``topology`` when it has one.

    Raises:
        ValueError: A listed pair is no directed coupling of the chip.
    """
    from qdash.workflow.service.targets import CouplingTargets

    if not isinstance(targets, CouplingTargets):
        return
    if topology is not None:
        known = {TargetId.coupling(control, target).id for control, target in topology.couplings}
    else:
        from qdash.workflow.service._internal.round_checks import chip_coupling_ids

        known = chip_coupling_ids(runtime.project_id, runtime.chip_id)
    listed = [TargetId.coupling(control, target).id for control, target in targets.pairs]
    unknown = [pair for pair in listed if pair not in known]
    if unknown:
        msg = (
            f"Coupling pairs not found on chip {runtime.chip_id}: {unknown}; a listed pair "
            "runs in its written direction, which must be a coupling the chip records"
        )
        raise ValueError(msg)


def _check_steps(spec: CalibrationSpec, steps: Sequence[Step]) -> None:
    """Refuse runtime steps that are not the ones built from ``spec``'s steps."""
    if len(steps) != len(spec.steps):
        msg = f"the spec has {len(spec.steps)} steps, but {len(steps)} runtime steps were given"
        raise ValueError(msg)
    for index, (step, written) in enumerate(zip(steps, spec.steps, strict=True), start=1):
        if type(step).__name__ != written.type:
            msg = f"step {index} is a {written.type} in the spec, but a {type(step).__name__}"
            raise ValueError(msg)


class _SwitchingExecutor:
    """The run's Dask batch executor, sending each batch with the worker factory of the
    run's current settings: a ConfigureAll that selects a layout gives later batches
    workers set up for it."""

    def __init__(self, executor: DaskBatchExecutor, factory: WorkerFactory) -> None:
        self.executor = executor
        self.factory = factory

    @property
    def worker_factory(self) -> WorkerFactory:
        return self.factory

    def fence_path(self) -> str:
        return self.executor.fence_path()

    def submit(self, request: DaskBatchRequest) -> Any:
        return self.executor.submit(request)

    def outcome(self, request: DaskBatchRequest, future: Any) -> DaskBatchOutcome:
        return self.executor.outcome(request, future)

    def revoke(self, fence_path: str) -> bool:
        return self.executor.revoke(fence_path)

    def release(self, fence_path: str) -> None:
        self.executor.release(fence_path)


class _V2Run:
    """One V2 run of a spec on an owner runtime: the session, the steps' Executions, and
    the step context its barriers and results share."""

    def __init__(
        self,
        runtime: CalibrationRuntime,
        spec: CalibrationSpec,
        targets: Target,
        options: V2RunOptions,
    ) -> None:
        from qdash.workflow.service.steps.context import StepContext

        self.runtime = runtime
        self.spec = spec.model_copy(
            update={"default_run_parameters": dict(runtime.default_run_parameters)}
        )
        self.targets = targets
        self.options = options
        self.ctx: StepContext = StepContext()
        self.transform_results: dict[str, dict[str, Any]] = {}
        self.base_settings: RuntimeSettings = runtime.settings
        self.started = False
        self.open_segment: contextlib.ExitStack | None = None
        self.steps: dict[str, Step] = {}
        self.indexes: dict[str, int] = {}
        self.run_note: dict[str, Any] = {}
        self.session: V2ExecutionSession | None = None
        self.remote: _SwitchingExecutor | None = None
        self.qids: list[str] = []
        self.topology: TopologyView | None = None

    # -- Run ------------------------------------------------------------------------

    def execute(self, steps: list[Step], qids: list[str], run_note: dict[str, Any]) -> None:
        """Run the spec: plan, lower, and run every segment, closing any Execution left
        open by an error."""
        self.qids = list(qids)
        self.run_note = run_note
        self.ctx.candidate_qids = list(qids)
        nodes = self.spec.logical_graph().nodes
        self.steps = {node.key: step for node, step in zip(nodes, steps, strict=True)}
        self.indexes = {node.key: node.index for node in nodes}
        with contextlib.ExitStack() as resources:
            session = self._session(resources)
            self.session = session
            planning = self._planning(session.backend, frozenset(qids))
            try:
                run_spec(
                    self.spec,
                    session,
                    planning=planning,
                    task_registry=session.task_registry,
                    execution_factory=self._open_segment,
                    step_targets=self._step_targets(session.backend, planning),
                    barrier_runner=self._run_barrier,
                    replan=self._replan,
                    retarget=self._retarget,
                    backend=session.backend,
                    on_segment_complete=self._segment_complete,
                    plan_digest=self.runtime.plan_digest,
                )
            except BaseException as exc:
                # However the run stops (an error, an interrupt), a worker never seen to
                # end is recorded on the open Execution before it closes, so the terminal
                # hooks keep the reservation too.
                held = self.unconfirmed_workers()
                if held:
                    try:
                        self._note_unconfirmed(held)
                    except Exception:
                        # The reservation is still kept below; the Execution still closes.
                        logger.exception("Workers never seen to end were not noted: %s", held)
                self._close_segment(exc)
                raise

    def _session(self, resources: contextlib.ExitStack) -> V2ExecutionSession:
        """The run's V2 session: on Dask worker processes, or on this process's threads."""
        from qdash.workflow.engine.v2_bridge import V2ExecutionSession
        from qdash.workflow.service._internal.execution.dask_runner import (
            resolve_max_parallel_workers,
        )

        runtime, options = self.runtime, self.options
        factory = RuntimeWorkerFactory.of(runtime.worker_spec(), self.qids)
        own = options.resources if options.resources is not None else factory()
        mapping = runtime.mux_mapping
        qid_to_mux = {qid: mux for qid in self.qids if (mux := mapping.find_mux(qid)) is not None}
        # The device's couplings are undirected: each once, lower qubit first.
        couplings = [
            coupling_pair(coupling) for coupling in chip_couplings(self._topology(), self.qids)
        ]
        batch_executor = None
        if options.in_process:
            workers = options.max_workers or 1
            own.backend.connect()
            # The session's backend when the run ends: a ConfigureAll may have replaced it.
            resources.callback(self._disconnect_backend)
        elif options.batch_executor is not None:
            workers = options.max_workers or 1
            batch_executor = options.batch_executor
        else:
            workers = options.max_workers or resolve_max_parallel_workers()
            batch_executor = self._dask_executor(resources, factory)
        return V2ExecutionSession(
            own.backend,
            state_store=own.state_store,
            history=own.history,
            username=runtime.username,
            chip_id=runtime.chip_id,
            calib_dir="",
            project_id=runtime.project_id,
            qid_to_mux=qid_to_mux,
            couplings=couplings,
            task_registry=own.task_registry,
            task_result_provider=own.task_result_provider,
            profile=options.profile,
            max_workers=workers,
            session_reuse=options.session_reuse,
            batch_executor=batch_executor,
        )

    def _disconnect_backend(self) -> None:
        if self.session is not None:
            self.session.backend.disconnect()

    def unconfirmed_workers(self) -> dict[str, tuple[str | None, str]]:
        """The run's worker processes never seen to end, by batch: fence path and why."""
        session = self.session
        return session.unconfirmed_worker_details() if session is not None else {}

    def _dask_executor(
        self, resources: contextlib.ExitStack, factory: WorkerFactory
    ) -> _SwitchingExecutor:
        from qdash.workflow.engine.execution_fence import execution_fence_dir
        from qdash.workflow.engine.v2_dask import DaskBatchExecutor
        from qdash.workflow.service._internal.execution.dask_runner import dask_client

        client = resources.enter_context(dask_client(self.options.max_workers))
        fences = resources.enter_context(execution_fence_dir())
        executor = resources.enter_context(DaskBatchExecutor(client, factory, str(fences)))
        self.remote = _SwitchingExecutor(executor, factory)
        return self.remote

    # -- Planning ---------------------------------------------------------------------

    def _topology(self) -> TopologyView:
        """The chip's qubits and couplings, each coupling in both directions (a planner
        picks the direction it runs), read once per run."""
        if self.topology is None:
            self.topology = self.options.topology or chip_topology(
                self.runtime.project_id, self.runtime.chip_id
            )
        return self.topology

    def _planning(self, backend: BaseBackend, candidates: frozenset[str]) -> PlanningContext:
        from qdash.workflow.v2.adapter import load_wiring

        runtime = self.runtime
        topology = self._topology()
        mapping = runtime.mux_mapping
        return PlanningContext(
            chip_id=runtime.chip_id,
            candidate_qids=candidates,
            topology=topology,
            wiring=load_wiring(backend, runtime.chip_id),
            qid_to_mux={
                qid: mux for qid in topology.qubits if (mux := mapping.find_mux(qid)) is not None
            },
            calibration_state=self._calibration_state(candidates, topology),
            backend_capabilities=frozenset(
                type(capability).__name__ for capability in backend.get_capabilities()
            ),
            backend=backend,
            planners=dict(self.options.planners),
        )

    def _calibration_state(
        self, candidates: frozenset[str], topology: TopologyView
    ) -> dict[str, dict[str, Any]]:
        """What the store holds now for the candidate qubits and the couplings among them."""
        session = self.session
        if session is None:
            return {}
        return calibration_state(
            session.state_store,
            project_id=self.runtime.project_id,
            chip_id=self.runtime.chip_id,
            candidates=candidates,
            topology=topology,
        )

    def _step_targets(
        self, backend: BaseBackend, planning: PlanningContext
    ) -> dict[str, list[str]]:
        """The targets each V2 step is given: a manual step its rounds', a two-qubit step
        the run's pairs, or, when only the identity planner would plan it, the chip's
        couplings among the run's qubits. Any other step plans among the candidates."""
        from qdash.datamodel.calibration_spec import TwoQubitStep, step_manual_rounds
        from qdash.workflow.service.targets import CouplingTargets

        given: dict[str, list[str]] = {}
        nodes = self.spec.logical_graph().nodes
        for node, step in zip(nodes, self.spec.steps, strict=True):
            manual = step_manual_rounds(step)
            if manual is not None:
                # A qubit round names qubits; a pair round names (control, target) pairs.
                given[node.key] = list(
                    dict.fromkeys(
                        item if isinstance(item, str) else TargetId.coupling(*item).id
                        for round_ in manual[1]
                        for item in round_
                    )
                )
                continue
            if not isinstance(step, TwoQubitStep) or step.targets_from is not None:
                continue
            if isinstance(self.targets, CouplingTargets):
                given[node.key] = [TargetId.coupling(c, t).id for c, t in self.targets.pairs]
            elif (
                planning.topology is not None
                and resolve_pair_planner(step.scheduler, backend, planning.planners).name
                == "identity"
            ):
                # The identity planner runs only the targets it is given.
                given[node.key] = chip_couplings(planning.topology, self.qids)
        return given

    def _replan(
        self, segment: BarrierSegment, result: Any, planning: PlanningContext
    ) -> PlanningContext:
        """What the run knows after a barrier: the candidates it left and the calibration
        the store holds now."""
        candidates = frozenset(self.ctx.candidate_qids)
        topology = planning.topology or TopologyView()
        return replace(
            planning,
            candidate_qids=candidates,
            calibration_state=self._calibration_state(candidates, topology),
        )

    def _retarget(self, segment: BarrierSegment, result: Any) -> dict[str, TargetPlan]:
        """After a CR schedule, its groups for every later automatic two-qubit step that
        names no planner and no source step: they run group after group, as the schedule
        planned them, less the pairs on qubits a later filter dropped."""
        from qdash.datamodel.calibration_spec import TwoQubitStep

        if segment.node.type != "GenerateCRSchedule":
            return {}
        groups = self.ctx.metadata.get("cr_schedule") or []
        ordered = tuple(
            group_ids
            for group in groups
            if (group_ids := tuple(TargetId.coupling(c, t).id for c, t in group))
        )
        plan = TargetPlan(
            selected_targets=tuple(pair for group in ordered for pair in group),
            ordering_groups=ordered or None,
            metadata={"planner": "generate_cr_schedule", "source_step": segment.node.key},
        )
        nodes = self.spec.logical_graph().nodes
        return {
            node.key: plan
            for node, step in zip(nodes, self.spec.steps, strict=True)
            if node.index > segment.node.index
            and isinstance(step, TwoQubitStep)
            and step.execution_mode != "manual"
            and step.scheduler is None
            and step.targets_from is None
        }

    # -- Executions -------------------------------------------------------------------

    def _enter_step(self, key: str, *, transform: bool, extra: Mapping[str, Any]) -> None:
        """Give the runtime the settings of the Execution the step at ``key`` opens next,
        keeping the run reservation (the first one keeps the execution ID reserved)."""
        step = self.steps[key]
        flow_name = self.base_settings.flow_name
        has_flow_name = flow_name is not None and flow_name != ""
        note = step_note(
            self.run_note,
            step,
            index=self.indexes[key],
            key=key,
            transform=transform,
            run_name=flow_name,
        )
        settings = self.base_settings.with_metadata(
            flow_name=f"{flow_name}_{step.name}" if has_flow_name else step.name,
            note={**note, **extra},
        )
        if self.started:
            self.runtime.start_next_step(settings)
        else:
            self.runtime.settings = settings
            self.started = True

    def _open_segment(self, segment: CalibrationSegment) -> ExecutionRecord:
        """Open the owned Execution a calibration segment runs in, for its qubits, after
        checking each of its steps against the run's current qubits (manual rounds must
        name exactly them), before anything of the segment is opened or measured."""
        runtime, session = self.runtime, self.session
        keys = [node.key for node in segment.steps]
        for key in keys:
            self.steps[key].check_candidates(runtime, self.ctx.candidate_qids)
        segment_note = {"segment_id": segment.segment_id, "step_keys": keys}
        self._enter_step(keys[0], transform=False, extra={NOTE_SEGMENT_KEY: segment_note})
        qids = sorted({qid for op in segment.plan.ops for qid in op.qubits})
        stack = contextlib.ExitStack()
        stack.enter_context(runtime.owned_execution(qids, connect_backend=False))
        self.open_segment = stack
        if runtime.execution_id is not None:
            runtime.run_execution_ids.append(runtime.execution_id)
        record = runtime.execution_record
        if record is None:
            raise RuntimeError(f"{segment.segment_id} opened no Execution")
        if session is not None:
            # Task data goes under the segment's own Execution.
            session.calib_dir = record.calib_data_path
        return record

    def _close_segment(self, error: BaseException | None = None) -> None:
        """Close the open segment's Execution: completed, or as ``error`` ends it."""
        stack, self.open_segment = self.open_segment, None
        if stack is None:
            return
        if error is None:
            stack.close()
        else:
            stack.__exit__(type(error), error, error.__traceback__)

    def _segment_complete(self, segment: ExecutionSegment, outcome: SegmentOutcome) -> None:
        if isinstance(segment, CalibrationSegment) and outcome.summary is not None:
            held = self.unconfirmed_workers()
            if held:
                self._note_unconfirmed(held)
                # Fails the segment's Execution with each batch, its fence and why.
                raise UnconfirmedWorkerError(held, action=_KEEP_RESERVATION)
            self._record_segment(segment, outcome.summary)
            self._close_segment()

    def _note_unconfirmed(self, held: Mapping[str, tuple[str | None, str]]) -> None:
        """Persist the workers never seen to end on the open segment's Execution, so the
        terminal hooks and reconciliation, in other processes, keep the reservation too."""
        record = self.runtime.execution_record
        if record is None:
            return
        record.update_note(
            UNCONFIRMED_WORKERS_NOTE_KEY,
            {
                batch_id: {"fence_path": fence, "reason": reason}
                for batch_id, (fence, reason) in sorted(held.items())
            },
        )

    # -- Barriers ---------------------------------------------------------------------

    def _run_barrier(self, segment: BarrierSegment) -> StepContext:
        """Run a barrier step on the step runtime, in an Execution of its own."""
        from qdash.workflow.service.steps.base import TransformStep

        key, runtime = segment.node.key, self.runtime
        step = self.steps[key]
        if isinstance(step, TransformStep):
            self._enter_step(key, transform=True, extra={})
            self.ctx, self.transform_results[key] = run_transform_step(
                runtime, step, self.targets, self.ctx
            )
            return self.ctx
        runtime.validate_resource_scope({"qids": self.ctx.candidate_qids})
        layout = configured_layout(step)
        if layout is not None:
            # The step, the steps after it and their workers share the layout.
            self.base_settings = self.base_settings.with_configuration_mode(layout)
            runtime.configuration_mode = layout
        self._enter_step(key, transform=False, extra={})
        with runtime.owned_execution(
            self.ctx.candidate_qids, connect_backend=step.connect_parent_backend
        ):
            if runtime.execution_id is not None:
                runtime.run_execution_ids.append(runtime.execution_id)
            self.ctx = step.execute(runtime, self.targets, self.ctx)
            if layout is not None:
                self._switch_backend(runtime.worker_spec())
        return self.ctx

    def _switch_backend(self, spec: WorkerSpec) -> None:
        """Measure from now on with backends set up for ``spec``'s settings (a layout a
        ConfigureAll selected): worker processes get a factory of them, which closes their
        old session before opening one; in this process the old backend is disconnected
        and replaced by one built for them, which the next batch connects (the barrier
        made it set its session up again)."""
        factory = RuntimeWorkerFactory.of(spec, self.qids)
        if self.remote is not None:
            self.remote.factory = factory
        session = self.session
        if session is None:
            return
        if self.options.in_process:
            session.backend.disconnect()
        session.backend = factory.backend(spec)

    # -- Results ----------------------------------------------------------------------

    def _record_segment(self, segment: CalibrationSegment, summary: V2RunSummary) -> None:
        """Record each step of ``segment`` in the run's context, and its
        per-target results as the step's stage result in the segment's Execution."""
        from qdash.workflow.service.results import build_two_qubit_result
        from qdash.workflow.service.steps import BringUp, TwoQubit

        by_step: dict[str, list[V2OpResult]] = {}
        for op in summary.op_results:
            by_step.setdefault(op.step_id, []).append(op)
        for node in segment.steps:
            step = self.steps[node.key]
            results = _target_results(step, by_step.get(node.key, []))
            result: OneQubitResult | TwoQubitResult
            if isinstance(step, TwoQubit):
                result = build_two_qubit_result(results, node.key)
            else:
                result = _one_qubit_result(step, results, node.key)
                if isinstance(step, BringUp):
                    self.ctx.metadata["bringup"] = result
            self.ctx.record_step_result(node.key, result)
            if results:
                self.runtime.record_stage_result(step.name, dict(results))


def _one_qubit_result(
    step: Step, results: Mapping[str, TargetCallSummaryDict], step_id: str
) -> OneQubitResult:
    from qdash.workflow.service.results import build_one_qubit_result
    from qdash.workflow.service.steps import BringUp

    extract = step.extract_metrics if isinstance(step, BringUp) else None
    return build_one_qubit_result({"v2": dict(results)}, step_id, extract)


def _target_results(step: Step, ops: Iterable[V2OpResult]) -> dict[str, TargetCallSummaryDict]:
    """Each target's result of ``step``, as the step runtime records it: its calls in order,
    a call the engine skipped after a failure of the target's as skipped, and any other
    call that did not succeed as failed with why."""
    from qdash.workflow.service.steps.base import CalibrationStep

    if not isinstance(step, CalibrationStep):
        return {}
    by_site: dict[str, dict[str, V2OpResult]] = {}
    for op in ops:
        by_site.setdefault(op.site, {})[op.call_id] = op
    results: dict[str, TargetCallSummaryDict] = {}
    for site, by_call in by_site.items():
        calls: list[CallResultDict] = []
        failed: str | None = None
        for call in step.calls():
            op = by_call.get(call.resolved_call_id)
            if op is None:
                continue
            if op.status == "succeeded":
                output = {**op.output, **({"task_id": op.task_id} if op.task_id else {})}
                calls.append(success_entry(call, output))
            elif op.status == "skipped" and failed is not None:
                calls.append(skipped_entry(call, STOPPED_AFTER_FAILURE, failed))
            else:
                error = op.error or f"not run ({op.status})"
                calls.append(failed_entry(call, op.task_id or None, error))
                failed = call.resolved_call_id
        results[site] = summarize_target(calls)
    return results
