"""Tests for coarse qubit frequency window estimation."""

from __future__ import annotations

import numpy as np
import plotly.graph_objects as go
import pytest

from qdash_qubex.analysis.spectroscopy import (
    DEFAULT_MAX_ACTIVE_FRACTION,
    DEFAULT_MIN_WINDOW_GHZ,
    create_qubit_frequency_window_figure,
    estimate_qubit_frequency_window,
)

FREQUENCIES = np.arange(6.5, 9.75, 0.01)
POWERS = np.array([-25.0, -15.0, -5.0])


def _noise(seed: int, sigma: float = 0.02) -> np.ndarray:
    return np.random.default_rng(seed).normal(0.0, sigma, FREQUENCIES.size)


def _lorentzian(center: float, height: float, width: float) -> np.ndarray:
    return height / (1.0 + ((FREQUENCIES - center) / width) ** 2)


def test_prefers_lowest_responsive_power_and_enforces_min_window() -> None:
    # -25 dB is pure noise; -15 dB has a crisp f01 peak at 7.85 GHz;
    # -5 dB is heavily power-broadened. The estimator must select -15 dB.
    rows = np.vstack(
        [
            _noise(1),
            _noise(2) + _lorentzian(7.85, 1.4, 0.03),
            _noise(3) + _lorentzian(7.85, 2.8, 0.40),
        ]
    )

    result = estimate_qubit_frequency_window(
        FREQUENCIES, POWERS, rows, margin_ghz=0.25, min_window_ghz=0.6
    )

    assert result.succeeded
    assert result.selected_power == pytest.approx(-15.0)
    assert result.center_frequency == pytest.approx(7.85, abs=0.02)
    assert result.window_min is not None and result.window_max is not None
    assert result.window_max - result.window_min >= 0.6 - 1e-6
    assert result.window_min < 7.85 < result.window_max
    assert result.window_max - result.window_min < 1.0


def test_default_min_window_keeps_background_around_f01_and_f02_half() -> None:
    rows = np.vstack(
        [
            _noise(13),
            _noise(14) + _lorentzian(7.85, 1.4, 0.03),
            _noise(15) + _lorentzian(7.85, 2.8, 0.40),
        ]
    )

    result = estimate_qubit_frequency_window(FREQUENCIES, POWERS, rows, margin_ghz=0.0)

    assert pytest.approx(1.2) == DEFAULT_MIN_WINDOW_GHZ
    assert result.window_min is not None and result.window_max is not None
    assert result.window_max - result.window_min == pytest.approx(DEFAULT_MIN_WINDOW_GHZ, abs=1e-6)
    assert result.window_min < 7.85 < result.window_max


def test_dominant_cluster_ignores_distant_weaker_crosstalk() -> None:
    # Real f01 peak at 7.90 GHz plus a weaker narrow crosstalk dip at 8.95 GHz.
    row_mid = _noise(4) - _lorentzian(7.90, 2.0, 0.04) - _lorentzian(8.95, 0.35, 0.015)
    rows = np.vstack([_noise(5), row_mid, _noise(6) - _lorentzian(7.90, 2.8, 0.30)])

    result = estimate_qubit_frequency_window(
        FREQUENCIES, POWERS, rows, margin_ghz=0.25, min_window_ghz=0.6
    )

    assert result.succeeded
    assert result.center_frequency == pytest.approx(7.90, abs=0.02)
    assert result.window_max is not None
    assert result.window_max < 8.5


def test_clamps_window_to_swept_band_while_preserving_width() -> None:
    rows = np.vstack(
        [
            _noise(7) + _lorentzian(6.55, 1.5, 0.03),
            _noise(8) + _lorentzian(6.55, 2.5, 0.20),
        ]
    )

    result = estimate_qubit_frequency_window(
        FREQUENCIES, np.array([-20.0, -10.0]), rows, margin_ghz=0.25, min_window_ghz=0.6
    )

    assert result.succeeded
    assert result.window_min is not None and result.window_max is not None
    assert result.window_min == pytest.approx(float(FREQUENCIES.min()), abs=1e-6)
    assert result.window_max - result.window_min >= 0.6 - 1e-6
    assert result.window_max < 7.3


def test_all_noise_rows_report_failure() -> None:
    rows = np.vstack([_noise(10), _noise(11), _noise(12)])

    result = estimate_qubit_frequency_window(FREQUENCIES, POWERS, rows)

    assert not result.succeeded
    assert result.window_min is None
    assert result.window_max is None
    assert result.selected_power is None
    assert "min_response_score" in result.reason


def test_window_figure_draws_all_power_rows_and_shades_selected_window() -> None:
    rows = np.vstack(
        [
            _noise(20),
            _noise(21) + _lorentzian(8.10, 1.6, 0.04),
            _noise(22) + _lorentzian(8.10, 2.8, 0.30),
        ]
    )
    result = estimate_qubit_frequency_window(FREQUENCIES, POWERS, rows)

    figure = create_qubit_frequency_window_figure(FREQUENCIES, POWERS, rows, result, "Q32")

    assert isinstance(figure, go.Figure)
    assert len(figure.data) == 3
    assert [trace.line.color for trace in figure.data] == ["#9e9e9e", "#0C5DA5", "#9e9e9e"]
    assert all(trace.fill == "tozeroy" for trace in figure.data)
    # 3 vrects + 3 vlines across the 3 power subplots
    assert len(figure.layout.shapes) == 6


def test_unordered_frequencies_are_sorted_before_despike_and_clustering() -> None:
    freqs = np.array([7.03, 7.00, 7.01, 7.04, 7.06, 7.07, 7.05, 7.08, 7.02])
    phases = np.array([[1.0, 0.0, 0.0, 2.0, 0.0, 0.0, 1.0, 0.0, 0.0]])

    # Nine points leave a third active, so the localization check is off here.
    result = estimate_qubit_frequency_window(
        freqs,
        np.array([-15.0]),
        phases,
        margin_ghz=0.01,
        min_window_ghz=0.04,
        max_active_fraction=None,
    )

    assert result.succeeded
    assert result.center_frequency is not None
    assert 7.03 <= result.center_frequency <= 7.05
    assert result.window_min is not None and result.window_max is not None
    assert result.window_min <= 7.03 and result.window_max >= 7.05


def _broadband(low: float, high: float, height: float) -> np.ndarray:
    """A flat phase offset over ``[low, high]`` GHz, like a broadband drift."""
    return np.where((low <= FREQUENCIES) & (high >= FREQUENCIES), height, 0.0)


class TestMaxActiveFraction:
    def test_a_broadband_row_is_skipped_for_a_localized_higher_power_line(self) -> None:
        # -15 dB drifts over 1.1 GHz (about a third of the band); -5 dB shows the
        # real line at 9.2 GHz, outside the drift.
        rows = np.vstack(
            [
                _noise(21),
                _noise(22) + _broadband(7.0, 8.1, 1.2),
                _noise(23) + _lorentzian(9.2, 1.6, 0.03),
            ]
        )

        result = estimate_qubit_frequency_window(FREQUENCIES, POWERS, rows)

        assert result.succeeded
        assert result.selected_power == pytest.approx(-5.0)
        assert result.center_frequency == pytest.approx(9.2, abs=0.02)
        assert result.row_scores[-15.0] > result.row_scores[-5.0]

    def test_all_responding_rows_broadband_report_failure_with_reason(self) -> None:
        rows = np.vstack(
            [
                _noise(24),
                _noise(25) + _broadband(7.0, 8.1, 1.2),
                _noise(26) + _broadband(6.8, 8.4, 1.6),
            ]
        )

        result = estimate_qubit_frequency_window(FREQUENCIES, POWERS, rows)

        assert not result.succeeded
        assert result.window_min is None
        assert result.window_max is None
        assert result.center_frequency is None
        assert result.selected_power is None
        assert result.selected_score == pytest.approx(max(result.row_scores.values()))
        assert set(result.row_scores) == {-25.0, -15.0, -5.0}
        assert "too diffuse" in result.reason
        assert "max_active_fraction=0.25" in result.reason
        assert "-15, -5 dB" in result.reason

    def test_a_localized_line_is_unchanged_by_the_check(self) -> None:
        rows = np.vstack(
            [
                _noise(27),
                _noise(28) + _lorentzian(7.85, 1.4, 0.03),
                _noise(29) + _lorentzian(7.85, 2.8, 0.40),
            ]
        )

        gated = estimate_qubit_frequency_window(FREQUENCIES, POWERS, rows)
        ungated = estimate_qubit_frequency_window(
            FREQUENCIES, POWERS, rows, max_active_fraction=None
        )

        assert gated == ungated
        assert gated.selected_power == pytest.approx(-15.0)

    def test_none_disables_the_check(self) -> None:
        rows = np.vstack(
            [
                _noise(30),
                _noise(31) + _broadband(7.0, 8.1, 1.2),
                _noise(32) + _lorentzian(9.2, 1.6, 0.03),
            ]
        )

        result = estimate_qubit_frequency_window(
            FREQUENCIES, POWERS, rows, max_active_fraction=None
        )

        assert result.selected_power == pytest.approx(-15.0)
        assert result.center_frequency is not None
        assert 7.0 <= result.center_frequency <= 8.1

    def test_default_is_exported(self) -> None:
        assert pytest.approx(0.25) == DEFAULT_MAX_ACTIVE_FRACTION

    @pytest.mark.parametrize("value", [0.0, -0.1, 1.01, float("nan"), float("inf")])
    def test_invalid_values_are_rejected(self, value: float) -> None:
        rows = np.vstack([_noise(33), _noise(34), _noise(35)])

        with pytest.raises(ValueError, match="max_active_fraction"):
            estimate_qubit_frequency_window(FREQUENCIES, POWERS, rows, max_active_fraction=value)

    def test_one_is_accepted(self) -> None:
        rows = np.vstack([_noise(36), _noise(37) + _broadband(7.0, 8.1, 1.2), _noise(38)])

        result = estimate_qubit_frequency_window(FREQUENCIES, POWERS, rows, max_active_fraction=1.0)

        assert result.selected_power == pytest.approx(-15.0)
