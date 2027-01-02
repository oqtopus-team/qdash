"""Check user-written targets and execution rounds before anything measures.

``execution_mode="manual"`` steps list their rounds; before any target runs, the rounds are
checked with :mod:`qdash.common.manual_rounds` against the session's pinned MUX mapping,
the chip's wiring, its directed coupling IDs and the step's current qubits; the API preview
runs the same checks. A run checks every step's rounds up front, before
the scheduler plans them.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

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
from qdash.common.mux_mapping import canonical_qid
from qdash.workflow.core import TargetId
from qdash.workflow.planning.wiring import declared_wiring_path

if TYPE_CHECKING:
    from collections.abc import Sequence

    from qdash.common.mux_mapping import MuxMapping
    from qdash.datamodel.calibration_spec import CalibrationSpecTargets
    from qdash.plugin_sdk import TopologyView
    from qdash.workflow.execution.barriers.step_runtime import StepRuntime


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


def chip_qubit_ids(project_id: str | None, chip_id: str) -> set[str]:
    """Qubit IDs of the chip, as its records list them."""
    from qdash.repository import MongoChipRepository

    if project_id is None or project_id == "":
        raise ValueError(f"Cannot read the qubits of chip {chip_id!r} without a project")
    return set(MongoChipRepository().get_qubit_ids(project_id, chip_id))


def chip_coupling_ids(project_id: str | None, chip_id: str) -> set[str]:
    """Directed coupling IDs of the chip, as its records list them."""
    from qdash.repository import MongoChipRepository

    if project_id is None or project_id == "":
        raise ValueError(f"Cannot read the couplings of chip {chip_id!r} without a project")
    return set(MongoChipRepository().get_coupling_ids(project_id, chip_id))


def check_listed_targets(
    session: StepRuntime, targets: CalibrationSpecTargets, topology: TopologyView | None = None
) -> None:
    """Refuse listed qubits or pairs the chip does not have, as its records or the run's own
    ``topology`` list them; MUX targets resolve through the chip's own mapping.

    Raises:
        ValueError: A listed qubit or directed pair is not on the chip.
    """
    if targets.kind == "qids":
        check_listed_qubits(session, targets.qids or [], topology)
    elif targets.kind == "pairs":
        check_listed_pairs(session, targets.directed_pairs(), topology)


def check_listed_qubits(
    session: StepRuntime, qids: Sequence[str], topology: TopologyView | None = None
) -> None:
    """Refuse a listed qubit the chip does not have: one without a qubit record (or outside
    ``topology`` when given), or one its MUX mapping does not define.

    Raises:
        ValueError: A listed qubit is not on the chip.
    """
    recorded = (
        topology.qubits
        if topology is not None
        else chip_qubit_ids(session.project_id, session.chip_id)
    )
    known = {canonical_qid(qid) for qid in recorded}
    unknown = [
        qid
        for qid in qids
        if canonical_qid(qid) not in known or not session.mux_mapping.is_known(qid)
    ]
    if unknown:
        raise ValueError(f"Qubits not found on chip {session.chip_id}: {unknown}")


def check_listed_pairs(
    session: StepRuntime,
    pairs: Sequence[tuple[str, str]],
    topology: TopologyView | None = None,
) -> None:
    """Refuse a listed ``(control, target)`` pair that is no directed coupling of the chip.

    A run plans on the chip's couplings in both directions (a planner picks the one it
    runs), but a listed pair runs exactly as written, so it must be a coupling the chip
    records in that direction: its coupling records, or the couplings of ``topology`` when
    given.

    Raises:
        ValueError: A listed pair is no directed coupling of the chip.
    """
    if topology is not None:
        known = {TargetId.coupling(control, target).id for control, target in topology.couplings}
    else:
        known = chip_coupling_ids(session.project_id, session.chip_id)
    listed = [TargetId.coupling(control, target).id for control, target in pairs]
    unknown = [pair for pair in listed if pair not in known]
    if unknown:
        msg = (
            f"Coupling pairs not found on chip {session.chip_id}: {unknown}; a listed pair "
            "runs in its written direction, which must be a coupling the chip records"
        )
        raise ValueError(msg)


def check_qubit_rounds(
    session: StepRuntime,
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
    session: StepRuntime,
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
