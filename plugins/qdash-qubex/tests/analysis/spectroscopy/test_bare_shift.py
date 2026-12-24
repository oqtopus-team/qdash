import numpy as np
import pytest

from qdash_qubex.analysis.spectroscopy.bare_shift import (
    HighFrequencyStrengthBareShiftBoundaryEstimator,
    create_bare_shift_boundary_estimator,
)


def _boundary_index(strengths: list[float], *, rise_ratio: float = 1.25) -> int:
    estimator = HighFrequencyStrengthBareShiftBoundaryEstimator(
        strength_limit=4.0, rise_ratio=rise_ratio
    )
    return estimator.compute_first_local_minimum_index(np.asarray(strengths, dtype=np.float64))


@pytest.mark.parametrize(
    ("strengths", "expected"),
    [
        pytest.param(
            [3.31, 3.39, 2.05, 1.60, 1.10, 0.75, 1.22, 2.65, 1.93],
            5,
            id="noise-bump-at-lowest-power",
        ),
        pytest.param(
            [2.92, 2.59, 2.46, 2.84, 2.10, 1.74, 1.95, 2.31, 1.21],
            5,
            id="noise-bump-mid-slope",
        ),
        pytest.param(
            [7.73, 5.59, 4.07, 5.20, 2.24, 0.83, 1.14, 3.37],
            5,
            id="bump-above-strength-limit",
        ),
        pytest.param([1.0, 2.0, 3.0], 0, id="immediate-rise-from-first-row"),
        pytest.param([6.0, 5.0, 4.5, 5.5], 3, id="never-below-strength-limit"),
        pytest.param([3.0, 2.0, 1.0], 2, id="monotonic-decrease"),
        pytest.param([3.0, 1.0, 1.0, 1.5], 2, id="flat-valley-prefers-higher-power"),
    ],
)
def test_boundary_index_stops_at_punchout_ridge(strengths: list[float], expected: int) -> None:
    assert _boundary_index(strengths) == expected


def test_boundary_index_skips_punched_out_tail_of_dense_spectrum() -> None:
    # Resonator + Purcell-filter pairs keep the dressed rows above the limit;
    # only the two punched-out rows at the strongest powers drop below it.
    strengths = [7.47, 6.03, 6.46, 4.94, 5.18, 4.65, 4.76, 5.31, 5.06, 4.94, 5.08, 3.52, 3.59]

    assert _boundary_index(strengths) == 5


def test_boundary_index_keeps_top_valley_when_lower_rows_reach_limit() -> None:
    assert _boundary_index([6.0, 3.9, 4.5, 3.5, 3.0]) == 4


def test_estimator_rejects_negative_min_high_power_rows() -> None:
    with pytest.raises(ValueError, match="min_high_power_rows must be non-negative"):
        HighFrequencyStrengthBareShiftBoundaryEstimator(strength_limit=4.0, min_high_power_rows=-1)


def test_boundary_index_stops_at_first_rise_when_ratio_is_small() -> None:
    strengths = [3.31, 3.39, 3.35, 1.0]

    assert _boundary_index(strengths, rise_ratio=1.01) == 0
    assert _boundary_index(strengths) == 3


def test_boundary_index_skips_single_row_spike_on_descending_slope() -> None:
    # The fourth row spikes above 3.56 * rise_ratio, but the next row already
    # drops below 3.56, so the slope is still descending.
    strengths = [5.83, 5.91, 3.56, 4.76, 2.30, 1.60, 1.27, 0.97, 0.92, 2.93, 3.05, 2.64, 3.60]

    assert _boundary_index(strengths) == 8


def test_boundary_index_stops_at_ridge_that_stays_above_minimum() -> None:
    # The row after the ridge stays above the minimum; the later drop is punch-out.
    strengths = [3.81, 3.44, 3.27, 3.47, 2.74, 2.37, 2.15, 2.18, 4.08, 2.50, 2.99, 0.97, 3.22]

    assert _boundary_index(strengths) == 6


def test_boundary_index_stops_at_rise_on_last_row() -> None:
    assert _boundary_index([3.0, 2.0, 1.0, 2.0]) == 2


def test_boundary_index_rejects_empty_strengths() -> None:
    with pytest.raises(ValueError, match="must not be empty"):
        _boundary_index([])


@pytest.mark.parametrize("rise_ratio", [1.0, 0.5, float("nan"), float("inf"), float("-inf")])
def test_estimator_rejects_invalid_rise_ratio(rise_ratio: float) -> None:
    with pytest.raises(ValueError, match=r"rise_ratio must be a finite number greater than 1\.0"):
        HighFrequencyStrengthBareShiftBoundaryEstimator(strength_limit=4.0, rise_ratio=rise_ratio)


def test_factory_keeps_strength_limit_only_args_compatible() -> None:
    estimator = create_bare_shift_boundary_estimator(
        type="high_frequency_strength", args={"strength_limit": 4.0}
    )

    assert estimator == HighFrequencyStrengthBareShiftBoundaryEstimator(
        strength_limit=4.0, rise_ratio=1.25, min_high_power_rows=2
    )
