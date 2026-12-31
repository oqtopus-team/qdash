"""2-Qubit calibration steps.

This module defines steps for 2-qubit calibration:
- GenerateCRSchedule: CR schedule generation (a transform barrier)
- TwoQubit: the listed coupling task calls on the planned pairs

Workflow Core V2 runs a ``TwoQubit`` step: ``execution_mode="automatic"`` (default) has the
step's two-qubit TargetPlanner (``scheduler``, else the backend's default, ``qubex-cr`` for
Qubex) select and orient the pairs, and the engine schedule them; ``manual`` runs the
step's ``rounds`` of directed pairs exactly as written (see
:mod:`qdash.datamodel.two_qubit_execution_mode`).

Automatic pairs come from the run's targets. With ``CouplingTargets`` exactly the listed
directed pairs whose qubits are still candidates run; none is added, reversed or replaced.
With qubit or MUX targets the planner selects pairs among the candidate qubits.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from prefect import get_run_logger
from typing_extensions import override

from qdash.common.manual_rounds import PairRounds, mode_for_rounds, pair_rounds_for_mode
from qdash.datamodel.task_call import TaskCall, normalize_calls
from qdash.datamodel.two_qubit_execution_mode import (
    TwoQubitExecutionMode,
    scheduled_two_qubit_mode,
    validate_two_qubit_execution_mode,
)
from qdash.workflow.service.steps.base import CalibrationStep, CandidateSnapshot, TransformStep
from qdash.workflow.service.targets import CouplingTargets

if TYPE_CHECKING:
    from collections.abc import Sequence

    from qdash.datamodel.step_record import TransformStepRecord
    from qdash.workflow.service._internal.pair_planning import PairGroups
    from qdash.workflow.service._internal.runtime_protocol import StepRuntime
    from qdash.workflow.service.steps.context import StepContext
    from qdash.workflow.service.targets import Target


def _candidate_pairs(
    name: str, pairs: list[tuple[str, str]], candidates: list[str]
) -> list[tuple[str, str]]:
    """``pairs`` in order, without those whose qubits an earlier step filtered out."""
    current = set(candidates)
    kept = [(control, target) for control, target in pairs if {control, target} <= current]
    if len(kept) != len(pairs):
        dropped = [f"{c}-{t}" for c, t in pairs if (c, t) not in kept]
        get_run_logger().info("[%s] Skipping pairs without candidate qubits: %s", name, dropped)
    return kept


def _listed_pairs(
    name: str, session: StepRuntime, pairs: list[tuple[str, str]]
) -> list[tuple[str, str]]:
    """``pairs`` as listed, refusing duplicates and pairs that are no directed coupling of
    the chip: a listed pair is never added, dropped or reversed."""
    from qdash.workflow.service._internal.round_checks import chip_coupling_ids

    ids = [f"{control}-{target}" for control, target in pairs]
    if len(ids) != len(set(ids)):
        raise ValueError(f"[{name}] Coupling pairs must not contain duplicates")
    known = chip_coupling_ids(session.project_id, session.chip_id)
    unknown = [pair for pair in ids if pair not in known]
    if unknown:
        raise ValueError(f"[{name}] Coupling pairs not found on chip {session.chip_id}: {unknown}")
    return pairs


def _generate_groups(
    name: str,
    session: StepRuntime,
    targets: Target,
    candidates: list[str],
    max_parallel_ops: int,
    inverse: bool = False,
) -> PairGroups:
    """The pairs of the step, grouped into rounds that run together.

    ``CouplingTargets`` pairs run as listed. Other targets let the backend's two-qubit
    TargetPlanner select and orient pairs among ``candidates`` (``inverse``: the other
    way). The backend's two-qubit scheduler plugin groups them, each group holding at most
    ``max_parallel_ops`` pairs (see :mod:`qdash.workflow.service._internal.pair_planning`).
    """
    from qdash.workflow.service._internal.pair_planning import (
        coupling_pair,
        group_pairs,
        plan_pairs,
    )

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
        pairs = _listed_pairs(name, session, pairs)
    else:
        if len(candidates) < 2:
            logger.warning("[%s] Not enough candidates (%s) for 2Q", name, len(candidates))
            return []
        plan = plan_pairs(
            chip_id=session.chip_id,
            project_id=session.project_id,
            backend_name=session.backend_name,
            mux_mapping=session.mux_mapping,
            candidates=candidates,
            inverse=inverse,
        )
        pairs = [coupling_pair(target) for target in plan.selected_targets]
    return group_pairs(
        pairs,
        chip_id=session.chip_id,
        backend_name=session.backend_name,
        mux_mapping=session.mux_mapping,
        max_parallel_ops=max_parallel_ops,
    )


@dataclass
class GenerateCRSchedule(TransformStep):
    """Generate CR (Cross-Resonance) schedule for 2-qubit calibration.

    The backend's two-qubit TargetPlanner (``qubex-cr`` for Qubex) selects the pairs and
    its two-qubit scheduler plugin groups them, so that pairs sharing a qubit, a MUX or a
    wiring resource run in different groups. Later automatic two-qubit steps that name no
    planner run the scheduled pairs, leaving out those whose qubits a later filter removed.

    Prefer ``TwoQubit(scheduler="qubex-cr", ...)``, which plans the pairs itself; this step
    remains for specs that list it.

    The pairs depend on the run's targets:

    - ``CouplingTargets``: exactly the listed directed pairs whose qubits are
      still candidates, in their written direction. ``inverse=True`` is
      rejected because each pair already states its direction.
    - Qubit or MUX targets: the planner picks the pairs among the candidate
      qubits. ``inverse`` selects the CR direction: False (default) uses the
      control with the lower frequency, True the control with the higher one.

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
                reason = "The two-qubit planner found no valid pair among the candidates"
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

    Workflow Core V2 runs it. ``execution_mode="automatic"`` (the default) runs the pairs
    of an earlier ``GenerateCRSchedule`` when there is one, otherwise the pairs the step's
    TargetPlanner selects: the directed pairs of ``CouplingTargets`` as listed, or pairs
    among the candidate qubits for other targets. ``max_parallel_ops`` caps the pairs that
    run at once (default 10). With ``execution_mode="manual"`` it runs ``rounds`` of
    directed pairs exactly as written instead, and ``max_parallel_ops`` is rejected.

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
            from qdash.workflow.service._internal.round_checks import check_pair_rounds

            check_pair_rounds(session, self._rounds, step=self.name)

    @override
    def check_candidates(self, session: StepRuntime, candidates: Sequence[str]) -> None:
        """Check manual rounds against the step's current qubits."""
        if self._rounds is not None:
            from qdash.workflow.service._internal.round_checks import check_pair_rounds

            check_pair_rounds(session, self._rounds, step=self.name, candidates=candidates)

    @override
    def execute(
        self,
        session: StepRuntime,
        targets: Target,
        ctx: StepContext,
    ) -> StepContext:
        """Refuse to run here: Workflow Core V2 plans and runs a two-qubit step.

        Raises:
            RuntimeError: Always.
        """
        msg = (
            f"[{self.name}] A TwoQubit step runs on Workflow Core V2 "
            "(CalibrationSession.run or the calibration run flow), not on the step runtime"
        )
        raise RuntimeError(msg)
