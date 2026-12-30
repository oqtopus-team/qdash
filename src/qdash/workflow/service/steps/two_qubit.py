"""2-Qubit calibration steps.

This module defines steps for 2-qubit calibration:
- GenerateCRSchedule: CR schedule generation
- TwoQubit: the listed coupling task calls on the scheduled pairs

``TwoQubit`` takes an ``execution_mode``:
``automatic`` (default) groups pairs with the CR scheduler, and ``manual``
runs the step's ``rounds`` of directed pairs exactly as written (see
:mod:`qdash.datamodel.two_qubit_execution_mode`).

Automatic pairs come from the run's targets. With ``CouplingTargets`` the
scheduler groups exactly the listed directed pairs whose qubits are still
candidates; it never adds, reverses or replaces a pair. With qubit or MUX
targets it generates pairs from the candidate qubits.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, cast

from prefect import get_run_logger
from typing_extensions import override

from qdash.common.manual_rounds import PairRounds, mode_for_rounds, pair_rounds_for_mode
from qdash.datamodel.task_call import StepCalls, TaskCall, normalize_calls
from qdash.datamodel.two_qubit_execution_mode import (
    DEFAULT_MAX_PARALLEL_OPS,
    TwoQubitExecutionMode,
    scheduled_two_qubit_mode,
    validate_two_qubit_execution_mode,
)
from qdash.workflow.service.results import TwoQubitResult, build_two_qubit_result
from qdash.workflow.service.steps.base import CalibrationStep, CandidateSnapshot, TransformStep
from qdash.workflow.service.targets import CouplingTargets

if TYPE_CHECKING:
    from qdash.datamodel.step_record import TransformStepRecord
    from qdash.workflow.engine import CRScheduler
    from qdash.workflow.service._internal.runtime_protocol import StepRuntime
    from qdash.workflow.service._internal.types import TargetResultsMap
    from qdash.workflow.service.steps.context import StepContext
    from qdash.workflow.service.targets import Target

PairGroups = list[list[tuple[str, str]]]


def _run_coupling_groups(
    session: StepRuntime,
    coupling_groups: list[list[str]],
    plan: StepCalls,
) -> TargetResultsMap:
    """Run the plan on scheduled coupling groups.

    Groups run one after another because the CR schedule separates conflicting
    pairs; pairs within a group run in parallel processes, each running the
    plan's calls in order without waiting for the other pairs.
    """
    from qdash.workflow.service._internal.execution.parallel_tasks import (
        run_coupling_calibrations_parallel,
    )

    worker = session.worker_spec()
    all_raw_results: TargetResultsMap = {}
    for group in coupling_groups:
        all_raw_results.update(
            run_coupling_calibrations_parallel(
                coupling_qids=group,
                plan=plan,
                worker=worker,
            )
        )
    return all_raw_results


def _cr_scheduler(session: StepRuntime) -> CRScheduler:
    """CR scheduler on the session's pinned MUX mapping.

    The session resolved the chip topology once for its reservation and
    workers; scheduling must group pairs by that same mapping instead of
    reading a topology edited since.
    """
    from qdash.workflow.engine import CRScheduler

    return CRScheduler(
        session.username,
        session.chip_id,
        project_id=session.project_id,
        mux_mapping=session.mux_mapping,
        backend_name=session.backend_name,
    )


def _candidate_pairs(
    name: str, pairs: list[tuple[str, str]], candidates: list[str]
) -> list[tuple[str, str]]:
    """``pairs`` in order, without those whose qubits an earlier step filtered out."""
    current = set(candidates)
    kept = [(control, target) for control, target in pairs if {control, target} <= current]
    if len(kept) != len(pairs):
        dropped = [f"{c}-{t}" for c, t in pairs if (c, t) not in kept]
        get_run_logger().info(f"[{name}] Skipping pairs without candidate qubits: {dropped}")
    return kept


def _generate_groups(
    name: str,
    session: StepRuntime,
    targets: Target,
    candidates: list[str],
    max_parallel_ops: int,
    inverse: bool = False,
) -> PairGroups:
    """Group the pairs of an automatic step with the CR scheduler.

    ``CouplingTargets`` pairs are grouped as listed: ``schedule_pairs`` checks
    that each is a directed chip coupling and never adds, drops or reverses
    one. Other targets let the scheduler choose pairs among ``candidates``.
    """
    logger = get_run_logger()
    if isinstance(targets, CouplingTargets):
        if inverse:
            raise ValueError(
                f"[{name}] inverse does not apply to CouplingTargets: "
                "each (control, target) pair already states its direction"
            )
        pairs = _candidate_pairs(name, list(targets.pairs), candidates)
        if not pairs:
            logger.warning("[%s] No target pair has both qubits among the candidates", name)
            return []
        return (
            _cr_scheduler(session)
            .schedule_pairs(pairs, max_parallel_ops=max_parallel_ops)
            .parallel_groups
        )
    if len(candidates) < 2:
        logger.warning("[%s] Not enough candidates (%s) for 2Q", name, len(candidates))
        return []
    schedule = _cr_scheduler(session).generate(
        candidate_qubits=candidates, max_parallel_ops=max_parallel_ops, inverse=inverse
    )
    return schedule.parallel_groups


@dataclass
class GenerateCRSchedule(TransformStep):
    """Generate CR (Cross-Resonance) schedule for 2-qubit calibration.

    Uses CRScheduler to group pairs into parallel execution groups based on
    MUX conflicts and candidate qubit availability. Later automatic two-qubit
    steps reuse the groups, leaving out pairs whose qubits a later filter
    removed; they do not regroup them.

    The pairs depend on the run's targets:

    - ``CouplingTargets``: exactly the listed directed pairs whose qubits are
      still candidates, in their written direction. ``inverse=True`` is
      rejected because each pair already states its direction.
    - Qubit or MUX targets: the scheduler picks the pairs among the candidate
      qubits. ``inverse`` selects the CR direction from the checkerboard
      pattern: False (default) uses the control with the lower design
      frequency, True the control with the higher one.

    Requires: candidate_qids (at least 2 qubits)
    Provides: candidate_couplings (scheduled coupling pairs)
    """

    max_parallel_ops: int = 10
    inverse: bool = False
    # Direction and empty-schedule reason of the last execute, for result_record.
    _outcome: dict[str, str] = field(default_factory=dict, init=False, repr=False, compare=False)

    @property
    @override
    def name(self) -> str:
        return "generate_cr_schedule"

    @override
    def result_record(self, before: CandidateSnapshot, ctx: StepContext) -> TransformStepRecord:
        """The groups planned, in order, with the candidates they started from."""
        groups = ctx.metadata.get("cr_schedule") or []
        return (
            super()
            .result_record(before, ctx)
            .model_copy(
                update={
                    "kind": "cr_schedule",
                    "groups": [[f"{c}-{t}" for c, t in group] for group in groups],
                    "max_parallel_ops": self.max_parallel_ops,
                    "direction": self._outcome.get("direction"),
                    "message": self._outcome.get("message"),
                }
            )
        )

    @property
    @override
    def requires(self) -> set[str]:
        return {"candidate_qids"}

    @property
    @override
    def provides(self) -> set[str]:
        return {"candidate_couplings"}

    @override
    def execute(
        self,
        session: StepRuntime,
        targets: Target,
        ctx: StepContext,
    ) -> StepContext:
        """Generate the CR schedule for the targets and current candidates."""
        logger = get_run_logger()
        if isinstance(targets, CouplingTargets):
            direction = "as listed"
        else:
            direction = "reverse" if self.inverse else "forward"
        self._outcome = {"direction": direction}

        parallel_groups = _generate_groups(
            self.name,
            session,
            targets,
            ctx.candidate_qids,
            self.max_parallel_ops,
            inverse=self.inverse,
        )
        ctx.metadata["cr_schedule"] = parallel_groups
        if not parallel_groups:
            logger.warning("[%s] No valid CR pairs found", self.name)
            if isinstance(targets, CouplingTargets):
                reason = "No target pair has both qubits among the candidates"
            elif len(ctx.candidate_qids) < 2:
                reason = f"Fewer than 2 candidate qubits ({len(ctx.candidate_qids)})"
            else:
                reason = "The CR scheduler found no valid pair among the candidates"
            self._outcome["message"] = reason
            ctx.candidate_couplings = []
            return ctx

        # Flatten to coupling IDs
        all_couplings = [f"{c}-{t}" for group in parallel_groups for c, t in group]
        ctx.candidate_couplings = all_couplings
        logger.info(
            "[%s] Generated %s couplings in %s groups (direction: %s)",
            self.name,
            len(all_couplings),
            len(parallel_groups),
            direction,
        )
        return ctx


@dataclass
class TwoQubit(CalibrationStep):
    """2-qubit calibration step that runs the listed task calls on coupling pairs.

    ``execution_mode="automatic"`` (the default) uses the groups of an earlier
    ``GenerateCRSchedule`` if available in ``ctx.metadata["cr_schedule"]``,
    otherwise groups the pairs itself: the directed pairs of ``CouplingTargets``
    as listed, or pairs the scheduler picks among the candidate qubits for other
    targets. ``max_parallel_ops`` caps the pairs of a generated group (default
    10). With ``execution_mode="manual"`` it runs ``rounds`` of directed pairs
    exactly as written instead, and ``max_parallel_ops`` is rejected.

    Example:
        # Cross resonance, then the ZX90 pulse
        TwoQubit(
            tasks=[
                TaskCall(name="CheckCrossResonance"),
                TaskCall(name="CreateZX90"),
                TaskCall(name="CheckZX90"),
            ]
        )

        # Run ZX90 calibration twice with different settings
        TwoQubit(
            step_id="zx90_tune",
            tasks=[
                TaskCall(name="CreateZX90"),
                TaskCall(name="CheckZX90", call_id="zx90_check_coarse"),
                TaskCall(name="CheckZX90", call_id="zx90_check_fine", run={"shots": 4096}),
            ],
        )

        # Run exactly these rounds of directed (control, target) pairs
        TwoQubit(
            step_id="cr_rounds",
            execution_mode="manual",
            rounds=[[("0", "1"), ("4", "5")], [("8", "9")]],
            tasks=[TaskCall(name="CheckCrossResonance")],
        )

    ``continue_on_failure`` keeps a pair's independent later calls running. A
    call's ``on_failure="stop"`` keeps a prerequisite fail-fast for that pair.
    The step derives no step-level metrics; read a call with
    ``CouplingCalibData.call(call_id)``.

    Requires: candidate_qids
    Provides: candidate_couplings and its step_id (default ``two_qubit``)
    """

    tasks: list[TaskCall]
    execution_mode: TwoQubitExecutionMode = "automatic"
    rounds: list[list[tuple[str, str]]] | None = None
    max_parallel_ops: int | None = None
    continue_on_failure: bool = False
    _rounds: PairRounds | None = field(default=None, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        # Rounds with the mode at its default or "auto" run as written; "auto" otherwise is
        # the scheduler's choice, which this runtime makes as automatic.
        mode = mode_for_rounds(
            self.execution_mode, self.rounds, mode_given=self.execution_mode != "automatic"
        )
        self.execution_mode = validate_two_qubit_execution_mode(scheduled_two_qubit_mode(mode))
        rounds = pair_rounds_for_mode(
            self.execution_mode, self.rounds, self.max_parallel_ops, step=self.name
        )
        self.rounds = [list(round_) for round_ in rounds] if rounds is not None else None
        self._rounds = rounds
        self.tasks = list(normalize_calls(self.tasks, where=f"{self.name}.tasks"))
        if not self.tasks:
            raise ValueError(f"{self.name}: tasks must list at least one TaskCall")

    @property
    @override
    def name(self) -> str:
        return self.step_id or "two_qubit"

    @override
    def calls(self) -> tuple[TaskCall, ...]:
        return tuple(self.tasks)

    @property
    @override
    def requires(self) -> set[str]:
        return {"candidate_qids"}

    @property
    @override
    def provides(self) -> set[str]:
        return {self.resolved_step_id, "candidate_couplings"}

    @override
    def preflight(self, session: StepRuntime) -> None:
        """Check manual rounds against the chip before the run starts."""
        if self._rounds is not None:
            from qdash.workflow.service._internal.execution.manual_rounds import check_pair_rounds

            check_pair_rounds(session, self._rounds, step=self.name)

    @override
    def execute(
        self,
        session: StepRuntime,
        targets: Target,
        ctx: StepContext,
    ) -> StepContext:
        """Run the calls on the manual rounds or the automatic groups."""
        plan = self.step_calls(session)
        get_run_logger().info(
            "[%s] Starting with execution_mode=%s, %s calls: %s",
            self.name,
            self.execution_mode,
            len(plan.calls),
            [call.resolved_call_id for call in plan.calls],
        )
        result = self._run(session, targets, ctx, plan)
        ctx.record_step_result(self.resolved_step_id, result)
        return ctx

    def _run(
        self,
        session: StepRuntime,
        targets: Target,
        ctx: StepContext,
        plan: StepCalls,
    ) -> TwoQubitResult:
        """Run the manual rounds or automatic groups and build the step's result.

        The raw results are recorded as the step's stage result. Automatic mode
        with no pair to run returns an empty result and records no stage.
        """
        if self._rounds is not None:
            raw_results = self._run_manual(session, ctx, plan)
        else:
            automatic = self._run_automatic(session, targets, ctx, plan)
            if automatic is None:
                return TwoQubitResult(step_id=self.resolved_step_id)
            raw_results = automatic

        session.record_stage_result(self.name, raw_results)
        result = build_two_qubit_result(raw_results, self.resolved_step_id)
        get_run_logger().info(
            f"[{self.name}] Completed. "
            f"{len(result.successful_couplings())}/{len(raw_results)} successful"
        )
        return result

    def _run_manual(
        self, session: StepRuntime, ctx: StepContext, plan: StepCalls
    ) -> TargetResultsMap:
        """Run manual rounds after checking them against the current candidate qubits."""
        from qdash.workflow.service._internal.execution.manual_rounds import run_pair_rounds

        if "cr_schedule" in ctx.metadata:
            get_run_logger().info(
                f"[{self.name}] Manual rounds run as written; the earlier CR schedule is not used"
            )
        if self._rounds is None:
            raise RuntimeError("step._rounds is not set")
        return run_pair_rounds(
            session, self._rounds, plan=plan, candidates=ctx.candidate_qids, step=self.name
        )

    def _automatic_groups(
        self, session: StepRuntime, targets: Target, ctx: StepContext
    ) -> PairGroups:
        """Groups of an automatic run for the current candidates.

        A schedule from an earlier ``GenerateCRSchedule`` is reused without
        regrouping; only pairs with a qubit that a later filter removed are left
        out, and groups left empty are dropped. Otherwise the step generates its
        own groups (see :func:`_generate_groups`).
        """
        cached = cast("PairGroups | None", ctx.metadata.get("cr_schedule"))
        if cached is None:
            max_parallel_ops = (
                DEFAULT_MAX_PARALLEL_OPS if self.max_parallel_ops is None else self.max_parallel_ops
            )
            return _generate_groups(
                self.name, session, targets, ctx.candidate_qids, max_parallel_ops
            )
        get_run_logger().info(f"[{self.name}] Using the CR schedule of GenerateCRSchedule")
        groups = [_candidate_pairs(self.name, list(group), ctx.candidate_qids) for group in cached]
        return [group for group in groups if group]

    def _run_automatic(
        self,
        session: StepRuntime,
        targets: Target,
        ctx: StepContext,
        plan: StepCalls,
    ) -> TargetResultsMap | None:
        """Run the automatic groups; None when there is no pair to run."""
        logger = get_run_logger()
        parallel_groups = self._automatic_groups(session, targets, ctx)
        if not parallel_groups:
            logger.warning("[%s] No valid CR pairs found", self.name)
            return None
        coupling_groups = [[f"{c}-{t}" for c, t in group] for group in parallel_groups]
        logger.info(
            "[%s] Executing %s coupling pairs in %s groups",
            self.name,
            sum(len(group) for group in coupling_groups),
            len(coupling_groups),
        )
        return _run_coupling_groups(session, coupling_groups, plan)
