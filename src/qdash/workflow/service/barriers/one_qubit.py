"""The ``OneQubit`` step in a hardware mode, a barrier of the run.

The two hardware modes, ``parallel_batch`` and ``simultaneous_spectroscopy`` (see
:mod:`qdash.datamodel.one_qubit_execution_mode`), batch the hardware themselves, so only
those get this runtime step. The scheduler (:mod:`qdash.workflow.planning` and
:mod:`qdash.workflow.execution`) plans and runs every other mode, manual rounds included,
straight from the spec.

The step lists its work as ``TaskCall`` entries. It may run the same task
more than once when each occurrence has its own ``call_id``; each call on each
target produces its own task result.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from prefect import get_run_logger
from typing_extensions import override

from qdash.datamodel.calibration_spec import HARDWARE_BATCH_MODES
from qdash.datamodel.one_qubit_execution_mode import (
    OneQubitExecutionMode,
    validate_max_parallel_workers,
)
from qdash.datamodel.task_call import StepCalls, TaskCall, normalize_calls
from qdash.workflow.execution.barriers import one_qubit_strategy
from qdash.workflow.execution.barriers.mux_execution import (
    check_parallel_batch_plan,
    check_parallel_batch_targets,
    check_simultaneous_spectroscopy_plan,
)
from qdash.workflow.service.barriers.base import CalibrationStep
from qdash.workflow.service.results import OneQubitResult, build_one_qubit_result

if TYPE_CHECKING:
    from logging import Logger, LoggerAdapter

    from qdash.datamodel.calibration_spec import CalibrationSpecTargets
    from qdash.workflow.execution.barriers.step_runtime import StepRuntime
    from qdash.workflow.execution.call_types import StageResultsMap
    from qdash.workflow.service.barriers.context import StepContext


@dataclass
class OneQubit(CalibrationStep):
    """One-qubit calibration step that runs the listed task calls in batches of qubits.

    Every target runs the calls in order; a step may run the same task several
    times when each occurrence has its own ``call_id``. ``tasks`` and
    ``execution_mode``, one of the hardware modes, are required.

    Example:
        OneQubit(
            step_id="spectroscopy_two_pass",
            tasks=[
                TaskCall(name="CheckQubitSpectroscopy", call_id="spec_coarse"),
                TaskCall(name="CheckQubitSpectroscopy", call_id="spec_fine",
                         run={"shots": 2048}),
            ],
            execution_mode="simultaneous_spectroscopy",
            continue_on_failure=True,
        )

    The first one-qubit step of a run uses the run's targets. After a
    filter, or an earlier ``OneQubit`` or ``BringUp`` step, it runs on the current
    candidate qubits.

    ``continue_on_failure`` keeps a target's later calls running after one of its
    calls fails. A call's ``on_failure="stop"`` keeps a prerequisite such as
    ``Configure`` fail-fast for that target; ``on_failure="continue"`` does the
    opposite under the default fail-fast policy. The step's result keeps every
    call in order; read one with ``result.get_qubit(qid).call("spec_fine")``.
    ``max_parallel_workers`` caps the worker processes of a ``parallel_batch``
    step; ``None`` uses the server's ``QDASH_MAX_PARALLEL_WORKERS``, which also
    caps a larger value. ``simultaneous_spectroscopy`` rejects it.
    The step derives no step-level metrics: filter on a call's output with
    ``FilterByMetric(call_id=..., metric=...)``.

    Provides: candidate_qids and its step_id (default ``one_qubit``)
    """

    tasks: list[TaskCall]
    execution_mode: OneQubitExecutionMode
    continue_on_failure: bool = False
    max_parallel_workers: int | None = None

    def __post_init__(self) -> None:
        if self.execution_mode not in HARDWARE_BATCH_MODES:
            msg = (
                f"{self.name}: a OneQubit step with execution_mode={self.execution_mode!r} "
                "runs on the scheduler, not as a barrier"
            )
            raise ValueError(msg)
        self.max_parallel_workers = validate_max_parallel_workers(
            self.execution_mode, self.max_parallel_workers, step=self.name
        )
        self.tasks = list(normalize_calls(self.tasks, where=f"{self.name}.tasks"))
        if not self.tasks:
            raise ValueError(f"{self.name}: tasks must list at least one TaskCall")

    @property
    @override
    def name(self) -> str:
        return self.step_id or "one_qubit"

    @property
    @override
    def connect_parent_backend(self) -> bool:
        """``parallel_batch`` tasks connect in workers, so the owner runtime opens no
        hardware connection of its own; ``simultaneous_spectroscopy`` measures in it."""
        return self.execution_mode != "parallel_batch"

    @override
    def calls(self) -> tuple[TaskCall, ...]:
        return tuple(self.tasks)

    @override
    def execute(
        self,
        session: StepRuntime,
        targets: CalibrationSpecTargets,
        ctx: StepContext,
    ) -> StepContext:
        """Run the step on the run's targets, or on the current candidates."""
        logger = get_run_logger()
        plan = self.step_calls(session)
        logger.info(
            "[%s] Starting with execution_mode=%s, %s calls: %s",
            self.name,
            self.execution_mode,
            len(plan.calls),
            [call.resolved_call_id for call in plan.calls],
        )

        has_previous_selection = bool(ctx.filters) or ctx.get_latest_one_qubit_result() is not None
        if has_previous_selection:
            if not ctx.candidate_qids:
                logger.warning("[%s] No candidate qubits, skipping", self.name)
                ctx.record_step_result(
                    self.resolved_step_id, OneQubitResult(step_id=self.resolved_step_id)
                )
                return ctx
            if self.execution_mode == "parallel_batch":
                # A filter may have dropped a MUX representative its members need.
                check_parallel_batch_targets(session, plan, ctx.candidate_qids, step=self.name)
            raw_results = self._execute_scheduled(session, ctx.candidate_qids, plan)
        else:
            raw_results = self._execute_targets(session, targets, plan)

        return self._complete(ctx, raw_results, logger)

    @override
    def preflight(self, session: StepRuntime) -> None:
        """Check the mode's plan before the run starts."""
        if self.execution_mode == "parallel_batch":
            check_parallel_batch_plan(session, self.step_calls(session))
        else:
            check_simultaneous_spectroscopy_plan(session, self.step_calls(session))

    @override
    def preflight_targets(
        self, session: StepRuntime, targets: CalibrationSpecTargets, qids: list[str]
    ) -> None:
        """Reject ``parallel_batch`` targets that drop a needed MUX representative.

        Later steps run on a subset of the run's targets, so a selection
        rejected here could never run either.
        """
        if self.execution_mode == "parallel_batch":
            check_parallel_batch_targets(session, self.step_calls(session), qids, step=self.name)

    def _execute_targets(
        self, session: StepRuntime, targets: CalibrationSpecTargets, plan: StepCalls
    ) -> StageResultsMap:
        """Run the initial targets: MUX targets by MUX, any other targets by qubit."""
        if targets.kind != "mux_ids":
            return self._execute_scheduled(session, targets.qids or targets.pair_qids(), plan)
        config = one_qubit_strategy.OneQubitConfig(
            mux_ids=targets.mux_ids or [],
            exclude_qids=targets.exclude_qids,
            plan=plan,
            max_parallel_workers=self.max_parallel_workers,
        )
        strategy = one_qubit_strategy.get_one_qubit_strategy(self.execution_mode)
        return strategy.execute(session, config)

    def _execute_scheduled(
        self, session: StepRuntime, qids: list[str], plan: StepCalls
    ) -> StageResultsMap:
        """Run explicit qubit targets through the same layout used by MUX targets."""
        if not qids:
            return {}

        # Standalone qubits are scheduled after the MUX stages, one at a time.
        mux_ids, standalone_qids = session.mux_mapping.partition_qids(qids)
        config = one_qubit_strategy.OneQubitConfig(
            mux_ids=mux_ids,
            exclude_qids=[],
            qids=qids,
            standalone_qids=standalone_qids,
            plan=plan,
            max_parallel_workers=self.max_parallel_workers,
        )
        strategy = one_qubit_strategy.get_one_qubit_strategy(self.execution_mode)
        return strategy.execute(session, config)

    def _complete(
        self,
        ctx: StepContext,
        raw_results: StageResultsMap,
        logger: Logger | LoggerAdapter[Logger],
    ) -> StepContext:
        """Build the typed result, record it in the context and log the success count."""
        result = build_one_qubit_result(raw_results, self.resolved_step_id)
        ctx.record_step_result(self.resolved_step_id, result)
        logger.info(
            "[%s] Completed. %s/%s successful",
            self.name,
            len(result.successful_qids()),
            len(result.qubits),
        )
        return ctx
