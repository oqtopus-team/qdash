"""The 1-qubit calibration step, ``OneQubit``.

``OneQubit`` runs the task calls it lists on every qubit. The standard call
lists (``CHECK_1Q_TASKS``, ``FULL_1Q_TASKS_AFTER_CHECK``, ...) live in
:mod:`qdash.workflow.service.tasks`.

The step takes an ``execution_mode`` (default ``parallel_by_round``) that decides
where and when its targets run; see :mod:`qdash.datamodel.one_qubit_execution_mode`
for ``parallel_by_round`` versus ``parallel_by_mux``. With ``execution_mode="manual"``
the step's ``rounds`` list the rounds explicitly, and they run exactly as written
(:mod:`qdash.workflow.service._internal.manual_rounds`). Any other value, ``rounds`` without
``manual``, or ``manual`` without ``rounds`` raises ``ValueError`` when the step
is constructed.

The step lists its work as ``TaskCall`` entries. It may run the same task
more than once when each occurrence has its own ``call_id``; each call on each
target produces its own task result.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar

from prefect import get_run_logger
from typing_extensions import override

from qdash.common.manual_rounds import QubitRounds, qubit_rounds_for_mode
from qdash.datamodel.one_qubit_execution_mode import (
    OneQubitExecutionMode,
    OneQubitStepExecutionMode,
    validate_one_qubit_execution_mode,
    validate_one_qubit_step_execution_mode,
)
from qdash.datamodel.task_call import StepCalls, TaskCall, normalize_calls
from qdash.workflow.service.results import OneQubitResult, build_one_qubit_result
from qdash.workflow.service.steps.base import CalibrationStep

if TYPE_CHECKING:
    from logging import Logger, LoggerAdapter

    from qdash.workflow.service._internal.runtime import ExecutionRuntime
    from qdash.workflow.service._internal.types import StageResultsMap
    from qdash.workflow.service.steps.pipeline import StepContext
    from qdash.workflow.service.targets import MuxTargets, Target


def _execute_direct_one_qubit(
    session: ExecutionRuntime,
    *,
    qids: list[str],
    plan: StepCalls,
    stage_name: str,
) -> StageResultsMap:
    """Run explicit qubit targets under a visible parent Execution."""
    from qdash.workflow.service._internal.scheduling_tasks import (
        run_qubit_calibrations_parallel,
    )

    if not qids:
        return {"direct": {}}

    results = run_qubit_calibrations_parallel(
        qids=qids,
        plan=plan,
        worker=session.worker_spec(),
    )
    wrapped_results: StageResultsMap = {"direct": results}
    session.record_stage_result(stage_name, wrapped_results)
    return wrapped_results


def _execute_scheduled_one_qubit(
    session: ExecutionRuntime,
    *,
    qids: list[str],
    plan: StepCalls,
    stage_name: str,
    execution_mode: OneQubitExecutionMode,
) -> StageResultsMap:
    """Run explicit qubit targets through the same scheduler used by MUX targets."""
    from qdash.workflow.service._internal.strategy import OneQubitConfig, get_one_qubit_strategy

    if not qids:
        return {}

    # Standalone qubits are scheduled after the MUX stages, one at a time.
    mux_ids, standalone_qids = session.mux_mapping.partition_qids(qids)
    config = OneQubitConfig(
        mux_ids=mux_ids,
        exclude_qids=[],
        qids=qids,
        standalone_qids=standalone_qids,
        plan=plan,
    )
    return get_one_qubit_strategy(execution_mode).execute(session, config)


def _execute_mux_one_qubit(
    session: ExecutionRuntime,
    *,
    targets: MuxTargets,
    plan: StepCalls,
    stage_name: str,
    execution_mode: OneQubitExecutionMode,
) -> StageResultsMap:
    """Run MUX targets through the selected one-qubit strategy."""
    from qdash.workflow.service._internal.strategy import OneQubitConfig, get_one_qubit_strategy

    config = OneQubitConfig(
        mux_ids=targets.mux_ids,
        exclude_qids=targets.exclude_qids,
        plan=plan,
    )
    return get_one_qubit_strategy(execution_mode).execute(session, config)


class _OneQubitStep(CalibrationStep):
    """Mode handling, run paths and result recording of a one-qubit step.

    Subclasses are dataclasses with ``execution_mode`` and ``rounds`` fields; they
    call :meth:`_init_rounds` from ``__post_init__``. A subclass that derives
    step-level metrics overrides :meth:`_extract_metrics` and ``step_metrics``.
    """

    execution_mode: OneQubitStepExecutionMode
    rounds: list[list[str]] | None
    _rounds: QubitRounds | None

    def _init_rounds(self) -> None:
        """Validate ``execution_mode`` and ``rounds``; store the rounds as lists."""
        self.execution_mode = validate_one_qubit_step_execution_mode(self.execution_mode)
        rounds = qubit_rounds_for_mode(self.execution_mode, self.rounds, step=self.name)
        self.rounds = [list(round_) for round_ in rounds] if rounds is not None else None
        self._rounds = rounds

    @override
    def preflight(self, session: ExecutionRuntime) -> None:
        """Check manual rounds against the chip before the pipeline starts."""
        if self._rounds is not None:
            from qdash.workflow.service._internal.manual_rounds import check_qubit_rounds

            check_qubit_rounds(session, self._rounds, step=self.name)

    def _scheduled_mode(self) -> OneQubitExecutionMode:
        """The execution mode of a step that the scheduler plans."""
        return validate_one_qubit_execution_mode(self.execution_mode)

    @staticmethod
    def _target_qids(session: ExecutionRuntime, targets: Target) -> list[str]:
        return targets.to_qids(
            session.chip_id, mux_mapping=session.mux_mapping, backend_name=session.backend_name
        )

    def _execute_manual(
        self, session: ExecutionRuntime, candidates: list[str], plan: StepCalls
    ) -> StageResultsMap:
        """Run the step's manual rounds after checking them against its current qubits."""
        from qdash.workflow.service._internal.manual_rounds import run_qubit_rounds

        if self._rounds is None:
            raise RuntimeError("step._rounds is not set")
        return run_qubit_rounds(
            session, self._rounds, plan=plan, candidates=candidates, step=self.name
        )

    def _execute_targets(
        self, session: ExecutionRuntime, targets: Target, plan: StepCalls
    ) -> StageResultsMap:
        """Run the pipeline targets: MUX targets by MUX, any other targets by qubit."""
        from qdash.workflow.service.targets import MuxTargets

        if isinstance(targets, MuxTargets):
            return _execute_mux_one_qubit(
                session,
                targets=targets,
                plan=plan,
                stage_name=self.name,
                execution_mode=self._scheduled_mode(),
            )
        return self._execute_scheduled(session, self._target_qids(session, targets), plan)

    def _execute_scheduled(
        self,
        session: ExecutionRuntime,
        qids: list[str],
        plan: StepCalls | None = None,
    ) -> StageResultsMap:
        """Execute explicit qubit IDs through hardware-aware scheduling."""
        return _execute_scheduled_one_qubit(
            session,
            qids=qids,
            plan=plan or self.step_calls(session),
            stage_name=self.name,
            execution_mode=self._scheduled_mode(),
        )

    def _execute_direct(
        self,
        session: ExecutionRuntime,
        qids: list[str],
    ) -> StageResultsMap:
        """Direct execution for tests and callers that explicitly need unscheduled qid parallelism."""
        return _execute_direct_one_qubit(
            session,
            qids=qids,
            plan=self.step_calls(session),
            stage_name=self.name,
        )

    def _complete(
        self,
        ctx: StepContext,
        raw_results: StageResultsMap,
        logger: Logger | LoggerAdapter[Logger],
    ) -> StepContext:
        """Build the typed result, record it in the context and log the success count."""
        result = self._build_result(raw_results)
        self._store_result(ctx, result)
        logger.info(
            "[%s] Completed. %s/%s successful",
            self.name,
            len(result.successful_qids()),
            len(result.qubits),
        )
        return ctx

    def _store_result(self, ctx: StepContext, result: OneQubitResult) -> None:
        """Record the step's result under its step_id; filters and later steps read it."""
        ctx.record_step_result(self.resolved_step_id, result)

    def _build_result(self, raw_results: StageResultsMap) -> OneQubitResult:
        """Build typed result from raw backend data."""
        return build_one_qubit_result(raw_results, self.resolved_step_id, self._extract_metrics)

    def _extract_metrics(self, raw: dict[str, Any]) -> dict[str, float]:
        """Step-level metrics from one qubit's raw call results; none by default.

        Read a call's outputs with ``QubitCalibData.call(call_id)`` or filter with
        ``call_id`` instead.
        """
        return {}


@dataclass
class OneQubit(_OneQubitStep):
    """One-qubit calibration step that runs the listed task calls on every qubit.

    The calls run in order on each qubit; a step may run the same task several
    times when each occurrence has its own ``call_id``. ``tasks`` is required;
    put ``TaskCall(name="Configure")`` first to configure each qubit before its
    tasks.

    Example:
        OneQubit(
            step_id="ramsey_two_pass",
            tasks=[
                TaskCall(name="CheckRamsey", call_id="ramsey_coarse",
                         run={"detuning": 0.001}),
                TaskCall(name="CheckRamsey", call_id="ramsey_fine",
                         run={"detuning": 0.0002}),
            ],
            continue_on_failure=True,
        )

    The first one-qubit step of a pipeline runs on the pipeline targets. After a
    filter, or an earlier ``OneQubit`` or ``BringUp`` step, it runs on the current
    candidate qubits.

    ``continue_on_failure`` keeps a target's later calls running after one of its
    calls fails. A call's ``on_failure="stop"`` keeps a prerequisite such as
    ``Configure`` fail-fast for that target; ``on_failure="continue"`` does the
    opposite under the default fail-fast policy. The step's result keeps every
    call in order; read one with ``result.get_qubit(qid).call("ramsey_fine")``.
    The step derives no step-level metrics: filter on a call's output with
    ``FilterByMetric(call_id=..., metric=...)``.

    Provides: candidate_qids and its step_id (default ``one_qubit``)
    """

    tasks: list[TaskCall]
    execution_mode: OneQubitStepExecutionMode = "parallel_by_round"
    rounds: list[list[str]] | None = None
    continue_on_failure: bool = False

    step_metrics: ClassVar[tuple[str, ...]] = ()

    def __post_init__(self) -> None:
        self._init_rounds()
        self.tasks = list(normalize_calls(self.tasks, where=f"{self.name}.tasks"))
        if not self.tasks:
            raise ValueError(f"{self.name}: tasks must list at least one TaskCall")

    @property
    @override
    def name(self) -> str:
        return self.step_id or "one_qubit"

    @property
    @override
    def provides(self) -> set[str]:
        return {self.resolved_step_id, "candidate_qids"}

    @property
    @override
    def connect_parent_backend(self) -> bool:
        """parallel_by_round and manual qubit tasks connect in isolated workers."""
        return self.execution_mode not in ("parallel_by_round", "manual")

    @override
    def calls(self) -> tuple[TaskCall, ...]:
        return tuple(self.tasks)

    @override
    def execute(
        self,
        session: ExecutionRuntime,
        targets: Target,
        ctx: StepContext,
    ) -> StepContext:
        """Run the calls on the pipeline targets, or on the current candidates."""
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
        if self._rounds is not None:
            candidates = (
                ctx.candidate_qids
                if has_previous_selection
                else self._target_qids(session, targets)
            )
            raw_results = self._execute_manual(session, candidates, plan)
        elif has_previous_selection:
            if not ctx.candidate_qids:
                logger.warning("[%s] No candidate qubits, skipping", self.name)
                self._store_result(ctx, OneQubitResult(step_id=self.resolved_step_id))
                return ctx
            raw_results = self._execute_scheduled(session, ctx.candidate_qids, plan)
        else:
            raw_results = self._execute_targets(session, targets, plan)

        return self._complete(ctx, raw_results, logger)
