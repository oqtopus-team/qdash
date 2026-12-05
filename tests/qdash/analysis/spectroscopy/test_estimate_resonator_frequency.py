from qdash.analysis.spectroscopy import BareShiftBoundary
from qdash.analysis.spectroscopy.estimate_resonator_frequency import (
    MIN_BARE_SHIFT_X_SPAN,
    ComposeResonancesConfig,
    EstimateResonatorFrequencyConfig,
    GroupResonancesConfig,
    Peak,
    PeakGroup,
    Resonance,
    _diverse_resonance_score,
    _needs_diverse_reselection,
    _refine_high_power_only_resonance_x,
    _select_diverse_resonances,
    _select_local_resonance,
    _select_resonances,
    estimate_local_bare_shift_boundary,
    estimate_optimal_powers,
)
from qdash.analysis.spectroscopy.mux import (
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
