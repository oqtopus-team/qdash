"""Run user-written execution rounds exactly as written.

``execution_mode="manual"`` steps hand their rounds here. Before any worker
starts, the rounds are checked with :mod:`qdash.common.manual_rounds` against
the session's pinned MUX mapping, the chip's wiring, its directed coupling IDs
and the step's current qubits; the API preview runs the same checks. Then every round runs its targets in
parallel and the next round starts after every target of the round finished.
No round is colored, reordered, chunked or reversed, and no earlier CR schedule
or target override replaces it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from prefect import get_run_logger

from qdash.common.manual_rounds import (
    ManualRoundsError,
    PairRounds,
    QubitRounds,
    load_wiring_entries,
    needs_wiring,
    pair_candidate_issues,
    pair_round_issues,
    pair_topology_issues,
    qubit_candidate_issues,
    qubit_round_issues,
    qubit_topology_issues,
)
from qdash.workflow.engine.scheduler.wiring import declared_wiring_path

if TYPE_CHECKING:
    from collections.abc import Sequence

    from qdash.common.mux_mapping import MuxMapping
    from qdash.datamodel.task_call import StepCalls
    from qdash.workflow.service._internal.runtime import ExecutionRuntime
    from qdash.workflow.service._internal.types import StageResultsMap, TargetResultsMap

MANUAL_STAGE_RESULT = "1q_manual"


def chip_wiring(
    chip_id: str,
    mux_mapping: MuxMapping | None = None,
    *,
    backend_name: str | None = None,
) -> list[dict[str, Any]] | None:
    """The MUX entries of the chip's wiring.yaml, as the schedulers read it.

    The file is the one ``backend_name`` (default: the deployment's default
    backend) declares. A topology without any MUX needs no wiring: its qubits
    are all standalone. ``None`` means the backend declares no wiring file (a
    database-only backend), so only the checks that need no wiring apply.
    """
    if not needs_wiring(mux_mapping):
        return []
    wiring_path = declared_wiring_path(chip_id, backend_name)
    if wiring_path is None:
        return None
    return load_wiring_entries(wiring_path, chip_id)


def chip_coupling_ids(project_id: str | None, chip_id: str) -> set[str]:
    """Directed coupling IDs of the chip, as ``CRScheduler.schedule_pairs`` checks them."""
    from qdash.repository import MongoChipRepository

    if project_id is None or project_id == "":
        raise ValueError(f"Cannot read the couplings of chip {chip_id!r} without a project")
    return set(MongoChipRepository().get_coupling_ids(project_id, chip_id))


def check_qubit_rounds(
    session: ExecutionRuntime,
    rounds: QubitRounds,
    *,
    step: str,
    candidates: Sequence[str] | None = None,
) -> None:
    """Raise :class:`ManualRoundsError` for rounds the model or the candidates reject.

    Membership comes from the session's pinned MUX mapping, the same mapping
    its workers, resource reservations and MUX fan-out use. An unusable chip
    topology raises ``MuxMappingError`` before any target runs.
    """
    mapping = session.mux_mapping
    wiring = chip_wiring(session.chip_id, mapping, backend_name=session.backend_name)
    issues = (
        qubit_topology_issues(rounds, mapping)
        if wiring is None
        else qubit_round_issues(rounds, wiring, mapping)
    )
    if candidates is not None:
        issues.extend(qubit_candidate_issues(rounds, candidates))
    if issues:
        raise ManualRoundsError(step, issues)


def check_pair_rounds(
    session: ExecutionRuntime,
    rounds: PairRounds,
    *,
    step: str,
    candidates: Sequence[str] | None = None,
) -> None:
    """Raise :class:`ManualRoundsError` for pairs the model or the candidates reject.

    Uses the session's pinned MUX mapping, as :func:`check_qubit_rounds` does.
    """
    mapping = session.mux_mapping
    wiring = chip_wiring(session.chip_id, mapping, backend_name=session.backend_name)
    coupling_ids = chip_coupling_ids(session.project_id, session.chip_id)
    issues = (
        pair_topology_issues(rounds, coupling_ids, mapping)
        if wiring is None
        else pair_round_issues(rounds, wiring, coupling_ids, mapping)
    )
    if candidates is not None:
        issues.extend(pair_candidate_issues(rounds, candidates))
    if issues:
        raise ManualRoundsError(step, issues)


def run_qubit_rounds(
    session: ExecutionRuntime,
    rounds: QubitRounds,
    *,
    plan: StepCalls,
    candidates: Sequence[str],
    step: str,
) -> StageResultsMap:
    """Check, then run each round's qubits in parallel and the rounds in order.

    Returns ``{"round_1": {qid: result, ...}, ...}``.
    """
    from qdash.workflow.service._internal.scheduling_tasks import (
        run_qubit_calibrations_parallel,
    )

    check_qubit_rounds(session, rounds, step=step, candidates=candidates)
    logger = get_run_logger()
    worker = session.worker_spec()
    results: StageResultsMap = {}
    for number, round_ in enumerate(rounds, start=1):
        logger.info("[%s] manual round %s/%s: %s", step, number, len(rounds), ", ".join(round_))
        results[f"round_{number}"] = run_qubit_calibrations_parallel(
            qids=list(round_), plan=plan, worker=worker
        )
    session.record_stage_result(MANUAL_STAGE_RESULT, results)
    return results


def run_pair_rounds(
    session: ExecutionRuntime,
    rounds: PairRounds,
    *,
    plan: StepCalls,
    candidates: Sequence[str],
    step: str,
) -> TargetResultsMap:
    """Check, then run each round's pairs in parallel and the rounds in order.

    Returns ``{"control-target": result, ...}``.
    """
    from qdash.workflow.service._internal.scheduling_tasks import (
        run_coupling_calibrations_parallel,
    )

    check_pair_rounds(session, rounds, step=step, candidates=candidates)
    logger = get_run_logger()
    worker = session.worker_spec()
    results: TargetResultsMap = {}
    for number, round_ in enumerate(rounds, start=1):
        coupling_ids = [f"{control}-{target}" for control, target in round_]
        logger.info(
            "[%s] manual round %s/%s: %s", step, number, len(rounds), ", ".join(coupling_ids)
        )
        results.update(
            run_coupling_calibrations_parallel(coupling_qids=coupling_ids, plan=plan, worker=worker)
        )
    return results
