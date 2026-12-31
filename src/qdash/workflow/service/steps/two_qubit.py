"""The CR schedule step, ``GenerateCRSchedule``.

It plans which pairs a later automatic ``TwoQubit`` step runs, as a transform barrier. The
two-qubit step itself has no runtime class: the scheduler runs it straight from the spec
(see :mod:`qdash.datamodel.two_qubit_execution_mode`).

The pairs come from the run's targets. With ``CouplingTargets`` exactly the listed directed
pairs whose qubits are still candidates run; none is added, reversed or replaced. With
qubit or MUX targets the planner selects pairs among the candidate qubits.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from prefect import get_run_logger
from typing_extensions import override

from qdash.workflow.planning import pair_planning
from qdash.workflow.service import round_checks
from qdash.workflow.service.steps.base import CandidateSnapshot, TransformStep
from qdash.workflow.service.targets import CouplingTargets

if TYPE_CHECKING:
    from qdash.datamodel.step_record import TransformStepRecord
    from qdash.workflow.execution.barriers.step_runtime import StepRuntime
    from qdash.workflow.planning.pair_planning import PairGroups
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
    ids = [f"{control}-{target}" for control, target in pairs]
    if len(ids) != len(set(ids)):
        raise ValueError(f"[{name}] Coupling pairs must not contain duplicates")
    known = round_checks.chip_coupling_ids(session.project_id, session.chip_id)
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
    way). QDash groups them into rounds that share no qubit, MUX or wiring resource, each
    holding at most ``max_parallel_ops`` pairs (see :mod:`qdash.workflow.planning.pair_planning`).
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
        pairs = _listed_pairs(name, session, pairs)
    else:
        if len(candidates) < 2:
            logger.warning("[%s] Not enough candidates (%s) for 2Q", name, len(candidates))
            return []
        plan = pair_planning.plan_pairs(
            chip_id=session.chip_id,
            project_id=session.project_id,
            backend_name=session.backend_name,
            mux_mapping=session.mux_mapping,
            candidates=candidates,
            inverse=inverse,
        )
        pairs = [pair_planning.coupling_pair(target) for target in plan.selected_targets]
    return pair_planning.group_pairs(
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
    QDash groups them, so that pairs sharing a qubit, a MUX or a wiring resource run in
    different groups. Later automatic two-qubit steps that name no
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
