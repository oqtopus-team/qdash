"""Scoring and selection of resonance candidates."""

from __future__ import annotations

import itertools
from operator import attrgetter
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from collections.abc import Sequence


import numpy as np

from qdash_qubex.analysis.spectroscopy.estimate_resonator_frequency.detection import (
    _compose_resonances,
    _group_resonances,
)
from qdash_qubex.analysis.spectroscopy.estimate_resonator_frequency.models import (
    MIN_BARE_SHIFT_X_SPAN,
    EstimateResonatorFrequencyConfig,
    Peak,
    PeakGroup,
    Resonance,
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


def _split_purcell_filters(
    resonances: Sequence[Resonance], x_distance_max: int
) -> tuple[list[Resonance], list[Resonance]]:
    """Separate Purcell filters from resonance candidates; return (kept, filters).

    A readout resonator is nonlinear: with readout power it either bare-shifts
    or punches out, so its high-power group shifts or ends below the strongest
    power row. A Purcell filter is linear: it stays put up to that row. A
    power-invariant resonance within ``x_distance_max`` of a power-dependent
    one is that resonator's filter. A power-invariant resonance with no such
    neighbor is kept, so chips without filters, or a resonator whose qubit
    barely shifts it, still rank.
    """
    top_ys = [res.high_power_top_y for res in resonances if res.high_power_top_y is not None]
    if not top_ys:
        return list(resonances), []
    y_top = max(top_ys)

    def is_shifting(resonance: Resonance) -> bool:
        return resonance.high_power_x_span >= MIN_BARE_SHIFT_X_SPAN

    power_dependent = [
        res
        for res in resonances
        if res.high_power_top_y is not None and (is_shifting(res) or res.high_power_top_y < y_top)
    ]
    kept: list[Resonance] = []
    filters: list[Resonance] = []
    for resonance in resonances:
        is_power_invariant = resonance.high_power_top_y == y_top and not is_shifting(resonance)
        if is_power_invariant and any(
            abs(resonance.x - neighbor.x) <= x_distance_max for neighbor in power_dependent
        ):
            filters.append(resonance)
        else:
            kept.append(resonance)
    return kept, filters


def _demote_purcell_filters(
    resonances: Sequence[Resonance], num_resonators: int, x_distance_max: int
) -> list[Resonance]:
    """Drop likely Purcell filters only while ``num_resonators`` candidates remain.

    A stationary resonance next to a shifting one may be a genuine resonator on
    a chip without filters, so when too few candidates are left the strongest
    demoted ones are restored to fill the shortfall.
    """
    kept, filters = _split_purcell_filters(resonances, x_distance_max)
    shortfall = num_resonators - len(kept)
    if shortfall <= 0:
        return kept
    restored = sorted(filters, key=attrgetter("score"), reverse=True)[:shortfall]
    return [*kept, *restored]


def _select_resonances(
    peak_groups: Sequence[PeakGroup],
    low_power_peaks: Sequence[Peak],
    config: EstimateResonatorFrequencyConfig,
    reserve_low_power_peaks: Sequence[Peak] = (),
) -> tuple[list[Resonance], list[Resonance]]:
    """Compose, group and rank resonances; return (selected, rejected)."""
    composed = _compose_resonances(
        peak_groups,
        low_power_peaks,
        config.compose_resonances_conf.x_distance_max,
        config.compose_resonances_conf.x_backward_max,
        reserve_low_power_peaks,
    )
    resonator_candidates = _demote_purcell_filters(
        composed,
        config.num_resonators,
        config.group_resonances_conf.purcell_filter_x_distance_max,
    )

    selected: list[Resonance] = []
    rejected: list[Resonance] = []
    candidates: list[Resonance] = []
    for res_group in _group_resonances(
        resonator_candidates, config.group_resonances_conf.x_distance_max
    ):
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
