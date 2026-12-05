"""Resonator frequency estimation from spectroscopy data.

This module estimates resonator frequencies from 2D power-frequency spectroscopy data by
detecting peaks in high- and low-power regions and scoring them to identify genuine resonances.
"""

from __future__ import annotations

import functools
import itertools
from collections import Counter
from dataclasses import dataclass, field
from operator import attrgetter, itemgetter
from typing import TYPE_CHECKING, NamedTuple, cast

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    import plotly.graph_objs as go

import numpy as np
from scipy.ndimage import convolve1d
from scipy.signal import find_peaks as scipy_find_peaks

from qdash.analysis.spectroscopy.bare_shift import BareShiftBoundary
from qdash.analysis.spectroscopy.mux import qid_for_sorted_slot

# Readout resonators bare-shift across several bins; Purcell filters stay within two.
MIN_BARE_SHIFT_X_SPAN = 3


class Peak(NamedTuple):
    """Represents a detected peak with position and prominence."""

    x: int
    y: int
    prominence: float


class PeakGroup:
    """A group of related peaks in the high-power region."""

    def __init__(self, peaks: Sequence[Peak]) -> None:
        self.peaks = list(peaks)

    @functools.cached_property
    def bottom(self) -> Peak:
        """Get the peak with the lowest y (power) value."""
        return sorted(self.peaks, key=attrgetter("y"))[0]

    @property
    def x(self) -> int:
        """X position of the bottom peak."""
        return self.bottom.x

    @property
    def y(self) -> int:
        """Y position of the bottom peak."""
        return self.bottom.y


class Resonance:
    """Represents a detected resonance combining high and low power peaks."""

    def __init__(
        self,
        high_power_peaks: PeakGroup | None,
        low_power_peak: Peak | None,
        complementary_peaks: list[Peak] | None = None,
        representative_x: int | None = None,
    ) -> None:
        self.high_power_peaks = high_power_peaks
        self.low_power_peak = low_power_peak
        self.complementary_peaks = complementary_peaks or []
        self.representative_x = representative_x

    @property
    def x(self) -> int:
        """X position of the resonance."""
        if self.representative_x is not None:
            return self.representative_x
        if self.low_power_peak:
            return self.low_power_peak.x
        if self.high_power_peaks:
            return self.high_power_peaks.x
        return -1

    @functools.cached_property
    def score(self) -> tuple[bool, float, bool, float, float]:
        """Score tuple used to rank resonances.

        Order of preference (descending):
          1. has a high-power peak group
          2. high_power_x_span
          3. has a low-power peak
          4. high_power_grad (more strongly downward-sloped is better)
          5. max_prominence across all peaks
        """
        return (
            self.has_high_power_peaks,
            self.high_power_x_span,
            self.has_low_power_peak,
            self.high_power_grad,
            self.max_prominence,
        )

    @functools.cached_property
    def has_high_power_peaks(self) -> bool:
        return bool(self.high_power_peaks)

    @functools.cached_property
    def has_low_power_peak(self) -> bool:
        return bool(self.low_power_peak)

    @functools.cached_property
    def has_adjacent_low_power_peak(self) -> bool:
        if not self.high_power_peaks or not self.low_power_peak:
            return False
        return abs(self.high_power_peaks.bottom.y - self.low_power_peak.y) <= 1

    @functools.cached_property
    def high_power_grad(self) -> float:
        """Maximum (least-negative) downward gradient between high-power peaks."""
        if len(self.peaks) <= 1:
            return float("-inf")
        return max(self._compute_grad(p0, p1) for p0, p1 in itertools.combinations(self.peaks, 2))

    @functools.cached_property
    def high_power_x_span(self) -> float:
        """X span of high-power peaks; larger spans are preferred by script logic."""
        if not self.high_power_peaks:
            return float("-inf")
        xs = [peak.x for peak in self.high_power_peaks.peaks]
        return float(max(xs) - min(xs))

    @functools.cached_property
    def high_power_prominence(self) -> float:
        if not self.high_power_peaks:
            return float("-inf")
        return max(peak.prominence for peak in self.high_power_peaks.peaks)

    @functools.cached_property
    def peaks(self) -> list[Peak]:
        """All peaks associated with this resonance."""
        peaks: list[Peak] = []
        if self.high_power_peaks:
            peaks.extend(self.high_power_peaks.peaks)
        peaks.extend(self.complementary_peaks)
        if self.low_power_peak:
            peaks.append(self.low_power_peak)
        return peaks

    @property
    def max_prominence(self) -> float:
        """Maximum prominence across all peaks of this resonance."""
        if not self.peaks:
            return 0.0
        return max(peak.prominence for peak in self.peaks)

    @staticmethod
    def _compute_grad(p0: Peak, p1: Peak) -> float:
        """Compute gradient between two peaks; -inf if not strictly downward."""
        if p0.x == p1.x:
            return float("-inf")
        grad = float((p1.y - p0.y) / (p1.x - p0.x))
        if grad > 0:
            return float("-inf")
        return grad


@dataclass
class FindPeaksConfig:
    """Configuration for peak detection."""

    smooth_sigma: float = 1.0
    distance: int = 10
    prominence: float = 0.35


@dataclass
class GroupPeaksConfig:
    """Configuration for high-power peak grouping."""

    x_backward_max: int = 2
    x_distance_max: int = 25


@dataclass
class ComposeResonancesConfig:
    """Configuration for high/low-power peak pairing into resonances."""

    x_distance_max: int = 25
    x_backward_max: int = 2


@dataclass
class GroupResonancesConfig:
    """Configuration for nearby-resonance grouping."""

    x_distance_max: int = 25


@dataclass
class EstimateResonatorFrequencyConfig:
    """Configuration for resonator frequency estimation."""

    num_resonators: int = 4
    high_power_min: float | None = -20.0
    high_power_max: float | None = 0.0
    low_power: float = -30.0
    find_peaks_conf_high: FindPeaksConfig = field(default_factory=FindPeaksConfig)
    find_peaks_conf_low: FindPeaksConfig = field(
        default_factory=lambda: FindPeaksConfig(distance=5, prominence=0.05)
    )
    group_peaks_conf: GroupPeaksConfig = field(default_factory=GroupPeaksConfig)
    compose_resonances_conf: ComposeResonancesConfig = field(
        default_factory=ComposeResonancesConfig
    )
    group_resonances_conf: GroupResonancesConfig = field(default_factory=GroupResonancesConfig)
    minimum_usable_power_correlation_coefficient_min: float = 0.9

    def with_boundary(self, boundary: BareShiftBoundary) -> EstimateResonatorFrequencyConfig:
        """Return a copy of this config with power bounds taken from a boundary."""
        return EstimateResonatorFrequencyConfig(
            num_resonators=self.num_resonators,
            high_power_min=boundary.high_power_min,
            high_power_max=boundary.high_power_max,
            low_power=boundary.low_power,
            find_peaks_conf_high=self.find_peaks_conf_high,
            find_peaks_conf_low=self.find_peaks_conf_low,
            group_peaks_conf=self.group_peaks_conf,
            compose_resonances_conf=self.compose_resonances_conf,
            group_resonances_conf=self.group_resonances_conf,
            minimum_usable_power_correlation_coefficient_min=(
                self.minimum_usable_power_correlation_coefficient_min
            ),
        )


def _detect_peaks(
    trace: Sequence[float],
    *,
    num_resonators: int,
    smooth_sigma: float,
    distance: int,
    prominence: float,
) -> tuple[list[int], list[float]]:
    """Find peaks in a 1D trace with smoothing and filtering."""
    _trace = np.asarray(trace)

    if smooth_sigma and smooth_sigma > 0:
        radius = int(3 * smooth_sigma)
        x = np.arange(-radius, radius + 1)
        kernel = np.exp(-0.5 * (x / smooth_sigma) ** 2)
        kernel /= kernel.sum()
        trace_smooth = convolve1d(_trace, kernel, mode="nearest")
    else:
        trace_smooth = _trace

    peaks, props = scipy_find_peaks(trace_smooth, distance=distance, prominence=prominence)

    if peaks.size == 0:
        return [], []

    sorted_peaks = sorted(zip(props["prominences"], peaks, strict=False), reverse=True)
    top_peaks = sorted(sorted_peaks[:num_resonators], key=itemgetter(1))
    prominences, peaks_indices = zip(*top_peaks, strict=False)

    return list(peaks_indices), list(prominences)


def _group_peaks(
    peaks: Sequence[Peak], x_backward_max: int, x_distance_max: int
) -> list[PeakGroup]:
    """Group peaks in the high-power region based on spatial proximity."""
    if not peaks:
        return []

    peaks = sorted(peaks, key=lambda p: (p.x, -p.y))

    groups: list[PeakGroup] = []
    group: list[Peak] = [peaks[0]]
    x_bottom = peaks[0].x
    y_bottom = peaks[0].y

    for peak in peaks[1:]:
        cond1 = peak.y >= y_bottom and peak.x > x_bottom + x_backward_max
        cond2 = peak.y < y_bottom and (peak.x - x_bottom) > (y_bottom - peak.y) * x_distance_max
        if cond1 or cond2:
            groups.append(PeakGroup(sorted(group, key=attrgetter("y"))))
            group = [peak]
            x_bottom = peak.x
            y_bottom = peak.y
        else:
            group.append(peak)
            if peak.y < y_bottom:
                x_bottom = peak.x
                y_bottom = peak.y

    if group:
        groups.append(PeakGroup(group))

    return groups


def _compose_resonances(
    peak_groups: Sequence[PeakGroup],
    low_power_peaks: Sequence[Peak],
    x_distance_max: int,
    x_backward_max: int,
) -> list[Resonance]:
    """Pair adjacent high-power groups and low-power peaks into resonances.

    Walks the merged-and-sorted sequence of peak groups and low-power peaks
    once. When a low/high pair is adjacent and the offset is within the
    geometric tolerances, the two are paired into a single Resonance and the
    second item is consumed (``skip``). Otherwise the leading item becomes a
    standalone resonance.
    """
    arr_high: list[tuple[PeakGroup | Peak, int]] = [(peak_group, 0) for peak_group in peak_groups]
    arr_low: list[tuple[PeakGroup | Peak, int]] = [(peak, 1) for peak in low_power_peaks]

    arr = sorted(arr_high + arr_low, key=lambda item: (item[0].x, item[1]))
    items: list[PeakGroup | Peak | None] = [item[0] for item in arr]
    items.append(None)

    resonances: list[Resonance] = []
    skip = False

    for p0, p1 in itertools.pairwise(items):
        if skip:
            skip = False
            continue

        match p0, p1:
            case Peak(), PeakGroup():
                if p1.x - p0.x <= x_backward_max:
                    resonances.append(Resonance(p1, p0))
                    skip = True
                else:
                    resonances.append(Resonance(None, p0))
            case PeakGroup(), Peak():
                if p1.x - p0.x < (p0.y - p1.y) * x_distance_max:
                    resonances.append(Resonance(p0, p1))
                    skip = True
                else:
                    resonances.append(Resonance(p0, None))
            case Peak(), (Peak() | None):
                resonances.append(Resonance(None, p0))
            case PeakGroup(), (PeakGroup() | None):
                resonances.append(Resonance(p0, None))

    return resonances


def _group_resonances(
    resonances: Sequence[Resonance], x_distance_max: int
) -> list[list[Resonance]]:
    """Group nearby resonances together."""
    groups: list[list[Resonance]] = []

    if not resonances:
        return groups

    sorted_resonances = sorted(resonances, key=attrgetter("x"))
    group = [sorted_resonances[0]]

    for resonance in sorted_resonances[1:]:
        if resonance.x - group[-1].x > x_distance_max:
            groups.append(group)
            group = [resonance]
        else:
            group.append(resonance)

    if group:
        groups.append(group)

    return groups


def _arg_closest(arr: Sequence[float], v: float) -> int:
    """Find the index of the value closest to v in arr."""
    return int(np.argmin([abs(x - v) for x in arr]))


def _detect_high_power_peak_groups(
    ys: Sequence[float],
    zs: Sequence[Sequence[float]],
    config: EstimateResonatorFrequencyConfig,
) -> list[PeakGroup]:
    """Detect and group peaks across the high-power rows of zs."""
    if config.high_power_min is None or config.high_power_max is None:
        return []

    y_idx_high_min = _arg_closest(ys, config.high_power_min)
    y_idx_high_max = _arg_closest(ys, config.high_power_max)

    if y_idx_high_min > y_idx_high_max:
        y_idx_high_min, y_idx_high_max = y_idx_high_max, y_idx_high_min

    high_power_peaks: list[Peak] = []
    for y_idx in range(y_idx_high_min, y_idx_high_max + 1):
        peak_xs, prominences = _detect_peaks(
            trace=zs[y_idx],
            num_resonators=config.num_resonators * 2,
            smooth_sigma=config.find_peaks_conf_high.smooth_sigma,
            distance=config.find_peaks_conf_high.distance,
            prominence=config.find_peaks_conf_high.prominence,
        )
        high_power_peaks.extend(
            Peak(peak_idx, y_idx, prominence)
            for peak_idx, prominence in zip(peak_xs, prominences, strict=False)
        )

    return _group_peaks(
        high_power_peaks,
        config.group_peaks_conf.x_backward_max,
        config.group_peaks_conf.x_distance_max,
    )


def _detect_low_power_peaks(
    ys: Sequence[float],
    zs: Sequence[Sequence[float]],
    config: EstimateResonatorFrequencyConfig,
) -> list[Peak]:
    """Detect peaks in the low-power row of zs."""
    y_idx_low = _arg_closest(ys, config.low_power)
    peak_xs, prominences = _detect_peaks(
        trace=zs[y_idx_low],
        num_resonators=config.num_resonators * 2,
        smooth_sigma=config.find_peaks_conf_low.smooth_sigma,
        distance=config.find_peaks_conf_low.distance,
        prominence=config.find_peaks_conf_low.prominence,
    )
    return [
        Peak(peak_idx, y_idx_low, prominence)
        for peak_idx, prominence in zip(peak_xs, prominences, strict=False)
    ]


def _detect_complementary_peaks(
    ys: Sequence[float],
    zs: Sequence[Sequence[float]],
    config: EstimateResonatorFrequencyConfig,
    resonances: Sequence[Resonance],
) -> dict[int, list[Peak]]:
    """Detect extra peaks between the low- and high-power resonance endpoints."""
    if config.high_power_min is None or config.high_power_max is None:
        return {}

    y_idx_high_min = _arg_closest(ys, config.high_power_min)
    y_idx_high_max = _arg_closest(ys, config.high_power_max)

    if y_idx_high_min > y_idx_high_max:
        y_idx_high_min, y_idx_high_max = y_idx_high_max, y_idx_high_min

    known_peaks = list(itertools.chain.from_iterable(res.peaks for res in resonances))

    def is_known_peak(x_idx: int, y_idx: int) -> bool:
        return any(x_idx == known_peak.x and y_idx == known_peak.y for known_peak in known_peaks)

    peaks: dict[int, list[Peak]] = {}
    for y_idx in range(y_idx_high_min, y_idx_high_max + 1):
        peak_xs, prominences = _detect_peaks(
            trace=zs[y_idx],
            num_resonators=config.num_resonators * 2,
            smooth_sigma=config.find_peaks_conf_low.smooth_sigma,
            distance=config.find_peaks_conf_low.distance,
            prominence=config.find_peaks_conf_low.prominence,
        )
        peaks[y_idx] = [
            Peak(peak_idx, y_idx, prominence)
            for peak_idx, prominence in zip(peak_xs, prominences, strict=False)
            if not is_known_peak(peak_idx, y_idx)
        ]

    return peaks


def _complement_peaks(
    len_ys: int,
    complementary_peaks: dict[int, list[Peak]],
    resonance: Resonance,
) -> Resonance:
    """Attach intermediate peaks found between a resonance's endpoints."""
    if resonance.high_power_peaks and resonance.low_power_peak:
        peak0 = resonance.high_power_peaks.bottom
        peak1 = resonance.low_power_peak
    elif resonance.high_power_peaks:
        peak0 = resonance.high_power_peaks.bottom
        peak1 = resonance.high_power_peaks.bottom
    elif resonance.low_power_peak:
        peak0 = Peak(x=resonance.low_power_peak.x, y=len_ys, prominence=0)
        peak1 = resonance.low_power_peak
    else:
        return resonance

    x_min = min(peak0.x, peak1.x)
    x_max = max(peak0.x, peak1.x)
    y_min = min(peak0.y, peak1.y) + 1
    y_max = max(peak0.y, peak1.y) - 1

    if y_min > y_max:
        return resonance

    target_peaks: list[Peak] = []
    for y_idx in range(y_min, y_max + 1):
        if y_idx not in complementary_peaks:
            continue
        candidates = [peak for peak in complementary_peaks[y_idx] if x_min <= peak.x <= x_max]
        if candidates:
            target_peaks.append(sorted(candidates, key=attrgetter("x"))[0])

    return Resonance(
        high_power_peaks=resonance.high_power_peaks,
        low_power_peak=resonance.low_power_peak,
        complementary_peaks=[*resonance.complementary_peaks, *target_peaks],
        representative_x=resonance.representative_x,
    )


def _nearby_resonance_score(resonance: Resonance) -> tuple[bool, float, bool, float, float, float]:
    return (
        resonance.has_high_power_peaks,
        resonance.high_power_grad,
        resonance.has_low_power_peak,
        resonance.high_power_prominence,
        resonance.high_power_x_span,
        resonance.max_prominence,
    )


def _refill_resonance_score(resonance: Resonance) -> tuple[bool | float, ...]:
    if resonance.high_power_x_span == 0:
        return (
            resonance.has_high_power_peaks,
            resonance.high_power_x_span,
            resonance.high_power_prominence,
            resonance.has_low_power_peak,
            resonance.high_power_grad,
            resonance.max_prominence,
        )
    return resonance.score


def _deduplicate_nearby_resonances(
    resonances: Sequence[Resonance], x_distance_max: int
) -> tuple[list[Resonance], list[Resonance]]:
    if not resonances:
        return [], []

    clusters: list[list[Resonance]] = []
    for resonance in sorted(resonances, key=attrgetter("x")):
        if not clusters or resonance.x - clusters[-1][0].x > x_distance_max:
            clusters.append([resonance])
        else:
            clusters[-1].append(resonance)

    selected: list[Resonance] = []
    rejected: list[Resonance] = []
    for cluster in clusters:
        sorted_cluster = sorted(cluster, key=_nearby_resonance_score, reverse=True)
        selected.append(sorted_cluster[0])
        rejected.extend(sorted_cluster[1:])

    return selected, rejected


def _diverse_resonance_score(
    resonance: Resonance,
) -> tuple[bool, bool, bool, bool, float, float, float]:
    """Rank candidates; a bare shift outranks sharpness so a Purcell filter cannot win.

    The shift is a ranking key, not a filter, so chips without filters still rank.
    """
    high_power_prominence = (
        resonance.high_power_prominence if resonance.has_high_power_peaks else 0.0
    )
    high_power_x_span_capped = (
        min(max(resonance.high_power_x_span, 0), 12) if resonance.has_high_power_peaks else 0.0
    )
    # high_power_x_span is -inf without high-power peaks, so they never count as shifting.
    has_bare_shift = resonance.high_power_x_span >= MIN_BARE_SHIFT_X_SPAN
    return (
        resonance.has_high_power_peaks,
        has_bare_shift,
        resonance.has_adjacent_low_power_peak,
        resonance.has_low_power_peak,
        high_power_prominence,
        high_power_x_span_capped,
        resonance.max_prominence,
    )


def _rebalance_edge_resonances(
    selected: Sequence[Resonance],
    resonances: Sequence[Resonance],
) -> list[Resonance]:
    selected_ids = {id(resonance) for resonance in selected}
    selected = sorted(selected, key=attrgetter("x"))
    rejected = [resonance for resonance in resonances if id(resonance) not in selected_ids]

    if not selected:
        return list(selected)

    left_edge_candidates = [
        resonance
        for resonance in rejected
        if resonance.x < selected[0].x
        and resonance.has_high_power_peaks
        and resonance.has_low_power_peak
        and not resonance.has_adjacent_low_power_peak
        and resonance.high_power_x_span >= 12
        and resonance.max_prominence >= 0.2
    ]
    if not left_edge_candidates:
        return list(selected)

    right_edge = selected[-1]
    if (
        not right_edge.has_high_power_peaks
        or right_edge.high_power_x_span > 2
        or right_edge.max_prominence >= 0.8
    ):
        return list(selected)

    left_edge = sorted(
        left_edge_candidates,
        key=lambda resonance: (resonance.high_power_x_span, resonance.max_prominence),
        reverse=True,
    )[0]

    return [left_edge, *selected[:-1]]


def _select_diverse_resonances(
    resonances: Sequence[Resonance], num_resonators: int, x_distance_max: int
) -> tuple[list[Resonance], list[Resonance]]:
    if len(resonances) <= num_resonators:
        return list(resonances), []

    x_distance_max = min(x_distance_max, 15)
    best_score: tuple[float, ...] | None = None
    best_resonances: tuple[Resonance, ...] | None = None

    for candidates in itertools.combinations(resonances, num_resonators):
        xs = sorted(resonance.x for resonance in candidates)
        if any(x1 - x0 <= x_distance_max for x0, x1 in itertools.pairwise(xs)):
            continue

        scores = [_diverse_resonance_score(resonance) for resonance in candidates]
        score = cast("tuple[float, ...]", tuple(sum(parts) for parts in zip(*scores, strict=False)))
        if best_score is None or score > best_score:
            best_score = score
            best_resonances = candidates

    if best_resonances is None:
        best_resonances = tuple(
            sorted(resonances, key=_diverse_resonance_score, reverse=True)[:num_resonators]
        )

    best_resonances = tuple(_rebalance_edge_resonances(best_resonances, resonances))
    selected_ids = {id(resonance) for resonance in best_resonances}
    rejected = [resonance for resonance in resonances if id(resonance) not in selected_ids]
    return list(best_resonances), rejected


def _needs_diverse_reselection(resonances: Sequence[Resonance]) -> bool:
    return any(
        not resonance.has_high_power_peaks
        or (not resonance.has_adjacent_low_power_peak and resonance.max_prominence < 0.8)
        for resonance in resonances
    )


def _select_local_resonance(resonances: Sequence[Resonance]) -> tuple[Resonance, list[Resonance]]:
    sorted_resonances = sorted(resonances, key=attrgetter("score"), reverse=True)
    selected = sorted_resonances[0]

    if selected.has_low_power_peak:
        return selected, sorted_resonances[1:]

    adjacent_low_candidates = [
        resonance
        for resonance in sorted_resonances[1:]
        if resonance.has_adjacent_low_power_peak
        and resonance.high_power_prominence > selected.high_power_prominence
    ]
    if not adjacent_low_candidates:
        return selected, sorted_resonances[1:]

    selected = sorted(
        adjacent_low_candidates,
        key=attrgetter("high_power_prominence"),
        reverse=True,
    )[0]
    return selected, [resonance for resonance in sorted_resonances if resonance is not selected]


def _select_resonances(
    peak_groups: Sequence[PeakGroup],
    low_power_peaks: Sequence[Peak],
    config: EstimateResonatorFrequencyConfig,
) -> tuple[list[Resonance], list[Resonance]]:
    """Compose, group and rank resonances; return (selected, rejected)."""
    composed = _compose_resonances(
        peak_groups,
        low_power_peaks,
        config.compose_resonances_conf.x_distance_max,
        config.compose_resonances_conf.x_backward_max,
    )

    selected: list[Resonance] = []
    rejected: list[Resonance] = []
    candidates: list[Resonance] = []
    for res_group in _group_resonances(composed, config.group_resonances_conf.x_distance_max):
        candidates.extend(res_group)
        resonance, rest = _select_local_resonance(res_group)
        selected.append(resonance)
        rejected.extend(rest)

    ranked_selected = sorted(selected, key=attrgetter("score"), reverse=True)
    selected, additional_rejected = _deduplicate_nearby_resonances(
        ranked_selected[: config.num_resonators],
        config.group_resonances_conf.x_distance_max,
    )
    rejected.extend(additional_rejected)
    rejected.extend(ranked_selected[config.num_resonators :])

    if len(selected) < config.num_resonators:
        refill_candidates = sorted(rejected, key=_refill_resonance_score, reverse=True)
        selected_ids = {id(resonance) for resonance in selected}
        selected_next = selected[:]

        for resonance in refill_candidates:
            if id(resonance) in selected_ids:
                continue

            trial_selected, _ = _deduplicate_nearby_resonances(
                [*selected_next, resonance],
                config.group_resonances_conf.x_distance_max,
            )
            if (
                len(trial_selected) > len(selected_next)
                and len(selected_next) < config.num_resonators
            ):
                selected_next = trial_selected
                selected_ids = {id(item) for item in selected_next}

        selected = selected_next

    selected = sorted(selected, key=attrgetter("score"), reverse=True)[: config.num_resonators]
    selected_ids = {id(resonance) for resonance in selected}
    rejected = [resonance for resonance in composed if id(resonance) not in selected_ids]

    if _needs_diverse_reselection(selected):
        selected, rejected = _select_diverse_resonances(
            candidates,
            config.num_resonators,
            config.group_resonances_conf.x_distance_max,
        )

    selected = sorted(selected, key=attrgetter("x"))
    rejected = sorted(rejected, key=attrgetter("x"))

    return selected, rejected


def _refine_high_power_only_resonance_x(
    resonance: Resonance,
    zs: Sequence[Sequence[float]],
    y_idx_high_min: int,
    x_distance_max: int,
) -> Resonance:
    if (
        not resonance.high_power_peaks
        or resonance.low_power_peak
        or resonance.high_power_x_span != 0
    ):
        return resonance

    base_peak = resonance.high_power_peaks.bottom
    if y_idx_high_min >= base_peak.y:
        return resonance

    z_arr = np.asarray(zs)
    best_peak: Peak | None = None
    best_score = float("-inf")

    for y_idx in range(y_idx_high_min, base_peak.y):
        x_min = base_peak.x
        x_max = min(
            z_arr.shape[1] - 1,
            base_peak.x + (base_peak.y - y_idx) * x_distance_max,
        )
        if x_min > x_max:
            continue

        row = z_arr[y_idx]
        baseline = float(np.median(row))
        window = row[x_min : x_max + 1]
        if window.size == 0:
            continue

        rel_idx = int(np.argmax(np.abs(window - baseline)))
        x_idx = x_min + rel_idx
        score = abs(float(row[x_idx]) - baseline)
        if score > best_score:
            best_score = score
            best_peak = Peak(x_idx, y_idx, score)

    if best_peak is None:
        return resonance

    return Resonance(
        high_power_peaks=resonance.high_power_peaks,
        low_power_peak=resonance.low_power_peak,
        complementary_peaks=[*resonance.complementary_peaks, best_peak],
        representative_x=best_peak.x,
    )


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

    low_power_peaks = _detect_low_power_peaks(ys, zs, config)
    selected, rejected = _select_resonances(peak_groups, low_power_peaks, config)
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


MARKER_COLORS = [
    "#636EFA",  # blue
    "#EF553B",  # red
    "#00CC96",  # green
    "#AB63FA",  # purple
    "#FFA15A",  # orange
    "#19D3F3",  # cyan
    "#FF6692",  # pink
    "#B6E880",  # lime
    "#FF97FF",  # magenta
    "#FECB52",  # yellow
]


def create_marked_figure(
    fig: go.Figure,
    resonances: list[Resonance],
    rejected_resonances: list[Resonance] | None = None,
    local_boundaries: list[BareShiftBoundary] | None = None,
    optimal_powers: list[float] | None = None,
    minimum_usable_power: float | None = None,
    show_high_power_peaks: bool = True,
    selected_color: str = "red",
    rejected_color: str = "orange",
) -> go.Figure:
    """Create a copy of the figure with resonance markers added.

    Args:
        fig: Original plotly figure containing the spectroscopy data.
        resonances: List of detected resonances to mark as selected.
        rejected_resonances: List of rejected resonances to mark differently.
        local_boundaries: Optional local bare-shift boundaries for resonances
            followed by rejected_resonances.
        optimal_powers: Optional optimal powers for resonances followed by
            rejected_resonances.
        minimum_usable_power: Optional minimum usable power to draw as a
            horizontal guide.
        show_high_power_peaks: Whether to show high-power peak markers.
        selected_color: Color for selected resonance vertical lines.
        rejected_color: Color for rejected resonance vertical lines.

    Returns:
        A new figure with markers added.
    """
    import plotly.graph_objects as pgo

    marked_fig = pgo.Figure(fig)

    trace = fig.data[0]
    xs = list(trace.x)
    ys = list(trace.y)

    all_resonances = list(resonances)
    if rejected_resonances is not None:
        all_resonances.extend(rejected_resonances)

    x_diff = float(xs[1] - xs[0]) if len(xs) > 1 else 0.0

    if show_high_power_peaks:
        peak_groups = sorted(
            [res.high_power_peaks for res in all_resonances if res.high_power_peaks is not None],
            key=lambda pg: pg.x,
        )

        for i, peak_group in enumerate(peak_groups):
            marker_xs = []
            marker_ys = []

            for peak in peak_group.peaks:
                marker_xs.append(xs[peak.x])
                marker_ys.append(ys[peak.y])

            color = MARKER_COLORS[i % len(MARKER_COLORS)]
            marked_fig.add_trace(
                pgo.Scatter(
                    x=marker_xs,
                    y=marker_ys,
                    mode="markers",
                    marker={"color": color, "size": 8, "symbol": "x"},
                    showlegend=False,
                )
            )

    for i, resonance in enumerate(all_resonances):
        color = MARKER_COLORS[i % len(MARKER_COLORS)]
        if resonance.low_power_peak:
            marked_fig.add_trace(
                pgo.Scatter(
                    x=[xs[resonance.low_power_peak.x]],
                    y=[ys[resonance.low_power_peak.y]],
                    mode="markers",
                    marker={"color": color, "size": 8, "symbol": "circle"},
                    showlegend=False,
                )
            )

        if resonance.complementary_peaks:
            marked_fig.add_trace(
                pgo.Scatter(
                    x=[xs[peak.x] for peak in resonance.complementary_peaks],
                    y=[ys[peak.y] for peak in resonance.complementary_peaks],
                    mode="markers",
                    marker={"color": color, "size": 8, "symbol": "diamond"},
                    showlegend=False,
                )
            )

        if local_boundaries is not None and i < len(local_boundaries):
            marked_fig.add_trace(
                pgo.Scatter(
                    x=[xs[resonance.x] + x_diff * 8],
                    y=[local_boundaries[i].low_power],
                    mode="markers",
                    marker={"color": color, "size": 6, "symbol": "triangle-left"},
                    showlegend=False,
                )
            )

        if optimal_powers is not None and i < len(optimal_powers):
            marked_fig.add_trace(
                pgo.Scatter(
                    x=[xs[resonance.x]],
                    y=[optimal_powers[i]],
                    mode="markers",
                    marker={
                        "color": color,
                        "size": 10,
                        "symbol": "star",
                        "line": {"color": "white", "width": 1},
                    },
                    showlegend=False,
                )
            )

    for resonance in resonances:
        marked_fig.add_vline(
            x=xs[resonance.x],
            line_width=1,
            line_color=selected_color,
            line_dash="dash",
        )

    if rejected_resonances is not None:
        for resonance in rejected_resonances:
            marked_fig.add_vline(
                x=xs[resonance.x],
                line_width=1,
                line_color=rejected_color,
                line_dash="dash",
            )

    if minimum_usable_power is not None:
        marked_fig.add_hline(
            y=minimum_usable_power,
            line_width=1,
            line_color="yellow",
            line_dash="dot",
        )

    return marked_fig


def annotate_resonator_assignments(
    fig: go.Figure,
    *,
    mux_index: int,
    sorted_slots: Sequence[int | None],
    frequencies: Sequence[float],
    peak_positions: dict[int, int],
    assignment_mode: str,
) -> go.Figure:
    """Label each assigned resonance with its qubit and sorted slot.

    Each resonance with a sorted slot gets a ``Qnn / sK`` label above the plot,
    and a partial assignment mode is noted in the top-left corner.

    Args:
        fig: Marked figure to annotate in place.
        mux_index: Index of the MUX (``qid // NUM_RESONATORS``).
        sorted_slots: Sorted resonator slot per detected frequency, as returned by
            ``guess_sorted_slots_for_partial_mux``.
        frequencies: Detected resonance frequencies (GHz).
        peak_positions: Mapping from qubit offset in the MUX to its sorted slot.
        assignment_mode: Assignment mode from ``guess_sorted_slots_for_partial_mux``.

    Returns:
        The annotated ``fig``.
    """
    assigned_slots = set(peak_positions.values())
    for sorted_slot, frequency in zip(sorted_slots, frequencies, strict=False):
        # Extra resonances beyond the MUX's slots have no qubit to label.
        if sorted_slot is None or sorted_slot not in assigned_slots:
            continue
        qubit = qid_for_sorted_slot(mux_index, sorted_slot, peak_positions)
        fig.add_annotation(
            x=frequency,
            y=1.02,
            yref="paper",
            text=f"Q{qubit:02d} / s{sorted_slot}",
            showarrow=False,
            font={"color": "red", "size": 11},
            align="center",
        )
    if assignment_mode != "full":
        fig.add_annotation(
            xref="paper",
            yref="paper",
            x=0.01,
            y=1.08,
            text=assignment_mode,
            showarrow=False,
            font={"color": "red", "size": 11},
            align="left",
        )
    return fig


def estimate_and_mark_figure(
    fig: go.Figure,
    config: EstimateResonatorFrequencyConfig | None = None,
    show_rejected: bool = True,
) -> tuple[go.Figure, list[Resonance], list[float]]:
    """Estimate resonator frequencies and create a marked figure.

    Args:
        fig: Plotly figure containing the spectroscopy data.
        config: Configuration for the estimation algorithm.
        show_rejected: Whether to show rejected resonances on the marked figure.

    Returns:
        A tuple of (marked_figure, resonances, frequencies).
    """
    resonances, rejected, frequencies = estimate_resonator_frequency_from_figure(fig, config)

    marked_fig = create_marked_figure(
        fig,
        resonances,
        rejected_resonances=rejected if show_rejected else None,
    )

    return marked_fig, resonances, frequencies
