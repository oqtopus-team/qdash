"""Tests for qdash.common.visualization.chip_geometry module."""

from __future__ import annotations

import math

from qdash.common.visualization.chip_geometry import (
    ChipGeometry,
    build_chip_geometry,
    create_data_matrix,
    get_qubit_position,
)


class TestChipGeometry:
    """Tests for ChipGeometry dataclass."""

    def test_default_mux_size(self):
        geo = ChipGeometry(n_qubits=4, grid_size=2)
        assert geo.mux_size == 2
        assert geo.qubit_positions == {}

    def test_custom_positions(self):
        positions = {0: (0, 0), 1: (0, 1)}
        geo = ChipGeometry(n_qubits=2, grid_size=2, qubit_positions=positions)
        assert geo.qubit_positions == positions


class TestBuildChipGeometry:
    """Tests for build_chip_geometry."""

    def test_basic_build(self):
        geo = build_chip_geometry(16, 4)
        assert geo.n_qubits == 16
        assert geo.grid_size == 4
        assert geo.mux_size == 2

    def test_custom_mux_size(self):
        geo = build_chip_geometry(64, 8, mux_size=4)
        assert geo.mux_size == 4


class TestGetQubitPosition:
    """Tests for get_qubit_position with explicit positions and MUX calculation."""

    def test_explicit_position_lookup(self):
        geo = ChipGeometry(
            n_qubits=4,
            grid_size=4,
            qubit_positions={0: (3, 1), 1: (0, 2)},
        )
        assert get_qubit_position(geo, 0) == (3, 1)
        assert get_qubit_position(geo, 1) == (0, 2)

    def test_mux_calculation_2x2(self):
        """4 qubits on a 2x2 grid, mux_size=2."""
        geo = ChipGeometry(n_qubits=4, grid_size=2, mux_size=2)
        # MUX index 0, local positions within the 2x2 MUX
        assert get_qubit_position(geo, 0) == (0, 0)
        assert get_qubit_position(geo, 1) == (0, 1)
        assert get_qubit_position(geo, 2) == (1, 0)
        assert get_qubit_position(geo, 3) == (1, 1)

    def test_mux_calculation_4x4_grid(self):
        """16 qubits on a 4x4 grid with mux_size=2."""
        geo = ChipGeometry(n_qubits=16, grid_size=4, mux_size=2)
        # First MUX (top-left): qubits 0-3
        assert get_qubit_position(geo, 0) == (0, 0)
        assert get_qubit_position(geo, 3) == (1, 1)
        # Second MUX (top-right): qubits 4-7
        assert get_qubit_position(geo, 4) == (0, 2)
        # Third MUX (bottom-left): qubits 8-11
        assert get_qubit_position(geo, 8) == (2, 0)

    def test_explicit_position_overrides_mux(self):
        """Explicit positions should override MUX calculation."""
        geo = ChipGeometry(
            n_qubits=4,
            grid_size=2,
            mux_size=2,
            qubit_positions={0: (1, 1)},  # override default (0,0)
        )
        assert get_qubit_position(geo, 0) == (1, 1)
        # qid=1 has no explicit position, falls back to MUX
        assert get_qubit_position(geo, 1) == (0, 1)


class TestCreateDataMatrix:
    """Tests for create_data_matrix."""

    def test_basic_matrix(self):
        geo = ChipGeometry(n_qubits=4, grid_size=2, mux_size=2)
        values = [10, 20, 30, 40]
        matrix = create_data_matrix(geo, values)
        assert matrix == [[10, 20], [30, 40]]

    def test_default_fill_value(self):
        """Unfilled cells should use the default value (NaN)."""
        geo = ChipGeometry(n_qubits=2, grid_size=2, mux_size=2)
        values = [10, 20]
        matrix = create_data_matrix(geo, values)
        assert matrix[0][0] == 10
        assert matrix[0][1] == 20
        assert math.isnan(matrix[1][0])
        assert math.isnan(matrix[1][1])

    def test_custom_default(self):
        geo = ChipGeometry(n_qubits=2, grid_size=2, mux_size=2)
        matrix = create_data_matrix(geo, [1, 2], default="N/A")
        assert matrix[1][0] == "N/A"

    def test_excess_values_ignored(self):
        """Values beyond n_qubits should be ignored."""
        geo = ChipGeometry(n_qubits=2, grid_size=2, mux_size=2)
        values = [10, 20, 99, 99]  # more values than qubits
        matrix = create_data_matrix(geo, values)
        assert matrix[0][0] == 10
        assert matrix[0][1] == 20

    def test_out_of_bounds_positions_skipped(self):
        """Qubit positions outside the grid should not cause errors."""
        geo = ChipGeometry(
            n_qubits=2,
            grid_size=2,
            qubit_positions={0: (0, 0), 1: (5, 5)},  # out of bounds
        )
        matrix = create_data_matrix(geo, [10, 20])
        assert matrix[0][0] == 10
        # (5,5) is out of 2x2 grid, value should not be placed
