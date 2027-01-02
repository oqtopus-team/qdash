"""Run a calibration spec on the workflow engine, with the runtime's lifecycle and records.

Every calibration (``CalibrationSession.run`` and the calibration run flow) runs here, on
the one workflow engine there is: the step runtime that once ran a run's steps one after
another is retired.

A run plans, identifies and reserves itself as the step runtime did: one
``calibration_plan`` and its ``plan_digest``, one run identity (``NOTE_RUN_KEY``,
``NOTE_SESSION_KEY``), one reservation of the whole plan, released however the run ends.
It then lowers the spec and runs it with :func:`~qdash.workflow.execution.segment_runner.run_spec`:

- Each calibration segment (consecutive steps the scheduler schedules op by op, with the
  filters and ``Barrier`` steps among them) runs in one owned
  Execution for its qubits, listed in the outcome's ``execution_ids``. Its note records
  the steps it runs (``segment``), the target plan of each (``target_plan``) and what each
  filter decided (``filter_results``); each
  task result records its planned call (``invocation``) and its upstream task.
- Each barrier segment (a CR schedule, a ConfigureAll, a step in a hardware mode:
  ``parallel_batch`` or ``simultaneous_spectroscopy``) runs on the step runtime: a transform
  step in its own Execution, any other step in an owned Execution of its own.
- After a barrier segment, and before a two-qubit step whose planner picks its couplings,
  every later step is planned again on the candidates left and the calibration stored now.
- A segment that stops with ops never run, or with a filter that never decided on some
  qubit, fails its Execution and the run; ops that failed do not.

Each step's result is built from its ops as the step runtime records it (the calls in
order, a call skipped after a failure), so the returned ``StepResultsDict`` and a
``CalibrationResult`` read as they always did. A target a filter left out has no result in
the steps after the filter. Batches run in Dask worker
processes, each with the resources a :class:`RuntimeWorkerFactory` builds; with
``SpecRunOptions(in_process=True)`` they run on threads of this process instead.

The spec is the only form of the run's steps: planning, preflight, notes and results read
it, and a barrier's runtime step is built from it when the run reaches the barrier
(:func:`~qdash.workflow.service.spec_conversion.build_barrier_step`).
"""

from __future__ import annotations

import contextlib
import logging
from dataclasses import dataclass, field, replace
from functools import partial
from typing import TYPE_CHECKING, Any, Final, Literal
from uuid import uuid4

from prefect import get_run_logger

from qdash.common.scheduling_policies import scheduling_policy_name
from qdash.datamodel.calibration_spec import (
    HARDWARE_BATCH_MODES,
    STEP_CATALOG,
    BringUpStep,
    ConfigureAllStep,
    OneQubitStep,
    TwoQubitStep,
    step_calls,
    step_id,
    step_manual_rounds,
    step_name,
)
from qdash.datamodel.step_record import (
    NOTE_SCHEDULING_POLICY,
    NOTE_STEP_KEY,
    NOTE_STEP_KIND,
    NOTE_STEP_TYPE,
    NOTE_TRANSFORM_RESULT,
    NOTE_WORKFLOW_CALL_ID,
    NOTE_WORKFLOW_SPEC,
)
from qdash.plugin_sdk import TargetPlan, TopologyView, WiringCapability
from qdash.workflow.backends.adapters import resolve_backend_class_capability
from qdash.workflow.backends.registry import backend_class
from qdash.workflow.calibtasks.instances import is_mux_task
from qdash.workflow.core import OpOutcome, TargetId
from qdash.workflow.core.plan import check_round, plan_op_id
from qdash.workflow.execution.call_results import NOT_MUX_REPRESENTATIVE
from qdash.workflow.execution.dask_cluster import dask_client, resolve_max_parallel_workers
from qdash.workflow.execution.dask_executor import DaskBatchExecutor
from qdash.workflow.execution.execution_fence import execution_fence_dir
from qdash.workflow.execution.segment_runner import run_spec
from qdash.workflow.execution.session import ExecutionSession
from qdash.workflow.planning.graph import (
    BarrierSegment,
    CalibrationSegment,
    PlanningContext,
    run_step_targets,
)
from qdash.workflow.planning.pair_planning import (
    calibration_state,
    chip_couplings,
    chip_topology,
    coupling_pair,
)
from qdash.workflow.planning.registry import resolve_scheduling_policy
from qdash.workflow.planning.task_parameters import RUN
from qdash.workflow.planning.wiring import load_wiring
from qdash.workflow.service import round_checks, run_identity
from qdash.workflow.service.barriers.base import CandidateSnapshot, TransformStep
from qdash.workflow.service.barriers.bringup import (
    bringup_metrics,
    processed_qids,
    refuse_standalone_qubits,
)
from qdash.workflow.service.barriers.context import StepContext
from qdash.workflow.service.results import (
    FilterResult,
    OneQubitResult,
    build_one_qubit_result,
    build_two_qubit_result,
    step_results,
    step_target_results,
)
from qdash.workflow.service.spec_conversion import (
    build_barrier_step,
    calibration_plan,
    plan_run_resources,
    resolve_target_qids,
)
from qdash.workflow.service.worker_factory import RuntimeWorkerFactory

if TYPE_CHECKING:
    from collections.abc import Collection, Generator, Mapping, Sequence

    from qdash.datamodel.calibration_spec import (
        CalibrationSpec,
        CalibrationSpecStep,
        CalibrationSpecTargets,
    )
    from qdash.datamodel.step_record import FilterRecord
    from qdash.plugin_sdk import TargetPlanner
    from qdash.workflow.core import CalibrationPlan, HardwareProfile
    from qdash.workflow.execution.dask_executor import (
        WorkerFactory,
        WorkerResources,
    )
    from qdash.workflow.execution.record.record import ExecutionRecord
    from qdash.workflow.execution.segment_runner import SegmentOutcome
    from qdash.workflow.execution.session import (
        RemoteBatchExecutor,
        SessionOpResult,
        SessionReusePolicy,
    )
    from qdash.workflow.execution.settings import RuntimeSettings, WorkerSpec
    from qdash.workflow.planning.graph import ExecutionSegment
    from qdash.workflow.service.plan_approval import ApprovedPlanCheck
    from qdash.workflow.service.results import TwoQubitResult
    from qdash.workflow.service.runtime import CalibrationRuntime
    from qdash.workflow.service.types import StepResultsDict


__all__ = [
    "NOTE_SEGMENT_KEY",
    "SpecRunOptions",
    "SpecRunOutcome",
    "run_spec_steps",
]

logger = logging.getLogger(__name__)

NOTE_SEGMENT_KEY: Final = "segment"
"""Execution note key of a calibration segment: its id, the keys of its steps and, when it was
split from the segment right before it, the ``boundary`` that says why."""


@dataclass(frozen=True)
class SpecRunOptions:
    """How a run executes its batches.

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


@dataclass(frozen=True)
class SpecRunOutcome:
    """A finished run: its typed ``results``, the persisted run and session it was recorded
    in (note keys, empty outside a flow run), and the Execution of every step, oldest first."""

    results: StepResultsDict
    run_identity: Mapping[str, str]
    execution_ids: tuple[str, ...]


def run_spec_steps(
    runtime: CalibrationRuntime,
    spec: CalibrationSpec,
    *,
    approved_plan: ApprovedPlanCheck | None = None,
    options: SpecRunOptions | None = None,
) -> SpecRunOutcome:
    """Run ``spec`` on the scheduler in ``runtime``, reserving, planning and recording it (see the
    module docstring).

    The spec's targets are the run's (after any override). The run's
    ``default_run_parameters`` and per-task defaults are the runtime's.

    A worker process never seen to end (its batch's outcome was lost) fails the segment's
    Execution with :class:`~qdash.workflow.execution.session.UnconfirmedWorkerError`, naming
    each batch, its fence path and why, and the run's reservation is then kept rather than
    released: it may still measure, so nothing else may run on its hardware until an
    operator confirmed it ended and released the execution lock. Any other ending releases
    the reservation.

    Raises:
        RuntimeError: ``runtime`` is a worker's.
        UnconfirmedWorkerError: A worker process was never seen to end.
        ValueError: The run is refused before anything is reserved (a step's preflight, or
            lowering and planning refuse the spec).
    """
    if runtime.is_worker:
        raise RuntimeError("A worker session cannot run a calibration's steps")
    original_settings = runtime.settings
    run = _SpecRun(runtime, spec, options or SpecRunOptions())
    run_logger = get_run_logger()
    try:
        runtime.reservation.run_active = True
        mux_mapping = runtime.mux_mapping
        wiring = resolve_backend_class_capability(
            backend_class(runtime.backend_name), WiringCapability
        )
        if wiring is not None:
            wiring.validate_mux_mapping(mux_mapping)
        qids = resolve_target_qids(
            spec.targets,
            runtime.chip_id,
            mux_mapping=mux_mapping,
            backend_name=runtime.backend_name,
        )
        # Up to the first filter, a step's current qubits are the run's own.
        candidates: list[str] | None = qids
        for step in spec.steps:
            if STEP_CATALOG[step.type].kind == "filter":
                candidates = None
            _preflight_step(runtime, step, spec.targets, qids, candidates)
        round_checks.check_listed_targets(runtime, spec.targets, run.options.topology)
        if approved_plan is not None:
            approved_plan(
                spec=spec,
                qids=qids,
                default_run_parameters=original_settings.default_run_parameters,
                task_parameters=original_settings.task_defaults,
            )
        plan = calibration_plan(
            spec,
            task_parameters=original_settings.task_defaults,
            default_run_parameters=original_settings.default_run_parameters,
        )
        runtime.plan_digest = plan["digest"]
        identity = run_identity.calibration_note(
            project_id=runtime.project_id,
            chip_id=runtime.chip_id,
            username=runtime.username,
            run_name=original_settings.flow_name,
        )
        # The caller's note is copied to every Execution, and only the first may hold a spec.
        caller_note = dict(original_settings.note or {})
        caller_note.pop(NOTE_WORKFLOW_SPEC, None)
        run_note = {
            **caller_note,
            "calibration_plan": plan,
            NOTE_WORKFLOW_CALL_ID: uuid4().hex,
            **identity,
        }
        runtime.acquire_resource_scope(
            plan_run_resources(
                runtime.chip_id,
                spec,
                mux_mapping=mux_mapping,
                backend_name=runtime.backend_name,
                resolved_qids=qids,
            )
        )
        run_logger.info("Starting calibration run with %s steps", len(spec.steps))
        run.execute(qids, run_note)
        run_logger.info("Calibration run completed successfully")
    except BaseException as exc:
        with contextlib.suppress(Exception):
            run_logger.exception("Calibration run aborted by %s", type(exc).__name__)
        raise
    finally:
        runtime.settings = original_settings
        runtime.plan_digest = None
        runtime.reservation.run_active = False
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
    ctx = run.ctx
    return SpecRunOutcome(
        results=step_results(
            candidate_qids=ctx.candidate_qids,
            candidate_couplings=ctx.candidate_couplings,
            filters=ctx.filters,
            metadata=ctx.metadata,
            steps=ctx.step_results,
            transforms=run.transform_results,
        ),
        run_identity=identity,
        execution_ids=tuple(run.execution_ids),
    )


def _preflight_step(
    runtime: CalibrationRuntime,
    step: CalibrationSpecStep,
    targets: CalibrationSpecTargets,
    qids: list[str],
    candidates: Sequence[str] | None,
) -> None:
    """Reject what ``step`` can never run, before any step of the run starts and without
    hardware access: manual rounds the chip cannot run as written, a scheduling policy that is
    not installed or cannot be built, MUXes it does not have, MUX-level tasks on qubits in no
    MUX or in another round than their MUX's representative, or a hardware mode's plan or
    targets.

    ``qids`` are the qubits of the run's ``targets``;
    ``candidates`` are the qubits the step will run on, or ``None`` after a filter, which
    chooses them from results. In the filter's own segment the scheduler then leaves out the
    qubits it excluded; a later segment checks its rounds against the candidates left."""
    _check_manual_rounds(runtime, step, candidates)
    if (
        isinstance(step, BringUpStep | OneQubitStep | TwoQubitStep)
        and step.scheduling_policy is not None
    ):
        resolve_scheduling_policy(step.scheduling_policy)
    if isinstance(step, ConfigureAllStep) and step.mux_ids is not None:
        runtime.mux_mapping.check_mux_ids(step.mux_ids)
    if getattr(step, "execution_mode", None) in HARDWARE_BATCH_MODES:
        barrier = build_barrier_step(step)
        barrier.preflight(runtime)
        barrier.preflight_targets(runtime, targets, qids)
    elif isinstance(step, BringUpStep | OneQubitStep) and (
        mux_calls := [
            call.call_id or call.name
            for call in step_calls(step)
            if is_mux_task(call.name, runtime.backend_name)
        ]
    ):
        refuse_standalone_qubits(runtime.mux_mapping, qids, step=step_name(step))
        manual = step_manual_rounds(step)
        rounds = manual[1] if manual is not None and manual[0] == "qubit" else ()
        listed = [qid for round_ in rounds for qid in round_]
        representatives = runtime.mux_mapping.representatives_of(listed)
        for round_ in rounds:
            check_round(step_name(step), round_, listed, representatives, mux_calls)


def _check_manual_rounds(
    runtime: CalibrationRuntime,
    step: CalibrationSpecStep,
    candidates: Sequence[str] | None = None,
) -> None:
    """Check a manual step's rounds against the chip, and with ``candidates`` that they name
    the run's current qubits; any other step has none."""
    manual = step_manual_rounds(step)
    if manual is None:
        return
    name = step_name(step)
    if manual[0] == "coupling":
        round_checks.check_pair_rounds(runtime, manual[1], step=name, candidates=candidates)
    else:
        round_checks.check_qubit_rounds(runtime, manual[1], step=name, candidates=candidates)


class _SpecRun:
    """One run of a spec on an owner runtime: the session, the steps' Executions, and
    the step context its barriers and results share."""

    def __init__(
        self,
        runtime: CalibrationRuntime,
        spec: CalibrationSpec,
        options: SpecRunOptions,
    ) -> None:
        self.runtime = runtime
        self.spec = spec.model_copy(
            update={"default_run_parameters": dict(runtime.settings.default_run_parameters)}
        )
        # The spec never changes during the run, so its graph is built once.
        self.graph = self.spec.logical_graph()
        self.options = options
        self.ctx: StepContext = StepContext()
        self.transform_results: dict[str, dict[str, Any]] = {}
        # The Execution of every step reached, oldest first.
        self.execution_ids: list[str] = []
        self.base_settings: RuntimeSettings = runtime.settings
        self.started = False
        self.spec_steps: dict[str, CalibrationSpecStep] = {
            node.key: step for node, step in zip(self.graph.nodes, self.spec.steps, strict=True)
        }
        self.indexes: dict[str, int] = {node.key: node.index for node in self.graph.nodes}
        self.run_note: dict[str, Any] = {}
        self.session: ExecutionSession | None = None
        self.qids: list[str] = []
        self.topology: TopologyView | None = None

    # -- Run ------------------------------------------------------------------------

    def execute(self, qids: list[str], run_note: dict[str, Any]) -> None:
        """Run the spec: plan, lower, and run every segment, each in its own Execution."""
        self.qids = list(qids)
        self.run_note = run_note
        self.ctx.candidate_qids = list(qids)
        with contextlib.ExitStack() as resources:
            session = self.session = self._session(resources)
            planning = self._planning(session)
            run_spec(
                self.spec,
                session,
                planning=planning,
                execution_factory=self._segment_execution,
                step_targets=run_step_targets(self.spec, self.graph, planning),
                barrier_runner=partial(self._run_barrier, session),
                barrier_outcomes=self._barrier_outcomes,
                replan=partial(self._replan, session),
                retarget=self._retarget,
                on_segment_complete=self._record_segment,
                plan_digest=self.runtime.plan_digest,
                graph=self.graph,
            )

    def _session(self, resources: contextlib.ExitStack) -> ExecutionSession:
        """The run's execution session: on Dask worker processes, or on this process's threads."""
        runtime, options = self.runtime, self.options
        factory = RuntimeWorkerFactory.of(runtime.worker_spec(), self.qids)
        own = options.resources if options.resources is not None else factory()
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
        return ExecutionSession(
            own.backend,
            state_store=own.state_store,
            history=own.history,
            username=runtime.username,
            chip_id=runtime.chip_id,
            calib_dir="",
            project_id=runtime.project_id,
            qid_to_mux=runtime.mux_mapping.muxes_of(self.qids),
            mux_mapping=runtime.mux_mapping,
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
    ) -> DaskBatchExecutor:
        client = resources.enter_context(dask_client(self.options.max_workers))
        fences = resources.enter_context(execution_fence_dir())
        # Its worker factory follows the run's settings (see _switch_backend).
        return resources.enter_context(DaskBatchExecutor(client, factory, str(fences)))

    # -- Planning ---------------------------------------------------------------------

    def _topology(self) -> TopologyView:
        """The chip's qubits and couplings, each coupling in both directions (a planner
        picks the direction it runs), read once per run."""
        if self.topology is None:
            self.topology = self.options.topology or chip_topology(
                self.runtime.project_id, self.runtime.chip_id
            )
        return self.topology

    def _planning(self, session: ExecutionSession) -> PlanningContext:
        runtime, backend, topology = self.runtime, session.backend, self._topology()
        return PlanningContext(
            chip_id=runtime.chip_id,
            candidate_qids=frozenset(self.ctx.candidate_qids),
            topology=topology,
            wiring=load_wiring(backend, runtime.chip_id),
            qid_to_mux=runtime.mux_mapping.muxes_of(topology.qubits),
            calibration_state=self._calibration_state(session),
            backend_capabilities=frozenset(
                type(capability).__name__ for capability in backend.get_capabilities()
            ),
            backend=backend,
            planners=dict(self.options.planners),
            mux_representatives=runtime.mux_mapping.representatives_of(topology.qubits),
        )

    def _calibration_state(self, session: ExecutionSession) -> dict[str, dict[str, Any]]:
        """What the store holds now for the candidate qubits and the couplings among them."""
        return calibration_state(
            session.state_store,
            project_id=self.runtime.project_id,
            chip_id=self.runtime.chip_id,
            candidates=self.ctx.candidate_qids,
            topology=self._topology(),
        )

    def _replan(self, session: ExecutionSession, planning: PlanningContext) -> PlanningContext:
        """What the run knows now: the candidates left, the calibration the store holds and,
        once a barrier replaced the backend, the new one's wiring and capabilities."""
        if session.backend is not planning.backend:
            return self._planning(session)
        return replace(
            planning,
            candidate_qids=frozenset(self.ctx.candidate_qids),
            calibration_state=self._calibration_state(session),
        )

    def _retarget(self, segment: BarrierSegment, result: Any) -> dict[str, TargetPlan]:
        """After a CR schedule, its groups for every later automatic two-qubit step that
        names no planner and no source step: they run group after group, as the schedule
        planned them, less the pairs on qubits a later filter dropped."""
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
        return {
            key: plan
            for key, step in self.spec_steps.items()
            if self.indexes[key] > segment.node.index
            and isinstance(step, TwoQubitStep)
            and step.execution_mode != "manual"
            and step.target_planner is None
            and step.targets_from is None
        }

    # -- Executions -------------------------------------------------------------------

    def _enter_step(self, key: str, *, extra: Mapping[str, Any]) -> None:
        """Give the runtime the settings of the Execution the step at ``key`` opens next,
        keeping the run reservation (the first one keeps the execution ID reserved)."""
        step = self.spec_steps[key]
        name = step_name(step)
        flow_name = self.base_settings.flow_name
        has_flow_name = flow_name is not None and flow_name != ""
        note = step_note(
            self.run_note,
            step,
            index=self.indexes[key],
            key=key,
            run_name=flow_name,
        )
        if not self.started:
            # The run's record holds a spec only when the API launched it, and one flow may run
            # several: what this call runs is kept once, on its own first Execution.
            note[NOTE_WORKFLOW_SPEC] = self.spec.model_dump(mode="json", exclude_none=True)
        settings = self.base_settings.with_metadata(
            flow_name=f"{flow_name}_{name}" if has_flow_name else name,
            note={**note, **extra},
        )
        if self.started:
            self.runtime.start_next_step(settings)
        else:
            self.runtime.settings = settings
            self.started = True

    def _opened(self) -> None:
        """Keep the ID of the Execution the runtime opened for a step."""
        if self.runtime.execution_id is not None:
            self.execution_ids.append(self.runtime.execution_id)

    @contextlib.contextmanager
    def _segment_execution(
        self, segment: CalibrationSegment
    ) -> Generator[ExecutionRecord, None, None]:
        """The owned Execution a calibration segment runs in, for its qubits. Before anything
        of it is measured, the manual rounds of each step up to its first filter must name
        exactly the run's current qubits; after one, the filter decides which of them run. So do
        the filters before a segment only its scheduling policy split off theirs.

        A segment of filters alone measures nothing, so it is recorded as a transform is."""
        runtime = self.runtime
        for node in segment.steps:
            if node.kind == "filter":
                break
            _check_manual_rounds(
                runtime,
                self.spec_steps[node.key],
                None if segment.boundary == "policy" else self.ctx.candidate_qids,
            )
        keys = [node.key for node in segment.steps]
        note: dict[str, dict[str, Any]] = {
            NOTE_SEGMENT_KEY: {"segment_id": segment.segment_id, "step_keys": keys}
        }
        if segment.boundary is not None:
            note[NOTE_SEGMENT_KEY]["boundary"] = segment.boundary
        # The Execution is named after the first step that measures.
        named = next((n for n in segment.steps if n.kind == "calibration"), None)
        if named is None:
            decides = next(node for node in segment.steps if node.kind == "filter")
            self._enter_step(decides.key, extra=note)
            with runtime.transform_execution() as record:
                self._opened()
                yield record
            return
        self._enter_step(named.key, extra=note)
        qids = sorted({qid for op in segment.plan.ops for qid in op.qubits})
        with runtime.owned_execution(qids, connect_backend=False):
            self._opened()
            record = runtime.execution_record
            if record is None:
                raise RuntimeError(f"{segment.segment_id} opened no Execution")
            if self.session is not None:
                # Task data goes under the segment's own Execution.
                self.session.calib_dir = record.calib_data_path
            yield record

    # -- Barriers ---------------------------------------------------------------------

    def _run_barrier(self, session: ExecutionSession, segment: BarrierSegment) -> StepContext:
        """Run a barrier step on the step runtime, built from its spec step here, in an
        Execution of its own."""
        key, runtime = segment.node.key, self.runtime
        step = build_barrier_step(self.spec_steps[key])
        if isinstance(step, TransformStep):
            self._enter_step(key, extra={})
            self.ctx, self.transform_results[key] = run_transform_step(
                runtime, step, self.spec.targets, self.ctx
            )
            self._opened()
            return self.ctx
        runtime.validate_resource_scope({"qids": self.ctx.candidate_qids})
        layout = configured_layout(self.spec_steps[key])
        if layout is not None:
            # The step, the steps after it and their workers share the layout.
            self.base_settings = self.base_settings.with_configuration_mode(layout)
        self._enter_step(key, extra={})
        with runtime.owned_execution(
            self.ctx.candidate_qids, connect_backend=step.connect_parent_backend
        ):
            self._opened()
            self.ctx = step.execute(runtime, self.spec.targets, self.ctx)
            if layout is not None:
                self._switch_backend(session, runtime.worker_spec())
        return self.ctx

    def _switch_backend(self, session: ExecutionSession, spec: WorkerSpec) -> None:
        """Measure from now on with backends set up for ``spec``'s settings (a layout a
        ConfigureAll selected): worker processes get a factory of them, which closes their
        old session before opening one; in this process the old backend is disconnected
        and replaced by one built for them, which the next batch connects."""
        factory = RuntimeWorkerFactory.of(spec, self.qids)
        old_backend = session.backend
        # First, as it may fail (on the new wiring, say): the workers and the run's teardown
        # then still have the old backend, connected as it was.
        session.replace_backend(factory.backend(spec))
        if isinstance(session.batch_executor, DaskBatchExecutor):
            session.batch_executor.worker_factory = factory
        if self.options.in_process:
            old_backend.disconnect()

    def _barrier_outcomes(self, plan: CalibrationPlan) -> dict[str, OpOutcome]:
        """How the calls of hardware-mode steps that ``plan``'s filters read ended, by op ID.

        A MUX-level call is skipped on every member but its MUX's representative, which
        measured it for them: each filter decides what that means for what it reads.
        """
        outcomes: dict[str, OpOutcome] = {}
        for gate in plan.gates:
            result = self.ctx.step_results.get(gate.source_step or "")
            data = result.get_qubit(gate.target) if isinstance(result, OneQubitResult) else None
            for call in data.calls if data is not None else ():
                status: Literal["succeeded", "failed", "delegated"]
                if call.reason == NOT_MUX_REPRESENTATIVE:
                    status = "delegated"
                else:
                    status = "succeeded" if call.status == "success" else "failed"
                op_id = plan_op_id(gate.source_step or "", call.call_id, gate.target)
                outcomes[op_id] = OpOutcome(status, outputs=call.output)
        return outcomes

    # -- Results ----------------------------------------------------------------------

    def _record_segment(self, segment: ExecutionSegment, outcome: SegmentOutcome) -> None:
        """Record each calibration step of a finished segment in the run's context, and its
        per-target results as the step's stage result in the segment's open Execution; then
        keep what its filters decided and the candidates they left.

        A target a filter excluded from a step has no result there: it did not fail.

        Raises:
            RuntimeError: Some op never ended, or a filter never decided on some qubit. All
                that did end is recorded by then, and the segment's Execution fails.
        """
        summary = outcome.summary
        if not isinstance(segment, CalibrationSegment) or summary is None:
            return
        by_step: dict[str, list[SessionOpResult]] = {}
        for op in summary.op_results:
            if op.op_id not in summary.excluded_ops:
                by_step.setdefault(op.step_id, []).append(op)
        for node in segment.steps:
            if node.kind != "calibration":
                continue
            step = self.spec_steps[node.key]
            results = step_target_results(step, by_step.get(node.key, []))
            result: OneQubitResult | TwoQubitResult
            if isinstance(step, TwoQubitStep):
                result = build_two_qubit_result(results, node.key)
            else:
                is_bringup = isinstance(step, BringUpStep)
                result = build_one_qubit_result(
                    results, node.key, bringup_metrics if is_bringup else None
                )
                if is_bringup:
                    self.ctx.metadata["bringup"] = result
                    logger.info(
                        "[%s] Completed. %s MUX(es) processed",
                        step_name(step),
                        len(processed_qids(result)),
                    )
            self.ctx.record_step_result(node.key, result)
            if results:
                self.runtime.record_stage_result(step_name(step), dict(results))
        undecided: set[str] = set()
        for decided in summary.filter_results.values():
            undecided.update(decided.pending_qids)
            self._apply_filter(decided, undecided)
        if not summary.finished:
            raise RuntimeError(f"{segment.segment_id} did not finish: {summary.left_open()}")

    def _apply_filter(self, decided: FilterRecord, undecided: Collection[str]) -> None:
        """Keep a filter's result, and as candidates only the qubits it let through and
        those it, or a filter before it, has ``undecided``: these were not excluded."""
        ctx, kept = self.ctx, {*decided.eligible_qids, *undecided}
        source = ".".join(filter(None, (decided.source_step, decided.source_call_id)))
        condition = (
            "status == success"
            if decided.condition == "status"
            else f"{decided.metric} >= {decided.threshold}"
        )
        ctx.filters.append(
            FilterResult(
                input_qids=list(decided.input_qids),
                output_qids=list(decided.eligible_qids),
                filter_criteria=f"{source}: {condition}",
                excluded_reasons={entry.target: entry.reason for entry in decided.excluded},
                pending_qids=list(decided.pending_qids),
            )
        )
        ctx.candidate_qids = [qid for qid in ctx.candidate_qids if qid in kept]
        ctx.candidate_couplings = [
            pair for pair in ctx.candidate_couplings if kept.issuperset(TargetId(pair).qubits)
        ]


def configured_layout(step: CalibrationSpecStep) -> str | None:
    """The configuration mode a ConfigureAll step selects, if any."""
    if not isinstance(step, ConfigureAllStep):
        return None
    run = step_calls(step)[0].settings().get(RUN, {})
    entry = run.get("configuration_mode")
    value = entry.get("value") if isinstance(entry, dict) else entry
    return value if isinstance(value, str) and value else None


def run_transform_step(
    runtime: CalibrationRuntime,
    step: TransformStep,
    targets: CalibrationSpecTargets,
    ctx: StepContext,
) -> tuple[StepContext, dict[str, Any]]:
    """Run a transform step in its own Execution and record its outcome there.

    The outcome is built from copies of the candidates, so later steps
    cannot change what was recorded.
    """
    before = CandidateSnapshot.of(ctx)
    with runtime.transform_execution() as execution:
        ctx = step.execute(runtime, targets, ctx)
        record = step.result_record(before, ctx).model_dump(mode="json")
        execution.note.extra[NOTE_TRANSFORM_RESULT] = record
        # Stored now: completion reloads the Execution from the store first.
        execution.save()
    return ctx, record


def step_note(
    run_note: dict[str, Any],
    step: CalibrationSpecStep,
    *,
    index: int,
    key: str,
    run_name: str | None,
) -> dict[str, Any]:
    """The note of the Execution one step opens."""
    kind = STEP_CATALOG[step.type].kind
    note: dict[str, Any] = {
        **run_note,
        "step_name": step_name(step),
        "step_index": index,
        NOTE_STEP_KEY: key,
        NOTE_STEP_KIND: kind,
        NOTE_STEP_TYPE: step.type,
        "pipeline_name": run_name,
    }
    if kind == "calibration":
        note["step_id"] = step_id(step)
    if isinstance(step, BringUpStep | OneQubitStep | TwoQubitStep):
        policy = scheduling_policy_name(step.execution_mode, step.scheduling_policy)
        if policy is not None:
            note[NOTE_SCHEDULING_POLICY] = policy
    return note
