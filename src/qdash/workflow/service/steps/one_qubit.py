"""The 1-qubit calibration step, ``OneQubit``.

``OneQubit`` runs the task calls it lists on every qubit; it has no default
task list, so a step passes explicit ``TaskCall`` entries in ``tasks``.

The step takes an ``execution_mode`` (default ``parallel_by_round``) that decides
where and when its targets run; see :mod:`qdash.datamodel.one_qubit_execution_mode`
for ``parallel_by_round`` versus ``parallel_by_mux``. With ``execution_mode="manual"``
the step's ``rounds`` list the rounds explicitly, and the scheduler runs them exactly as
written (checked by :mod:`qdash.workflow.service._internal.round_checks`). Any other value,
``rounds`` without ``manual``, or ``manual`` without ``rounds`` raises ``ValueError`` when
the step is constructed.

The scheduler (:mod:`qdash.workflow.planning` and :mod:`qdash.workflow.execution`) plans
and runs every mode except the two hardware modes, ``parallel_batch`` and
``simultaneous_spectroscopy``, which batch the hardware themselves: only those reach
:meth:`OneQubit.execute`, as a barrier on the step runtime.

The step lists its work as ``TaskCall`` entries. It may run the same task
more than once when each occurrence has its own ``call_id``; each call on each
target produces its own task result.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, ClassVar

from prefect import get_run_logger
from typing_extensions import override

from qdash.common.manual_rounds import QubitRounds, mode_for_rounds, qubit_rounds_for_mode
from qdash.datamodel.one_qubit_execution_mode import (
    OneQubitExecutionMode,
    OneQubitStepExecutionMode,
    scheduled_one_qubit_mode,
    validate_max_parallel_workers,
    validate_one_qubit_execution_mode,
    validate_one_qubit_step_execution_mode,
)
from qdash.datamodel.task_call import StepCalls, TaskCall, normalize_calls
from qdash.workflow.service.results import OneQubitResult, build_one_qubit_result
from qdash.workflow.service.steps.base import CalibrationStep

if TYPE_CHECKING:
    from collections.abc import Sequence
    from logging import Logger, LoggerAdapter

    from qdash.workflow.service._internal.runtime_protocol import StepRuntime
    from qdash.workflow.service._internal.types import StageResultsMap
    from qdash.workflow.service.steps.context import StepContext
    from qdash.workflow.service.targets import MuxTargets, Target


def _execute_scheduled_one_qubit(
    session: StepRuntime,
    *,
    qids: list[str],
    plan: StepCalls,
    execution_mode: OneQubitExecutionMode,
    max_parallel_workers: int | None = None,
) -> StageResultsMap:
    """Run explicit qubit targets through the same scheduler used by MUX targets."""
    from qdash.workflow.service._internal.execution.one_qubit_strategy import (
        OneQubitConfig,
        get_one_qubit_strategy,
    )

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
        max_parallel_workers=max_parallel_workers,
    )
    return get_one_qubit_strategy(execution_mode).execute(session, config)


def _execute_mux_one_qubit(
    session: StepRuntime,
    *,
    targets: MuxTargets,
    plan: StepCalls,
    execution_mode: OneQubitExecutionMode,
    max_parallel_workers: int | None = None,
) -> StageResultsMap:
    """Run MUX targets through the selected one-qubit strategy."""
    from qdash.workflow.service._internal.execution.one_qubit_strategy import (
        OneQubitConfig,
        get_one_qubit_strategy,
    )

    config = OneQubitConfig(
        mux_ids=targets.mux_ids,
        exclude_qids=targets.exclude_qids,
        plan=plan,
        max_parallel_workers=max_parallel_workers,
    )
    return get_one_qubit_strategy(execution_mode).execute(session, config)


HARDWARE_MODES: frozenset[str] = frozenset({"parallel_batch", "simultaneous_spectroscopy"})
"""The modes that batch the hardware themselves and so run on the step runtime."""


@dataclass
class OneQubit(CalibrationStep):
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

    The first one-qubit step of a run uses the run's targets. After a
    filter, or an earlier ``OneQubit`` or ``BringUp`` step, it runs on the current
    candidate qubits.

    ``continue_on_failure`` keeps a target's later calls running after one of its
    calls fails. A call's ``on_failure="stop"`` keeps a prerequisite such as
    ``Configure`` fail-fast for that target; ``on_failure="continue"`` does the
    opposite under the default fail-fast policy. The step's result keeps every
    call in order; read one with ``result.get_qubit(qid).call("ramsey_fine")``.
    ``max_parallel_workers`` caps the worker processes of a ``parallel_batch``
    step; ``None`` uses the server's ``QDASH_MAX_PARALLEL_WORKERS``, which also
    caps a larger value. Other modes reject it.
    The step derives no step-level metrics: filter on a call's output with
    ``FilterByMetric(call_id=..., metric=...)``.

    Provides: candidate_qids and its step_id (default ``one_qubit``)
    """

    tasks: list[TaskCall]
    execution_mode: OneQubitStepExecutionMode = "parallel_by_round"
    rounds: list[list[str]] | None = None
    continue_on_failure: bool = False
    max_parallel_workers: int | None = None
    _rounds: QubitRounds | None = field(default=None, init=False, repr=False, compare=False)

    step_metrics: ClassVar[tuple[str, ...]] = ()

    def __post_init__(self) -> None:
        # Rounds with the mode at its default or "auto" run as written; "auto" otherwise is
        # the scheduler's choice, which this runtime makes as parallel_by_round.
        mode = mode_for_rounds(
            self.execution_mode,
            self.rounds,
            mode_given=self.execution_mode != "parallel_by_round",
        )
        self.execution_mode = validate_one_qubit_step_execution_mode(
            scheduled_one_qubit_mode(mode, default="parallel_by_round")
        )
        self.max_parallel_workers = validate_max_parallel_workers(
            self.execution_mode, self.max_parallel_workers, step=self.name
        )
        rounds = qubit_rounds_for_mode(self.execution_mode, self.rounds, step=self.name)
        self.rounds = [list(round_) for round_ in rounds] if rounds is not None else None
        self._rounds = rounds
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
        targets: Target,
        ctx: StepContext,
    ) -> StepContext:
        """Run a hardware-mode step on the run's targets, or on the current candidates.

        Only a ``parallel_batch`` or ``simultaneous_spectroscopy`` step runs here, as a
        barrier; the scheduler plans and runs every other execution mode, manual rounds
        included, itself.

        Raises:
            RuntimeError: The step's mode is not a hardware mode.
        """
        if self.execution_mode not in HARDWARE_MODES:
            msg = (
                f"[{self.name}] A OneQubit step with execution_mode={self.execution_mode!r} "
                "runs on the scheduler (CalibrationSession.run or the calibration run flow), "
                "not on the step runtime"
            )
            raise RuntimeError(msg)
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
                from qdash.workflow.service._internal.execution.mux_execution import (
                    check_parallel_batch_targets,
                )

                check_parallel_batch_targets(session, plan, ctx.candidate_qids, step=self.name)
            raw_results = self._execute_scheduled(session, ctx.candidate_qids, plan)
        else:
            raw_results = self._execute_targets(session, targets, plan)

        return self._complete(ctx, raw_results, logger)

    @override
    def preflight(self, session: StepRuntime) -> None:
        """Check manual rounds, or a batch mode's plan, before the run starts."""
        if self._rounds is not None:
            from qdash.workflow.service._internal.round_checks import check_qubit_rounds

            check_qubit_rounds(session, self._rounds, step=self.name)
        if self.execution_mode == "parallel_batch":
            from qdash.workflow.service._internal.execution.mux_execution import (
                check_parallel_batch_plan,
            )

            check_parallel_batch_plan(session, self.step_calls(session))
        elif self.execution_mode == "simultaneous_spectroscopy":
            from qdash.workflow.service._internal.execution.mux_execution import (
                check_simultaneous_spectroscopy_plan,
            )

            check_simultaneous_spectroscopy_plan(session, self.step_calls(session))

    @override
    def check_candidates(self, session: StepRuntime, candidates: Sequence[str]) -> None:
        """Check manual rounds against the step's current qubits."""
        if self._rounds is not None:
            from qdash.workflow.service._internal.round_checks import check_qubit_rounds

            check_qubit_rounds(session, self._rounds, step=self.name, candidates=candidates)

    @override
    def preflight_targets(self, session: StepRuntime, targets: Target) -> None:
        """Reject ``parallel_batch`` targets that drop a needed MUX representative.

        Later steps run on a subset of the run's targets, so a selection
        rejected here could never run either.
        """
        if self.execution_mode != "parallel_batch":
            return
        from qdash.workflow.service._internal.execution.mux_execution import (
            check_parallel_batch_targets,
        )

        check_parallel_batch_targets(
            session, self.step_calls(session), self._target_qids(session, targets), step=self.name
        )

    @staticmethod
    def _target_qids(session: StepRuntime, targets: Target) -> list[str]:
        return targets.to_qids(
            session.chip_id, mux_mapping=session.mux_mapping, backend_name=session.backend_name
        )

    def _execute_targets(
        self, session: StepRuntime, targets: Target, plan: StepCalls
    ) -> StageResultsMap:
        """Run the initial targets: MUX targets by MUX, any other targets by qubit."""
        from qdash.workflow.service.targets import MuxTargets

        if isinstance(targets, MuxTargets):
            return _execute_mux_one_qubit(
                session,
                targets=targets,
                plan=plan,
                execution_mode=validate_one_qubit_execution_mode(self.execution_mode),
                max_parallel_workers=self.max_parallel_workers,
            )
        return self._execute_scheduled(session, self._target_qids(session, targets), plan)

    def _execute_scheduled(
        self,
        session: StepRuntime,
        qids: list[str],
        plan: StepCalls | None = None,
    ) -> StageResultsMap:
        """Execute explicit qubit IDs through hardware-aware scheduling."""
        return _execute_scheduled_one_qubit(
            session,
            qids=qids,
            plan=plan or self.step_calls(session),
            execution_mode=validate_one_qubit_execution_mode(self.execution_mode),
            max_parallel_workers=self.max_parallel_workers,
        )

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
