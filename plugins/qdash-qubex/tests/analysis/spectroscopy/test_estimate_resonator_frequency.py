import numpy as np
import pytest

from qdash_qubex.analysis.spectroscopy import BareShiftBoundary
from qdash_qubex.analysis.spectroscopy.estimate_resonator_frequency import (
    MIN_BARE_SHIFT_X_SPAN,
    ComposeResonancesConfig,
    EstimateResonatorFrequencyConfig,
    GroupResonancesConfig,
    Peak,
    PeakGroup,
    Resonance,
    _compose_resonances,
    _diverse_resonance_score,
    _needs_diverse_reselection,
    _refine_high_power_only_resonance_x,
    _select_diverse_resonances,
    _select_local_resonance,
    _select_resonances,
    _split_purcell_filters,
    estimate_local_bare_shift_boundary,
    estimate_optimal_powers,
    estimate_resonator_frequency,
)
from qdash_qubex.analysis.spectroscopy.mux import (
    guess_sorted_slots_for_partial_mux,
    peak_positions_from_assignment_order,
    qid_for_sorted_slot,
    resolve_resonator_assignment_order,
    resonator_assignment_order_from_pattern,
)


def test_estimate_optimal_powers_uses_offset_below_local_low_power() -> None:
    ys = [-60.0, -55.0, -50.0, -45.0, -40.0, -35.0, -30.0, -25.0]
    resonance = Resonance(high_power_peaks=None, low_power_peak=Peak(x=10, y=6, prominence=1.0))

    local_boundary = estimate_local_bare_shift_boundary(ys, resonance)
    optimal_powers = estimate_optimal_powers(
        ys,
        [local_boundary],
        minimum_usable_power=-40.0,
    )

    assert local_boundary.low_power == -30.0
    assert optimal_powers == [-35.0]


def test_estimate_optimal_powers_rounds_boundary_offset_to_nearest_grid_point() -> None:
    ys = [-60.0, -55.0, -50.0, -45.0, -40.0, -35.0, -30.0, -25.0]
    local_boundary = BareShiftBoundary(
        high_power_min=-20.0,
        high_power_max=0.0,
        low_power=-25.0,
    )

    optimal_powers = estimate_optimal_powers(
        ys,
        [local_boundary],
        minimum_usable_power=-40.0,
    )

    assert optimal_powers == [-30.0]


def test_estimate_optimal_powers_does_not_go_below_minimum_usable_power() -> None:
    ys = [-60.0, -55.0, -50.0, -45.0, -40.0, -35.0, -30.0, -25.0]
    local_boundary = BareShiftBoundary(
        high_power_min=-25.0,
        high_power_max=0.0,
        low_power=-30.0,
    )

    optimal_powers = estimate_optimal_powers(
        ys,
        [local_boundary],
        minimum_usable_power=-30.0,
    )

    assert optimal_powers == [-30.0]


def test_estimate_optimal_powers_caps_unresolved_local_boundary_to_fallback() -> None:
    ys = [-60.0, -55.0, -50.0, -45.0, -40.0, -35.0, -30.0, -25.0, -20.0, -5.0, 0.0]
    local_boundary = BareShiftBoundary(low_power=0.0, high_power_min=None, high_power_max=None)

    optimal_powers = estimate_optimal_powers(
        ys,
        [local_boundary],
        minimum_usable_power=-40.0,
        fallback_low_power=-20.0,
    )

    assert optimal_powers == [-25.0]


def test_estimate_optimal_powers_ignores_fallback_for_resolved_local_boundary() -> None:
    ys = [-60.0, -55.0, -50.0, -45.0, -40.0, -35.0, -30.0, -25.0, -20.0, -15.0, -10.0]
    local_boundary = BareShiftBoundary(low_power=-15.0, high_power_min=-10.0, high_power_max=0.0)

    optimal_powers = estimate_optimal_powers(
        ys,
        [local_boundary],
        minimum_usable_power=-40.0,
        fallback_low_power=-20.0,
    )

    assert optimal_powers == [-20.0]


def test_estimate_optimal_powers_without_fallback_keeps_unresolved_low_power() -> None:
    ys = [-60.0, -55.0, -50.0, -45.0, -40.0, -35.0, -30.0, -25.0, -20.0, -5.0, 0.0]
    local_boundary = BareShiftBoundary(low_power=0.0, high_power_min=None, high_power_max=None)

    optimal_powers = estimate_optimal_powers(ys, [local_boundary], minimum_usable_power=-40.0)

    assert optimal_powers == [-5.0]


def test_resonance_score_prefers_wider_high_power_x_span() -> None:
    narrow = Resonance(
        high_power_peaks=PeakGroup(
            [
                Peak(x=10, y=4, prominence=1.0),
                Peak(x=11, y=5, prominence=1.0),
            ]
        ),
        low_power_peak=Peak(x=10, y=2, prominence=1.0),
    )
    wide = Resonance(
        high_power_peaks=PeakGroup(
            [
                Peak(x=20, y=4, prominence=1.0),
                Peak(x=24, y=5, prominence=1.0),
            ]
        ),
        low_power_peak=Peak(x=20, y=2, prominence=1.0),
    )

    assert wide.high_power_x_span == 4.0
    assert narrow.high_power_x_span == 1.0
    assert wide.score > narrow.score


def test_resonance_x_uses_representative_x_when_present() -> None:
    resonance = Resonance(
        high_power_peaks=PeakGroup([Peak(x=10, y=4, prominence=1.0)]),
        low_power_peak=None,
        representative_x=13,
    )

    assert resonance.x == 13


def test_select_local_resonance_prefers_adjacent_low_power_candidate_with_stronger_high_power() -> (
    None
):
    high_only = Resonance(
        high_power_peaks=PeakGroup(
            [Peak(x=10, y=4, prominence=0.5), Peak(x=10, y=5, prominence=0.4)]
        ),
        low_power_peak=None,
    )
    adjacent_low = Resonance(
        high_power_peaks=PeakGroup(
            [Peak(x=11, y=4, prominence=0.9), Peak(x=11, y=5, prominence=0.8)]
        ),
        low_power_peak=Peak(x=11, y=3, prominence=0.3),
    )

    selected, rejected = _select_local_resonance([high_only, adjacent_low])

    assert selected is adjacent_low
    assert rejected == [high_only]


def test_select_resonances_refills_with_non_overlapping_candidate() -> None:
    config = EstimateResonatorFrequencyConfig(
        num_resonators=2,
        compose_resonances_conf=ComposeResonancesConfig(x_distance_max=25, x_backward_max=2),
        group_resonances_conf=GroupResonancesConfig(x_distance_max=25),
    )
    peak_groups = [
        PeakGroup([Peak(x=10, y=4, prominence=0.9)]),
        PeakGroup([Peak(x=12, y=4, prominence=0.8)]),
        PeakGroup([Peak(x=60, y=4, prominence=0.7)]),
    ]
    low_power_peaks: list[Peak] = []

    selected, rejected = _select_resonances(peak_groups, low_power_peaks, config)

    assert [resonance.x for resonance in selected] == [10, 60]
    assert [resonance.x for resonance in rejected] == [12]


def test_refine_high_power_only_resonance_x_sets_representative_x_from_stronger_upper_row_signal() -> (
    None
):
    resonance = Resonance(
        high_power_peaks=PeakGroup([Peak(x=2, y=2, prominence=1.0)]),
        low_power_peak=None,
    )
    zs = [
        [0.0, 0.0, 0.0, 0.0, 8.0],
        [0.0, 0.0, 0.0, 6.0, 0.0],
        [0.0, 0.0, 5.0, 0.0, 0.0],
    ]

    refined = _refine_high_power_only_resonance_x(
        resonance,
        zs,
        y_idx_high_min=0,
        x_distance_max=2,
    )

    assert refined.representative_x == 4
    assert refined.x == 4
    assert refined.complementary_peaks[-1] == Peak(x=4, y=0, prominence=8.0)


def test_select_diverse_resonances_rebalances_weak_right_edge_with_left_candidate() -> None:
    left_edge = Resonance(
        high_power_peaks=PeakGroup(
            [Peak(x=10, y=4, prominence=0.2), Peak(x=22, y=5, prominence=0.3)]
        ),
        low_power_peak=Peak(x=10, y=2, prominence=0.1),
    )
    middle_a = Resonance(
        high_power_peaks=PeakGroup([Peak(x=40, y=4, prominence=0.9)]),
        low_power_peak=Peak(x=40, y=3, prominence=0.4),
    )
    middle_b = Resonance(
        high_power_peaks=PeakGroup([Peak(x=60, y=4, prominence=0.9)]),
        low_power_peak=Peak(x=60, y=3, prominence=0.4),
    )
    middle_c = Resonance(
        high_power_peaks=PeakGroup([Peak(x=80, y=4, prominence=0.9)]),
        low_power_peak=Peak(x=80, y=3, prominence=0.4),
    )
    weak_right_edge = Resonance(
        high_power_peaks=PeakGroup([Peak(x=100, y=4, prominence=0.7)]),
        low_power_peak=Peak(x=100, y=3, prominence=0.4),
    )

    selected, rejected = _select_diverse_resonances(
        [left_edge, middle_a, middle_b, middle_c, weak_right_edge],
        num_resonators=4,
        x_distance_max=25,
    )

    assert [resonance.x for resonance in selected] == [10, 40, 60, 80]
    assert rejected == [weak_right_edge]


def _shifting_resonator(x: int, shift: int, *, adjacent_low_power: bool = True) -> Resonance:
    """Readout resonator whose high-power peaks move ``shift`` bins with readout power."""
    return Resonance(
        high_power_peaks=PeakGroup(
            [Peak(x=x, y=4, prominence=0.5), Peak(x=x + shift, y=6, prominence=0.6)]
        ),
        low_power_peak=Peak(x=x, y=3 if adjacent_low_power else 1, prominence=0.3),
    )


def _purcell_filter(x: int) -> Resonance:
    """Sharp, prominent dip that stays put across readout power."""
    return Resonance(
        high_power_peaks=PeakGroup(
            [Peak(x=x, y=4, prominence=2.0), Peak(x=x + 1, y=6, prominence=2.5)]
        ),
        low_power_peak=Peak(x=x, y=3, prominence=1.5),
    )


def test_diverse_score_ranks_bare_shift_above_sharp_non_shifting_purcell_filter() -> None:
    resonator = _shifting_resonator(140, shift=8, adjacent_low_power=False)
    purcell_filter = _purcell_filter(120)

    assert purcell_filter.has_adjacent_low_power_peak
    assert purcell_filter.high_power_prominence > resonator.high_power_prominence
    assert _diverse_resonance_score(resonator) > _diverse_resonance_score(purcell_filter)


def test_diverse_score_without_bare_shift_falls_back_to_adjacency_and_prominence() -> None:
    non_adjacent = Resonance(
        high_power_peaks=PeakGroup([Peak(x=10, y=4, prominence=3.0)]),
        low_power_peak=Peak(x=10, y=1, prominence=0.3),
    )
    adjacent = Resonance(
        high_power_peaks=PeakGroup([Peak(x=40, y=4, prominence=0.5)]),
        low_power_peak=Peak(x=40, y=3, prominence=0.3),
    )

    assert non_adjacent.high_power_x_span < MIN_BARE_SHIFT_X_SPAN
    assert _diverse_resonance_score(adjacent) > _diverse_resonance_score(non_adjacent)


def test_select_diverse_resonances_keeps_shifting_resonator_over_purcell_filter() -> None:
    resonators = [_shifting_resonator(x, shift=7) for x in (10, 50, 90)]
    purcell_filter = _purcell_filter(120)
    weak_resonator = _shifting_resonator(140, shift=8, adjacent_low_power=False)

    selected, rejected = _select_diverse_resonances(
        [*resonators, purcell_filter, weak_resonator],
        num_resonators=4,
        x_distance_max=25,
    )

    assert [resonance.x for resonance in selected] == [10, 50, 90, 140]
    assert rejected == [purcell_filter]


def _bare_shifting_group(x: int, shifts: list[int], y_bottom: int) -> PeakGroup:
    """High-power group whose peak moves left by ``shifts`` bins row by row from ``y_bottom``."""
    return PeakGroup(
        [Peak(x=x - shift, y=y_bottom + i, prominence=1.0) for i, shift in enumerate(shifts)]
    )


def _mux_with_weak_bare_shifting_resonator() -> tuple[list[PeakGroup], list[Peak], Peak, Peak]:
    """Resonator at x=239 whose low-power dip is weak; a static dip sits 59 bins from its group."""
    low_y = 7
    weak_low_power_peak = Peak(x=239, y=low_y, prominence=0.08)
    static_peak = Peak(x=288, y=low_y, prominence=0.17)
    peak_groups = [
        _bare_shifting_group(60, [0, 5, 10], y_bottom=9),
        _bare_shifting_group(229, [0, 9, 16], y_bottom=10),
        _bare_shifting_group(302, [0, 2, 6], y_bottom=8),
        _bare_shifting_group(399, [0, 6, 11], y_bottom=10),
    ]
    low_power_peaks = [
        Peak(x=61, y=low_y, prominence=0.12),
        static_peak,
        Peak(x=302, y=low_y, prominence=0.66),
        Peak(x=399, y=low_y, prominence=0.2),
    ]
    return peak_groups, low_power_peaks, weak_low_power_peak, static_peak


def test_compose_resonances_does_not_pair_group_with_distant_static_peak() -> None:
    peak_groups, low_power_peaks, _, static_peak = _mux_with_weak_bare_shifting_resonator()

    resonances = _compose_resonances(
        peak_groups, low_power_peaks, x_distance_max=25, x_backward_max=2
    )

    shifting = next(res for res in resonances if res.high_power_peaks is peak_groups[1])
    assert shifting.low_power_peak is None
    assert any(
        res.low_power_peak == static_peak and res.high_power_peaks is None for res in resonances
    )


def test_compose_resonances_rescues_weak_low_power_peak_for_unpaired_group() -> None:
    peak_groups, low_power_peaks, weak_peak, _ = _mux_with_weak_bare_shifting_resonator()

    resonances = _compose_resonances(
        peak_groups,
        low_power_peaks,
        x_distance_max=25,
        x_backward_max=2,
        reserve_low_power_peaks=[*low_power_peaks, weak_peak],
    )

    shifting = next(res for res in resonances if res.high_power_peaks is peak_groups[1])
    assert shifting.low_power_peak == weak_peak
    assert shifting.x == weak_peak.x


def test_select_resonances_keeps_bare_shifting_resonator_over_distant_static_peak() -> None:
    peak_groups, low_power_peaks, weak_peak, static_peak = _mux_with_weak_bare_shifting_resonator()

    selected, rejected = _select_resonances(
        peak_groups,
        low_power_peaks,
        EstimateResonatorFrequencyConfig(),
        reserve_low_power_peaks=[*low_power_peaks, weak_peak],
    )

    assert [resonance.x for resonance in selected] == [61, 239, 302, 399]
    assert [resonance.x for resonance in rejected] == [static_peak.x]


def _resonator_purcell_spectrum(
    resonator_xs: list[int], filter_xs: list[int], ys: list[float], punch_out_power: float
) -> list[list[float]]:
    """Rows of Lorentzian dips: resonators vanish at punch-out, filters never change."""
    x = np.arange(500, dtype=np.float64)

    def dip(center: int, height: float) -> np.ndarray:
        return height / (1.0 + ((x - center) / 1.5) ** 2)

    rows: list[list[float]] = []
    for y in ys:
        row = np.zeros_like(x)
        resonator_height = 1.0 if y < punch_out_power else 0.1
        for center in resonator_xs:
            row += dip(center, resonator_height)
        for center in filter_xs:
            row += dip(center, 1.3)
        rows.append(row.tolist())
    return rows


def test_estimate_resonator_frequency_skips_power_invariant_purcell_filters() -> None:
    resonator_xs = [86, 162, 252, 342]
    filter_xs = [114, 180, 282, 364]
    xs = [9.75 + 0.002 * i for i in range(500)]
    ys = [-60.0 + 5.0 * i for i in range(13)]
    zs = _resonator_purcell_spectrum(resonator_xs, filter_xs, ys, punch_out_power=-5.0)
    config = EstimateResonatorFrequencyConfig().with_boundary(
        BareShiftBoundary(low_power=-35.0, high_power_min=-30.0, high_power_max=0.0)
    )

    selected, rejected, frequencies = estimate_resonator_frequency(xs, ys, zs, config)

    assert [resonance.x for resonance in selected] == resonator_xs
    assert frequencies == [xs[x] for x in resonator_xs]
    assert [resonance.x for resonance in rejected] == filter_xs


@pytest.mark.parametrize("band_start_ghz", [5.75, 9.75], ids=["low-band", "high-band"])
def test_estimate_resonator_frequency_keeps_stationary_resonator_without_purcell_filters(
    band_start_ghz: float,
) -> None:
    # Two genuine resonators 56 MHz apart on a filter-free chip: one bare-shifts
    # from -10 dB, the other stays put. Both must survive when only two are expected.
    x = np.arange(500, dtype=np.float64)
    xs = [band_start_ghz + 0.002 * i for i in range(500)]
    ys = [-60.0 + 5.0 * i for i in range(13)]
    shifting_x, stationary_x = 100, 128
    zs: list[list[float]] = []
    for y in ys:
        shift = max(0, int((y + 15.0) // 5.0)) * 5
        row = 1.0 / (1.0 + ((x - (shifting_x - shift)) / 1.5) ** 2)
        row += 1.0 / (1.0 + ((x - stationary_x) / 1.5) ** 2)
        zs.append(row.tolist())
    config = EstimateResonatorFrequencyConfig(num_resonators=2).with_boundary(
        BareShiftBoundary(low_power=-25.0, high_power_min=-20.0, high_power_max=0.0)
    )

    selected, _, frequencies = estimate_resonator_frequency(xs, ys, zs, config)

    assert [resonance.x for resonance in selected] == [shifting_x, stationary_x]
    assert frequencies == pytest.approx([band_start_ghz + 0.2, band_start_ghz + 0.256])


def test_split_purcell_filters_keeps_power_invariant_resonance_without_nonlinear_neighbor() -> None:
    punched_out = Resonance(
        high_power_peaks=PeakGroup([Peak(x=100, y=8, prominence=1.0)]),
        low_power_peak=Peak(x=100, y=7, prominence=1.0),
    )
    nearby_filter = Resonance(
        high_power_peaks=PeakGroup([Peak(x=125, y=y, prominence=1.3) for y in range(8, 13)]),
        low_power_peak=Peak(x=125, y=7, prominence=1.3),
    )
    distant_linear = Resonance(
        high_power_peaks=PeakGroup([Peak(x=300, y=y, prominence=1.0) for y in range(8, 13)]),
        low_power_peak=Peak(x=300, y=7, prominence=1.0),
    )

    kept, filters = _split_purcell_filters(
        [punched_out, nearby_filter, distant_linear], x_distance_max=30
    )

    assert kept == [punched_out, distant_linear]
    assert filters == [nearby_filter]


def test_needs_diverse_reselection_for_weak_non_adjacent_resonance() -> None:
    weak_non_adjacent = Resonance(
        high_power_peaks=PeakGroup([Peak(x=10, y=5, prominence=0.3)]),
        low_power_peak=Peak(x=20, y=2, prominence=0.2),
    )

    assert _needs_diverse_reselection([weak_non_adjacent])


def test_guess_sorted_slots_for_partial_mux_assigns_large_gap_missing_slot() -> None:
    xs = [float(i) for i in range(100)]

    slots, mode = guess_sorted_slots_for_partial_mux(xs, [10.0, 50.0, 60.0])

    assert slots == [0, 2, 3]
    assert mode == "slot1-missing-large-left-gap"


def test_peak_positions_from_assignment_order_supports_16q_layout() -> None:
    peak_positions = peak_positions_from_assignment_order([0, 3, 1, 2])

    assert peak_positions == {0: 0, 3: 1, 1: 2, 2: 3}
    assert qid_for_sorted_slot(2, 0, peak_positions) == 8
    assert qid_for_sorted_slot(2, 1, peak_positions) == 11
    assert qid_for_sorted_slot(2, 2, peak_positions) == 9
    assert qid_for_sorted_slot(2, 3, peak_positions) == 10


def test_resonator_assignment_order_from_named_patterns() -> None:
    assert resonator_assignment_order_from_pattern("default") == (3, 0, 2, 1)
    assert resonator_assignment_order_from_pattern("16q") == (0, 3, 1, 2)
    assert resolve_resonator_assignment_order() == (3, 0, 2, 1)
