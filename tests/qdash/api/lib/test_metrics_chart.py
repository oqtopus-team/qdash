"""Tests for the qubit heatmap builders in qdash.api.lib.metrics_pdf.charts."""

from __future__ import annotations

import math
from unittest.mock import MagicMock

from qdash.api.lib.metrics_pdf.charts import _format_qubit_text, create_qubit_heatmap
from qdash.common.visualization.chip_geometry import ChipGeometry


class TestFormatQubitText:
    """Tests for _format_qubit_text helper."""

    def test_fidelity_format(self):
        result = _format_qubit_text(0, 99.5, "X90 Gate Fidelity", "%")
        assert "99.50%" in result
        assert "Q000" in result

    def test_ghz_format(self):
        result = _format_qubit_text(5, 5.123456, "Qubit Frequency", "GHz")
        assert "5.123" in result
        assert "GHz" in result
        assert "Q005" in result

    def test_us_format(self):
        result = _format_qubit_text(10, 45.67, "T1", "\u00b5s")
        assert "45.67" in result
        assert "\u00b5s" in result

    def test_ns_format(self):
        result = _format_qubit_text(1, 123.456, "Gate Time", "ns")
        assert "123.46" in result
        assert "ns" in result

    def test_default_format(self):
        result = _format_qubit_text(0, 1.23456, "Custom Metric", "arb")
        assert "1.235" in result
        assert "arb" in result


class TestCreateQubitHeatmap:
    """Tests for create_qubit_heatmap."""

    def _make_metric_value(self, value):
        mv = MagicMock()
        mv.value = value
        return mv

    def test_basic_heatmap(self):
        geo = ChipGeometry(n_qubits=4, grid_size=2, mux_size=2)
        data = {
            "0": self._make_metric_value(10.0),
            "1": self._make_metric_value(20.0),
            "2": self._make_metric_value(30.0),
            "3": self._make_metric_value(40.0),
        }
        fig = create_qubit_heatmap(data, geo, 1.0, "Test", "arb")
        fig_dict = fig.to_dict()
        assert len(fig_dict["data"]) == 1
        assert fig_dict["data"][0]["type"] == "heatmap"

    def test_missing_data_produces_nan(self):
        """Qubits without data should have NaN values in the z matrix."""
        geo = ChipGeometry(n_qubits=4, grid_size=2, mux_size=2)
        data = {"0": self._make_metric_value(10.0)}  # only Q0
        fig = create_qubit_heatmap(data, geo, 1.0, "Test", "arb")
        z = fig.to_dict()["data"][0]["z"]
        # Q0=(0,0) should be 10.0, others should be NaN
        assert z[0][0] == 10.0
        assert math.isnan(z[0][1])

    def test_none_value_treated_as_missing(self):
        geo = ChipGeometry(n_qubits=2, grid_size=2, mux_size=2)
        data = {
            "0": self._make_metric_value(5.0),
            "1": self._make_metric_value(None),
        }
        fig = create_qubit_heatmap(data, geo, 1.0, "Test", "arb")
        z = fig.to_dict()["data"][0]["z"]
        assert z[0][0] == 5.0
        assert math.isnan(z[0][1])

    def test_metric_scale_applied(self):
        geo = ChipGeometry(n_qubits=1, grid_size=1, mux_size=1)
        data = {"0": self._make_metric_value(5.0)}
        fig = create_qubit_heatmap(data, geo, 1e6, "Frequency", "MHz")
        z = fig.to_dict()["data"][0]["z"]
        assert z[0][0] == 5.0e6

    def test_compact_mode_uses_smaller_sizing(self):
        geo = ChipGeometry(n_qubits=4, grid_size=2, mux_size=2)
        data = {"0": self._make_metric_value(1.0)}
        fig = create_qubit_heatmap(data, geo, 1.0, "Test", "arb", compact=True)
        layout = fig.to_dict()["layout"]
        # Compact mode should have a title and showscale=True
        assert layout["title"]["text"] == "Test"
        assert fig.to_dict()["data"][0]["showscale"] is True

    def test_default_mode_no_title(self):
        geo = ChipGeometry(n_qubits=4, grid_size=2, mux_size=2)
        data = {"0": self._make_metric_value(1.0)}
        fig = create_qubit_heatmap(data, geo, 1.0, "Test", "arb", compact=False)
        layout = fig.to_dict()["layout"]
        # Plotly stores title=None as {} or omits text
        title = layout.get("title")
        assert title is None or title == {} or title.get("text") is None

    def test_empty_metric_data(self):
        """All qubits missing data should produce all-NaN matrix."""
        geo = ChipGeometry(n_qubits=4, grid_size=2, mux_size=2)
        fig = create_qubit_heatmap({}, geo, 1.0, "Test", "arb")
        z = fig.to_dict()["data"][0]["z"]
        for row in z:
            for val in row:
                assert math.isnan(val)
