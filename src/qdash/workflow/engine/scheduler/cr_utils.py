"""Utility functions for CR gate scheduling.

Pure functions extracted from CRScheduler for reuse by plugins and other modules.
These handle coordinate conversion, frequency extraction, MUX mapping, conflict
detection, and parallel grouping.
"""

from __future__ import annotations

import itertools
import logging
from collections import defaultdict
from typing import TYPE_CHECKING, Any

import networkx as nx

from qdash.common.manual_rounds import mux_conflicts
from qdash.common.mux_mapping import MuxMapping

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash.common.config.topology import QubitPosition
    from qdash.plugin_sdk import WiringIR
    from qdash.repository.types import CalibrationEntity

logger = logging.getLogger(__name__)


def extract_qubit_frequency(qubits: Mapping[str, CalibrationEntity]) -> dict[str, float]:
    """Extract qubit frequencies from qubit models.

    Works with both QubitModel (embedded) and QubitDocument (individual collection).
    Both have .data attribute with calibration data.
    """
    return {
        qid: qubit.data["qubit_frequency"]["value"]
        for qid, qubit in qubits.items()
        if qubit.data and "qubit_frequency" in qubit.data
    }


def qid_to_coords(qid: int, grid_size: int) -> tuple[int, int]:
    """Convert qubit ID to (row, col) coordinates in the square lattice.

    Args:
        qid: Qubit ID (0-indexed)
        grid_size: Grid dimension (8 for 64-qubit, 12 for 144-qubit)

    Returns:
        (row, col) tuple representing position in the grid

    Example:
        For 64-qubit chip (8x8 grid):
        - qid=0 -> (0, 0) [MUX 0, position TL]
        - qid=1 -> (0, 1) [MUX 0, position TR]
        - qid=2 -> (1, 0) [MUX 0, position BL]
        - qid=16 -> (2, 0) [MUX 4, position TL]
    """
    # Which MUX does this qubit belong to?
    mux_id = qid // 4

    # Position within the MUX (0=TL, 1=TR, 2=BL, 3=BR)
    pos_in_mux = qid % 4

    # MUX grid dimension (N/2 x N/2)
    mux_grid_size = grid_size // 2

    # MUX position in MUX grid
    mux_row = mux_id // mux_grid_size
    mux_col = mux_id % mux_grid_size

    # Position within MUX (2x2 sub-grid)
    local_row = pos_in_mux // 2  # 0 (top) or 1 (bottom)
    local_col = pos_in_mux % 2  # 0 (left) or 1 (right)

    # Combine to get global position
    row = mux_row * 2 + local_row
    col = mux_col * 2 + local_col

    return (row, col)


def infer_direction_from_design(
    qid1: str,
    qid2: str,
    grid_size: int = 8,
    qubit_positions: Mapping[int, QubitPosition] | None = None,
) -> bool:
    """Infer CR gate direction from design-based frequency pattern.

    The chip follows a checkerboard frequency pattern where frequency is determined by
    coordinate parity. This allows inferring CR direction without actual frequency measurements.

    Design pattern (from docs/architecture/square-lattice-topology.md):
    - Low frequency (~8000 MHz): (row + col) % 2 == 0
    - High frequency (~9000 MHz): (row + col) % 2 == 1

    CR gate constraint: f_control < f_target

    Args:
        qid1: First qubit ID
        qid2: Second qubit ID
        grid_size: Grid dimension (8 for 64-qubit, 12 for 144-qubit, default: 8)
        qubit_positions: Qubit coordinates from the chip topology. When both qubits
            have one, their parity comes from it; otherwise the legacy
            :func:`qid_to_coords` layout is assumed.

    Returns:
        True if qid1 should be control (qid1 has lower frequency by design),
        False otherwise

    Example:
        For 64-qubit chip:
        - qid1=0 -> (0,0) -> sum=0 (even) -> low freq
        - qid2=1 -> (0,1) -> sum=1 (odd) -> high freq
        - Result: True (0 is control, 1 is target)
    """
    q1, q2 = int(qid1), int(qid2)
    if qubit_positions is not None and q1 in qubit_positions and q2 in qubit_positions:
        r1, c1 = qubit_positions[q1].row, qubit_positions[q1].col
        r2, c2 = qubit_positions[q2].row, qubit_positions[q2].col
    else:
        r1, c1 = qid_to_coords(q1, grid_size)
        r2, c2 = qid_to_coords(q2, grid_size)

    # Checkerboard pattern: (row + col) % 2 determines frequency group
    # Even sum -> low frequency, Odd sum -> high frequency
    parity1 = (r1 + c1) % 2
    parity2 = (r2 + c2) % 2

    # CR constraint: control has lower frequency
    # parity=0 -> low freq, parity=1 -> high freq
    return parity1 < parity2


def build_mux_conflict_map(yaml_mux_list: list[dict[str, Any]]) -> dict[int, set[int]]:
    """Build conflict map for MUX resources.

    MUXes conflict if they share the same readout or control module.
    """
    # One copy of the model, shared with the manual-round checks.
    return mux_conflicts(yaml_mux_list)


def build_qubit_conflict_map(
    wiring_ir: WiringIR, qid_to_mux: Mapping[str, int]
) -> dict[str, set[str]]:
    """Qubit ID -> other qubits whose effective ``WiringIR`` resources overlap it.

    A qubit's effective claim is its own resources plus those of its MUX in
    ``qid_to_mux``, so a resource one MUX shares with a qubit of another MUX
    makes them conflict. Covers the qubits of ``qid_to_mux`` and those the IR
    lists; qubits that conflict with none have no entry.
    """
    qids = [*qid_to_mux, *(qid for qid in wiring_ir.qubit_resources if qid not in qid_to_mux)]
    conflicts = wiring_ir.qubit_conflict_map(qids, qid_to_mux)
    return {qid: others for qid, others in conflicts.items() if others}


def build_qubit_to_mux_map(
    yaml_mux_list: list[dict[str, Any]], mux_mapping: MuxMapping | None = None
) -> dict[str, int]:
    """Build mapping from qubit ID to MUX ID for the wired MUXes.

    Membership comes from ``mux_mapping`` (the chip topology) and is joined to
    the wiring rows by MUX ID. Without a mapping the legacy convention applies:
    MUX_N controls qubits [4N, 4N+1, 4N+2, 4N+3].

    Raises:
        MuxMappingError: If a member slot has no control port in the wiring
    """
    mapping = mux_mapping if mux_mapping is not None else MuxMapping.legacy()
    mapping.check_wiring(yaml_mux_list)
    return mapping.qid_to_mux(
        entry["mux"] for entry in yaml_mux_list if mapping.has_mux(entry["mux"])
    )


def group_cr_pairs_by_conflict(
    cr_pairs: list[str],
    qid_to_mux: dict[str, int],
    mux_conflict_map: dict[int, set[int]],
    max_parallel_ops: int | None = None,
    coloring_strategy: str = "largest_first",
    qubit_conflict_map: Mapping[str, set[str]] | None = None,
) -> list[list[str]]:
    """Group CR pairs into parallel execution steps using greedy graph coloring.

    Args:
        cr_pairs: List of CR pair strings (e.g., ["0-1", "2-3"])
        qid_to_mux: Mapping from qubit ID to MUX ID
        mux_conflict_map: MUX conflict relationships
        max_parallel_ops: Maximum parallel operations per group
        coloring_strategy: NetworkX graph coloring strategy. Options:
            - "largest_first": Largest degree first (default, good general performance)
            - "smallest_last": Smallest degree last (often better quality)
            - "random_sequential": Random order (non-deterministic)
            - "connected_sequential_bfs": BFS ordering
            - "connected_sequential_dfs": DFS ordering
            - "saturation_largest_first": DSATUR algorithm (often optimal)
        qubit_conflict_map: Qubit ID -> other qubits it shares a hardware
            resource with, such as a backend ``WiringIR`` declares per qubit.
            Two pairs with conflicting qubits never share a group.

    Returns:
        List of groups where each group contains CR pairs that can run in parallel
    """
    # Build conflict graph
    conflict_graph = nx.Graph()
    conflict_graph.add_nodes_from(cr_pairs)
    qubit_conflicts = qubit_conflict_map or {}

    for pair_a, pair_b in itertools.combinations(cr_pairs, 2):
        q1a, q2a = pair_a.split("-")
        q1b, q2b = pair_b.split("-")

        # Conflict 1: Shared qubits
        if {q1a, q2a} & {q1b, q2b}:
            conflict_graph.add_edge(pair_a, pair_b)
            continue

        mux_a1, mux_a2 = qid_to_mux.get(q1a), qid_to_mux.get(q2a)
        mux_b1, mux_b2 = qid_to_mux.get(q1b), qid_to_mux.get(q2b)

        # Conflict 2: A qubit without a MUX (standalone, or not wired) has no
        # known hardware resources, so its pair never shares a step.
        if mux_a1 is None or mux_a2 is None or mux_b1 is None or mux_b2 is None:
            conflict_graph.add_edge(pair_a, pair_b)
            continue

        # Conflict 3: Same MUX usage
        if mux_a1 in (mux_b1, mux_b2) or mux_a2 in (mux_b1, mux_b2):
            conflict_graph.add_edge(pair_a, pair_b)
            continue

        # Conflict 4: MUX resource conflicts
        conflict_muxes = mux_conflict_map.get(mux_a1, set()) | mux_conflict_map.get(mux_a2, set())
        if mux_b1 in conflict_muxes or mux_b2 in conflict_muxes:
            conflict_graph.add_edge(pair_a, pair_b)
            continue

        # Conflict 5: Per-qubit resource conflicts
        conflict_qids = qubit_conflicts.get(q1a, set()) | qubit_conflicts.get(q2a, set())
        if q1b in conflict_qids or q2b in conflict_qids:
            conflict_graph.add_edge(pair_a, pair_b)

    # Greedy graph coloring
    coloring = nx.coloring.greedy_color(conflict_graph, strategy=coloring_strategy)

    # Group pairs by color
    color_groups: dict[int, list[str]] = defaultdict(list)
    for pair, color in coloring.items():
        color_groups[color].append(pair)

    # Convert to sorted list of groups
    groups = [color_groups[c] for c in sorted(color_groups)]

    # Optionally split groups that exceed max parallel operations limit
    if max_parallel_ops is not None:
        split_groups = []
        for group in groups:
            for i in range(0, len(group), max_parallel_ops):
                chunk = group[i : i + max_parallel_ops]
                split_groups.append(chunk)
        return split_groups

    return groups


def split_fast_slow_pairs(
    cr_pairs: list[str], qid_to_mux: dict[str, int]
) -> tuple[list[str], list[str]]:
    """Separate CR pairs into fast (intra-MUX) and slow (inter-MUX) categories.

    A pair is intra-MUX only when both qubits are in the same known MUX. Two
    qubits without a MUX (standalone or not wired) are not "the same MUX", so
    such pairs are slow.
    """

    def intra_mux(pair: str) -> bool:
        control, target = pair.split("-")
        mux_id = qid_to_mux.get(control)
        return mux_id is not None and mux_id == qid_to_mux.get(target)

    fast_pairs = [p for p in cr_pairs if intra_mux(p)]
    slow_pairs = [p for p in cr_pairs if not intra_mux(p)]
    return fast_pairs, slow_pairs


def convert_to_parallel_groups(grouped: list[list[str]]) -> list[list[tuple[str, str]]]:
    """Convert grouped CR pairs to parallel_groups format."""
    return [[(pair.split("-")[0], pair.split("-")[1]) for pair in group] for group in grouped]
