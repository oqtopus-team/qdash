"""Which couplings a two-qubit step runs, and which of them run together.

The couplings come from the backend's two-qubit :class:`~qdash.plugin_sdk.TargetPlanner`, as
the scheduler plans a step (``qubex-cr`` for Qubex: each coupling oriented from the lower
to the higher frequency, ``inverse`` the other way, filtered by fidelity); a backend without
one runs the chip's couplings among the candidate qubits. The rounds come from a conflict
coloring of the couplings (:func:`conflict_rounds`): couplings that share a qubit, a MUX or a
wiring resource never run together, and each round holds at most ``max_parallel_ops``
couplings.

The scheduler plans its two-qubit steps with the same planners; the step runtime uses
these helpers where the scheduler does not schedule a step itself (a ``GenerateCRSchedule`` barrier)
and to resolve a run's coupling targets before it starts.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from qdash.common.config.plugins import get_default_backend
from qdash.plugin_sdk import TargetPlan, TargetPlanRequest, TopologyView, WiringIR
from qdash.repository.calibration_state import CalibrationTarget
from qdash.workflow.core import TargetId

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from qdash.common.config.topology import TopologyDefinition
    from qdash.common.mux_mapping import MuxMapping
    from qdash.repository.calibration_state import RevisionedCalibrationStateStore

__all__ = [
    "PairGroups",
    "calibration_state",
    "calibration_state_from_store",
    "chip_couplings",
    "chip_topology",
    "conflict_rounds",
    "coupling_pair",
    "group_pairs",
    "plan_pairs",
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


def calibration_state_from_store(
    store: RevisionedCalibrationStateStore,
    *,
    project_id: str,
    chip_id: str,
    targets: Iterable[str],
) -> dict[str, dict[str, Any]]:
    """The stored parameters of each of ``targets`` (qubits, or couplings such as ``"0-1"``),
    as a planner reads them (``{name: {"value": ..., "unit": ...}}``); a target with no
    record has none."""
    state: dict[str, dict[str, Any]] = {}
    for target in targets:
        kind = "coupling" if TargetId(target).kind == "coupling" else "qubit"
        stored = store.read_parameters(CalibrationTarget(project_id, chip_id, target, kind))
        if stored is not None and len(stored) > 0:
            state[target] = {name: dict(value) for name, value in stored.items()}
    return state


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
    from qdash.workflow.planning.graph import resolve_step_planner, run_target_planner

    found = topology if topology is not None else chip_topology(project_id, chip_id)
    planner = resolve_step_planner(
        "two_qubit", None, backend=get_default_backend() if backend_name is None else backend_name
    )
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
        qid_to_mux=mux_mapping.muxes_of(found.qubits),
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
    """``pairs`` in rounds that share no qubit, MUX or wiring resource, each cut to at
    most ``max_parallel_ops`` (see :func:`conflict_rounds`).

    Raises:
        ValueError: ``max_parallel_ops`` is below 1.
    """
    from qdash.workflow.planning.wiring import load_backend_wiring_ir

    if max_parallel_ops < 1:
        raise ValueError(f"max_parallel_ops must be at least 1, got {max_parallel_ops}")
    if not pairs:
        return []
    qubits = {qid for pair in pairs for qid in pair}
    rounds = conflict_rounds(
        [TargetId.coupling(control, target).id for control, target in pairs],
        wiring=load_backend_wiring_ir(chip_id, backend_name=backend_name),
        qid_to_mux=mux_mapping.muxes_of(qubits),
        standalone_qids=frozenset(qid for qid in qubits if mux_mapping.is_standalone(qid)),
    )
    groups: PairGroups = []
    for round_ in rounds:
        directed = [coupling_pair(pair) for pair in round_]
        for start in range(0, len(directed), max_parallel_ops):
            groups.append(directed[start : start + max_parallel_ops])
    return groups


# Claim names that keep two couplings of one MUX, or on one qubit, apart; apart from any
# resource name a backend chooses.
_MUX_CLAIM = "qdash.pairs/mux:"
_QUBIT_CLAIM = "qdash.pairs/qubit:"


def _qubit_claims(
    qid: str, qid_to_mux: Mapping[str, int], wiring: WiringIR | None
) -> frozenset[str]:
    """The claims of qubit ``qid``: its wiring resources and its MUX's, and its MUX."""
    mux_id = qid_to_mux.get(qid)
    claims = wiring.resources_for_qubit(qid, mux_id) if wiring is not None else frozenset[str]()
    return claims if mux_id is None else claims | {f"{_MUX_CLAIM}{mux_id}"}


def _color(nodes: list[str], adjacency: Mapping[str, set[str]]) -> list[tuple[str, ...]]:
    """Color classes of a DSatur coloring, as rounds ordered by their first target.

    Ties are broken by degree and then by position in ``nodes``, so the same request always
    yields the same rounds.
    """
    position = {node: index for index, node in enumerate(nodes)}
    colors: dict[str, int] = {}
    neighbor_colors: dict[str, set[int]] = {node: set() for node in nodes}
    while len(colors) < len(nodes):
        node = min(
            (n for n in nodes if n not in colors),
            key=lambda n: (-len(neighbor_colors[n]), -len(adjacency[n]), position[n]),
        )
        color = next(c for c in range(len(nodes)) if c not in neighbor_colors[node])
        colors[node] = color
        for neighbor in adjacency[node]:
            neighbor_colors[neighbor].add(color)
    # Insertion order puts each round where its first target sits in ``nodes``.
    rounds: dict[int, list[str]] = {}
    for node in nodes:
        rounds.setdefault(colors[node], []).append(node)
    return [tuple(round_) for round_ in rounds.values()]


def conflict_rounds(
    couplings: Sequence[str],
    *,
    wiring: WiringIR | None,
    qid_to_mux: Mapping[str, int],
    standalone_qids: frozenset[str],
) -> list[tuple[str, ...]]:
    """``couplings`` in rounds no two of whose couplings share a claim, in order.

    Each coupling claims both of its qubits, their MUXes and, with a ``WiringIR``, their
    effective resources; couplings with a common claim run in different rounds. A coupling
    that touches a standalone qubit runs alone, after every other round. Repeats are kept
    once.
    """
    ordered = list(dict.fromkeys(couplings))
    qubits = {pair: coupling_pair(pair) for pair in ordered}
    isolated = [pair for pair in ordered if not standalone_qids.isdisjoint(qubits[pair])]
    claims = {
        pair: frozenset().union(
            *(
                _qubit_claims(qid, qid_to_mux, wiring) | {f"{_QUBIT_CLAIM}{qid}"}
                for qid in qubits[pair]
            )
        )
        for pair in ordered
        if pair not in isolated
    }
    nodes = list(claims)
    adjacency = WiringIR(qubit_resources=claims).qubit_conflict_map(nodes)
    return [*_color(nodes, adjacency), *((pair,) for pair in isolated)]
