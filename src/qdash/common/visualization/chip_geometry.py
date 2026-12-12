"""Chip grid geometry for placing per-qubit values on a 2-D layout.

Rendering libraries stay out of this module; the API's metrics report builds
its Plotly heatmaps from these helpers in ``qdash.api.lib.metrics_pdf.charts``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from qdash.common.config.topology import TopologyDefinition


@dataclass
class ChipGeometry:
    """Grid geometry describing qubit positions on a chip.

    ``mux_size`` only places qubits that have no explicit position (chips
    without a topology), using the legacy 2x2 MUX block layout.
    """

    n_qubits: int
    grid_size: int
    mux_size: int = 2
    qubit_positions: dict[int, tuple[int, int]] = field(default_factory=dict)


def chip_geometry_from_topology(topology: TopologyDefinition) -> ChipGeometry:
    """Build ``ChipGeometry`` from a loaded topology definition."""
    positions = {qid: (pos.row, pos.col) for qid, pos in topology.qubits.items()}
    return ChipGeometry(
        n_qubits=topology.num_qubits,
        grid_size=topology.grid_size,
        qubit_positions=positions,
    )


def build_chip_geometry(n_qubits: int, grid_size: int, mux_size: int = 2) -> ChipGeometry:
    """Build ``ChipGeometry`` without an explicit topology."""
    return ChipGeometry(n_qubits=n_qubits, grid_size=grid_size, mux_size=mux_size)


def get_qubit_position(geometry: ChipGeometry, qid: int) -> tuple[int, int]:
    """Return ``(row, col)`` for *qid* using explicit positions or MUX calculation."""
    if qid in geometry.qubit_positions:
        return geometry.qubit_positions[qid]

    qubits_per_mux = geometry.mux_size * geometry.mux_size
    muxes_per_row = geometry.grid_size // geometry.mux_size

    mux_index = qid // qubits_per_mux
    mux_row = mux_index // muxes_per_row
    mux_col = mux_index % muxes_per_row

    local_index = qid % qubits_per_mux
    local_row = local_index // geometry.mux_size
    local_col = local_index % geometry.mux_size

    return mux_row * geometry.mux_size + local_row, mux_col * geometry.mux_size + local_col


def create_data_matrix(
    geometry: ChipGeometry,
    values: list[Any],
    default: Any = math.nan,
) -> list[list[Any]]:
    """Map a per-qubit value list onto a 2-D grid matrix."""
    matrix = [[default] * geometry.grid_size for _ in range(geometry.grid_size)]
    for qid, value in enumerate(values):
        if qid >= geometry.n_qubits:
            break
        row, col = get_qubit_position(geometry, qid)
        if 0 <= row < geometry.grid_size and 0 <= col < geometry.grid_size:
            matrix[row][col] = value
    return matrix
