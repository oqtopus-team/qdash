"""Readout power estimation from detected resonances."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from operator import attrgetter
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from qdash_qubex.analysis.spectroscopy.estimate_resonator_frequency.models import (
        Peak,
        Resonance,
    )


import numpy as np

from qdash_qubex.analysis.spectroscopy.bare_shift import BareShiftBoundary
from qdash_qubex.analysis.spectroscopy.estimate_resonator_frequency.detection import _arg_closest


def _find_first_left(
    arr: Sequence[float],
    start: int,
    predicate: Callable[[float], bool],
) -> int | None:
    start = min(start, len(arr) - 1)
    for i in range(start, -1, -1):
        if predicate(arr[i]):
            return i
    return None


@dataclass(frozen=True)
class CorrelationBasedMinimumUsablePowerEstimator:
    """Estimate the lowest usable power using adjacent-row correlation."""

    coef_min: float

    def estimate_idx(self, zs: Sequence[Sequence[float]], idx_base: int) -> int:
        # corrcoef collapses to a scalar for a single row; keep the matrix shape.
        correlation = np.atleast_2d(np.corrcoef(zs))
        correlation_rel = [correlation[i][i + 1] for i in range(len(zs) - 1)]
        correlated_rightmost = _find_first_left(
            correlation_rel, idx_base, lambda x: x >= self.coef_min
        )
        if correlated_rightmost is None:
            return idx_base
        first_below_threshold = _find_first_left(
            correlation_rel, correlated_rightmost, lambda x: x < self.coef_min
        )
        if first_below_threshold is None:
            return 0
        return first_below_threshold + 1


def _sort_by_count_x_desc(peaks: Sequence[Peak]) -> list[tuple[int, int]]:
    return sorted(
        Counter(map(attrgetter("x"), peaks)).items(),
        key=lambda item: (item[1], item[0]),
        reverse=True,
    )


def estimate_local_bare_shift_boundary(
    ys: Sequence[float],
    resonance: Resonance,
) -> BareShiftBoundary:
    """Estimate a local bare-shift boundary for one resonance."""
    x_fixed = next(x for x, _ in _sort_by_count_x_desc(resonance.peaks) if x >= resonance.x)
    y_fixed = next(
        peak.y
        for peak in sorted(resonance.peaks, key=attrgetter("y"), reverse=True)
        if peak.x == x_fixed
    )

    if y_fixed + 1 < len(ys):
        return BareShiftBoundary(
            low_power=float(ys[y_fixed]),
            high_power_min=float(ys[y_fixed + 1]),
            high_power_max=float(ys[-1]),
        )
    return BareShiftBoundary(
        low_power=float(ys[-1]),
        high_power_min=None,
        high_power_max=None,
    )


def estimate_minimum_usable_power(
    ys: Sequence[float],
    zs: Sequence[Sequence[float]],
    low_power: float,
    *,
    correlation_coefficient_min: float = 0.9,
) -> float:
    """Estimate the minimum usable readout power from spectroscopy correlations."""
    y_idx_base = _arg_closest(ys, low_power)
    estimator = CorrelationBasedMinimumUsablePowerEstimator(coef_min=correlation_coefficient_min)
    y_idx_min = estimator.estimate_idx(zs=zs, idx_base=y_idx_base)
    return float(ys[y_idx_min])


def estimate_optimal_powers(
    ys: Sequence[float],
    local_boundaries: Sequence[BareShiftBoundary],
    minimum_usable_power: float,
    *,
    boundary_offset_db: float = 5.0,
    fallback_low_power: float | None = None,
) -> list[float]:
    """Estimate optimal powers below local boundaries; unresolved ones are capped at the fallback."""
    cap = float("inf") if fallback_low_power is None else fallback_low_power
    powers: list[float] = []
    for b in local_boundaries:
        low_power = b.low_power if b.high_power_min is not None else min(b.low_power, cap)
        target_power = max(low_power - boundary_offset_db, minimum_usable_power)
        powers.append(float(ys[_arg_closest(ys, target_power)]))
    return powers
