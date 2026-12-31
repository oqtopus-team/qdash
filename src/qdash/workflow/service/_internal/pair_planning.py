"""Which couplings a two-qubit step runs, and which of them run together.

The couplings come from the backend's two-qubit :class:`~qdash.plugin_sdk.TargetPlanner`, as
Workflow Core V2 plans a step (``qubex-cr`` for Qubex: each coupling oriented from the lower
to the higher frequency, ``inverse`` the other way, filtered by fidelity); a backend without
one runs the chip's couplings among the candidate qubits. The rounds come from the backend's
two-qubit scheduler plugin (``resource-conflict-2q`` by default): couplings that share a
qubit, a MUX or a wiring resource never run together, and each round holds at most
``max_parallel_ops`` couplings.

Workflow Core V2 plans its two-qubit steps with the same planners; the step runtime uses
these helpers where V2 does not schedule a step itself (a ``GenerateCRSchedule`` barrier)
and to resolve a run's coupling targets before it starts.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from qdash.plugin_sdk import TargetPlan, TargetPlanRequest, TopologyView, TwoQubitScheduleInput
from qdash.workflow.v2 import TargetId

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from qdash.common.config.topology import TopologyDefinition
    from qdash.common.mux_mapping import MuxMapping
    from qdash.plugin_sdk import BaseBackend, TargetPlanner
    from qdash.repository.calibration_state import RevisionedCalibrationStateStore

__all__ = [
    "PairGroups",
    "calibration_state",
    "chip_couplings",
    "chip_topology",
    "coupling_pair",
    "group_pairs",
    "plan_pairs",
    "resolve_pair_planner",
    "topology_view",
]

PairGroups = list[list[tuple[str, str]]]
"""Rounds of directed ``(control, target)`` couplings: one round after another, the
couplings of a round together."""


def chip_topology(project_id: str, chip_id: str) -> TopologyView:
    """The chip as a planner sees it: its qubits and couplings as its records list them,
    each coupling in both directions (a planner picks the one it runs), with the design
    directions and qubit positions of the topology its ``topology_id`` names.

    Raises:
        MuxMappingError: The chip's topology is missing or invalid.
    """
    from qdash.repository.chip import MongoChipRepository
    from qdash.repository.chip_mux_mapping import resolve_chip_topology

    repository = MongoChipRepository()
    qubits = repository.get_qubit_ids(project_id, chip_id)
    couplings: list[tuple[str, str]] = []
    for coupling in repository.get_coupling_ids(project_id, chip_id):
        parsed = TargetId(coupling)
        if parsed.kind != "coupling":
            continue
        control, target = parsed.qubits
        couplings.extend([(control, target), (target, control)])
    return topology_view(
        qubits, dict.fromkeys(couplings), resolve_chip_topology(project_id, chip_id)
    )


def topology_view(
    qubits: Iterable[str],
    couplings: Iterable[tuple[str, str]],
    topology: TopologyDefinition | None,
) -> TopologyView:
    """``qubits`` and directed ``couplings`` with what ``topology`` declares about them.

    A ``checkerboard_cr`` topology gives each of its couplings, as ``[control, target]``,
    its design direction; any topology gives each of its qubits its ``(row, col)``.
    """
    directions: dict[tuple[str, str], str] = {}
    coordinates: dict[str, tuple[float, float]] = {}
    if topology is not None:
        if topology.direction_convention == "checkerboard_cr":
            directions = {
                (str(control), str(target)): topology.direction_convention
                for control, target in topology.couplings
            }
        coordinates = {
            str(qid): (float(position.row), float(position.col))
            for qid, position in topology.qubits.items()
        }
    return TopologyView(
        qubits=tuple(qubits),
        couplings=tuple(couplings),
        design_directions=directions,
        coordinates=coordinates,
    )


def coupling_pair(coupling: str) -> tuple[str, str]:
    """The ``(control, target)`` qubits of the coupling ID ``coupling``.

    Raises:
        ValueError: ``coupling`` is no coupling ID.
    """
    parsed = TargetId(coupling)
    if parsed.kind != "coupling":
        raise ValueError(f"{coupling!r} is not a coupling ID")
    control, target = parsed.qubits
    return control, target


def _lower_first(control: str, target: str) -> bool:
    """Whether ``(control, target)`` is the lower-qubit-first direction of its coupling."""
    if control.isdecimal() and target.isdecimal():
        return int(control) < int(target)
    return control < target


def chip_couplings(topology: TopologyView, qids: Iterable[str]) -> list[str]:
    """The chip's couplings among ``qids``, each once, lower qubit first."""
    wanted = set(qids)
    return [
        TargetId.coupling(control, target).id
        for control, target in topology.couplings
        if {control, target} <= wanted and _lower_first(control, target)
    ]


def calibration_state(
    store: RevisionedCalibrationStateStore,
    *,
    project_id: str,
    chip_id: str,
    candidates: Iterable[str],
    topology: TopologyView,
) -> dict[str, dict[str, Any]]:
    """What ``store`` holds now for the candidate qubits and the couplings among them, as
    a planner reads it."""
    from qdash.workflow.engine.v2_runner import calibration_state_from_store

    qubits = frozenset(candidates)
    couplings = {
        TargetId.coupling(control, target).id
        for control, target in topology.couplings
        if control in qubits and target in qubits
    }
    return calibration_state_from_store(
        store,
        project_id=project_id,
        chip_id=chip_id,
        targets=[*sorted(qubits), *sorted(couplings)],
    )


def resolve_pair_planner(
    scheduler: str | None,
    backend: type[BaseBackend] | BaseBackend | str | None,
    planners: Mapping[str, TargetPlanner] | None = None,
) -> TargetPlanner:
    """The planner of a two-qubit step naming ``scheduler`` (``None``: none): a planner of
    ``planners`` by that name, else the registry's (the backend's default for none)."""
    from qdash.workflow.engine.scheduler.registry import resolve_target_planner

    if scheduler is not None and planners is not None and scheduler in planners:
        return planners[scheduler]
    return resolve_target_planner("two_qubit", scheduler, backend=backend)


def plan_pairs(
    *,
    chip_id: str,
    project_id: str,
    backend_name: str | None,
    mux_mapping: MuxMapping,
    candidates: Sequence[str],
    inverse: bool = False,
    topology: TopologyView | None = None,
    store: RevisionedCalibrationStateStore | None = None,
) -> TargetPlan:
    """The couplings among the ``candidates`` qubits the backend's two-qubit planner runs,
    oriented as it orients them (``inverse``: the other way). ``backend_name`` defaults to
    the deployment's default backend.

    The identity planner (a backend without a planner of its own) runs the chip's couplings
    among the candidates, lower qubit first.
    """
    from qdash.repository.calibration_state import MongoCalibrationStateStore
    from qdash.workflow.backends.registry import backend_class
    from qdash.workflow.engine.v2_graph import run_target_planner

    found = topology if topology is not None else chip_topology(project_id, chip_id)
    planner = resolve_pair_planner(None, backend_class(backend_name))
    offered: tuple[str, ...] = ()
    if planner.name == "identity":
        offered = tuple(chip_couplings(found, candidates))
    state = calibration_state(
        store if store is not None else MongoCalibrationStateStore(),
        project_id=project_id,
        chip_id=chip_id,
        candidates=candidates,
        topology=found,
    )
    request = TargetPlanRequest(
        chip_id,
        "two_qubit",
        candidate_targets=offered,
        candidate_qids=frozenset(candidates),
        topology=found,
        qid_to_mux={
            qid: mux for qid in found.qubits if (mux := mux_mapping.find_mux(qid)) is not None
        },
        calibration_state=state,
        options={"inverse": True} if inverse else {},
    )
    return run_target_planner(planner, request)


def group_pairs(
    pairs: Sequence[tuple[str, str]],
    *,
    chip_id: str,
    backend_name: str | None,
    mux_mapping: MuxMapping,
    max_parallel_ops: int,
) -> PairGroups:
    """``pairs`` in rounds that share no qubit, MUX or wiring resource (the backend's
    two-qubit scheduler plugin decides), each cut to at most ``max_parallel_ops``.

    Raises:
        ValueError: ``max_parallel_ops`` is below 1.
    """
    from qdash.workflow.engine.scheduler.registry import resolve_two_qubit_scheduler_plugin
    from qdash.workflow.engine.scheduler.wiring import load_backend_wiring_ir

    if max_parallel_ops < 1:
        raise ValueError(f"max_parallel_ops must be at least 1, got {max_parallel_ops}")
    ids = [TargetId.coupling(control, target).id for control, target in pairs]
    if not ids:
        return []
    qubits = {qid for pair in pairs for qid in pair}
    plan = resolve_two_qubit_scheduler_plugin(backend_name).plan(
        TwoQubitScheduleInput(
            chip_id=chip_id,
            pairs=tuple(ids),
            wiring=load_backend_wiring_ir(chip_id, backend_name=backend_name),
            qid_to_mux={
                qid: mux for qid in qubits if (mux := mux_mapping.find_mux(qid)) is not None
            },
            standalone_qids=frozenset(qid for qid in qubits if mux_mapping.is_standalone(qid)),
        )
    )
    groups: PairGroups = []
    for round_ in plan.rounds:
        directed = [coupling_pair(pair) for pair in round_]
        for start in range(0, len(directed), max_parallel_ops):
            groups.append(directed[start : start + max_parallel_ops])
    return groups
