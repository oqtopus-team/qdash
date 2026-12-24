"""Public resonator frequency estimation entry points."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

    import plotly.graph_objs as go


from qdash_qubex.analysis.spectroscopy.estimate_resonator_frequency.detection import (
    _arg_closest,
    _complement_peaks,
    _detect_complementary_peaks,
    _detect_high_power_peak_groups,
    _detect_low_power_peaks,
    _most_prominent_peaks,
)
from qdash_qubex.analysis.spectroscopy.estimate_resonator_frequency.models import (
    EstimateResonatorFrequencyConfig,
    Resonance,
)
from qdash_qubex.analysis.spectroscopy.estimate_resonator_frequency.selection import (
    _refine_high_power_only_resonance_x,
    _select_resonances,
)


def estimate_resonator_frequency(
    xs: Sequence[float],
    ys: Sequence[float],
    zs: Sequence[Sequence[float]],
    config: EstimateResonatorFrequencyConfig | None = None,
) -> tuple[list[Resonance], list[Resonance], list[float]]:
    """Estimate resonator frequencies from 2D spectroscopy data.

    Args:
        xs: Frequency values (x-axis).
        ys: Power values (y-axis).
        zs: 2D intensity data (power x frequency).
        config: Configuration for the estimation algorithm.

    Returns:
        A tuple of (resonances, rejected, frequencies):
        - resonances: list of selected Resonance objects (top ``num_resonators``).
        - rejected: list of Resonance objects rejected by grouping/scoring.
        - frequencies: list of estimated resonator frequencies (same units as xs).
    """
    if config is None:
        config = EstimateResonatorFrequencyConfig()

    peak_groups = _detect_high_power_peak_groups(ys, zs, config)
    y_idx_high_min = 0
    if config.high_power_min is not None:
        y_idx_high_min = _arg_closest(ys, config.high_power_min)
        if config.high_power_max is not None:
            y_idx_high_max = _arg_closest(ys, config.high_power_max)
            y_idx_high_min = min(y_idx_high_min, y_idx_high_max)

    all_low_power_peaks = _detect_low_power_peaks(ys, zs, config)
    low_power_peaks = _most_prominent_peaks(all_low_power_peaks, config.num_resonators * 2)
    selected, rejected = _select_resonances(
        peak_groups, low_power_peaks, config, reserve_low_power_peaks=all_low_power_peaks
    )
    selected = [
        _refine_high_power_only_resonance_x(
            resonance,
            zs,
            y_idx_high_min,
            config.group_resonances_conf.x_distance_max,
        )
        for resonance in selected
    ]
    complementary_peaks = _detect_complementary_peaks(
        ys,
        zs,
        config,
        selected + rejected,
    )
    selected = [
        _complement_peaks(len(ys), complementary_peaks, resonance) for resonance in selected
    ]
    rejected = [
        _complement_peaks(len(ys), complementary_peaks, resonance) for resonance in rejected
    ]

    frequencies = [float(xs[r.x]) for r in selected]

    return selected, rejected, frequencies


def estimate_resonator_frequency_from_figure(
    fig: go.Figure,
    config: EstimateResonatorFrequencyConfig | None = None,
) -> tuple[list[Resonance], list[Resonance], list[float]]:
    """Estimate resonator frequencies from a plotly figure.

    Args:
        fig: Plotly figure containing the spectroscopy data.
             Expected to have a heatmap trace with x (frequency),
             y (power), and z (intensity) data.
        config: Configuration for the estimation algorithm.

    Returns:
        A tuple of (resonances, rejected, frequencies).
    """
    trace = fig.data[0]
    xs = list(trace.x)
    ys = list(trace.y)
    zs = list(trace.z)

    return estimate_resonator_frequency(xs, ys, zs, config)
