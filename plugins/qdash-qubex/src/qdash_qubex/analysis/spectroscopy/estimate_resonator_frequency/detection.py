"""Peak detection, grouping, and resonance composition on 2D spectroscopy data."""

from __future__ import annotations

import itertools
from operator import attrgetter, itemgetter
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence


import numpy as np
from scipy.ndimage import convolve1d
from scipy.signal import find_peaks as scipy_find_peaks

from qdash_qubex.analysis.spectroscopy.estimate_resonator_frequency.models import (
    EstimateResonatorFrequencyConfig,
    Peak,
    PeakGroup,
    Resonance,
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


def _rescue_low_power_peak(
    peak_group: PeakGroup,
    reserve_low_power_peaks: Sequence[Peak],
    used: set[Peak],
    x_distance_max: int,
    x_backward_max: int,
) -> Peak | None:
    """Return the closest unused weak low-power peak within pairing range of a group."""
    candidates = [
        peak
        for peak in reserve_low_power_peaks
        if peak not in used
        and peak.y < peak_group.y
        and -x_backward_max <= peak.x - peak_group.x < x_distance_max
    ]
    if not candidates:
        return None
    return min(candidates, key=lambda peak: (abs(peak.x - peak_group.x), -peak.prominence))


def _compose_resonances(
    peak_groups: Sequence[PeakGroup],
    low_power_peaks: Sequence[Peak],
    x_distance_max: int,
    x_backward_max: int,
    reserve_low_power_peaks: Sequence[Peak] = (),
) -> list[Resonance]:
    """Pair adjacent high-power groups and low-power peaks into resonances.

    Walks the merged-and-sorted sequence of peak groups and low-power peaks
    once. When a low/high pair is adjacent and the offset is within the
    geometric tolerances, the two are paired into a single Resonance and the
    second item is consumed (``skip``). Otherwise the leading item becomes a
    standalone resonance.

    A bare shift spans at most ``x_distance_max`` bins however many power rows
    separate the two peaks, so a group never pairs with an unrelated peak far
    away. A group left without a partner takes the closest weak low-power peak
    from ``reserve_low_power_peaks`` (peaks dropped by the top-N prominence
    cut) within the same range.
    """
    used: set[Peak] = set(low_power_peaks)

    def standalone_group(group: PeakGroup) -> Resonance:
        rescued = _rescue_low_power_peak(
            group, reserve_low_power_peaks, used, x_distance_max, x_backward_max
        )
        if rescued is not None:
            used.add(rescued)
        return Resonance(group, rescued)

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
                if p0.y > p1.y and p1.x - p0.x < x_distance_max:
                    resonances.append(Resonance(p0, p1))
                    skip = True
                else:
                    resonances.append(standalone_group(p0))
            case Peak(), (Peak() | None):
                resonances.append(Resonance(None, p0))
            case PeakGroup(), (PeakGroup() | None):
                resonances.append(standalone_group(p0))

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
    """Detect every peak in the low-power row of zs, sorted by x."""
    y_idx_low = _arg_closest(ys, config.low_power)
    peak_xs, prominences = _detect_peaks(
        trace=zs[y_idx_low],
        num_resonators=len(zs[y_idx_low]),
        smooth_sigma=config.find_peaks_conf_low.smooth_sigma,
        distance=config.find_peaks_conf_low.distance,
        prominence=config.find_peaks_conf_low.prominence,
    )
    return [
        Peak(peak_idx, y_idx_low, prominence)
        for peak_idx, prominence in zip(peak_xs, prominences, strict=False)
    ]


def _most_prominent_peaks(peaks: Sequence[Peak], count: int) -> list[Peak]:
    """Keep the ``count`` most prominent peaks, sorted by x (same order as ``_detect_peaks``)."""
    ranked = sorted(peaks, key=lambda peak: (peak.prominence, peak.x), reverse=True)
    return sorted(ranked[:count], key=attrgetter("x"))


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
