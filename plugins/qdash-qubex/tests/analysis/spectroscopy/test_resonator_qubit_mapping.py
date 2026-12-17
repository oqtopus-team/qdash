"""Tests for resonator-to-qubit mapping analysis."""

import functools
import math
from collections.abc import Callable
from typing import Any

import numpy as np
import plotly.graph_objects as go
import pytest

from qdash_qubex.analysis.spectroscopy import (
    DEFAULT_MIN_RESPONSE_SCORE,
    MultiPowerMappingResult,
    ResonatorCandidate,
    ResonatorQubitMappingResult,
    create_mapping_grid_figure,
    detect_telegraph_columns,
    measured_cells,
    score_1d_spectroscopy_trace,
    score_mapping_grid,
    score_mapping_grid_multi_power,
    solve_resonator_qubit_mapping,
    solve_resonator_qubit_mapping_multi_power,
    withheld_mapped_qids,
)
from qdash_qubex.analysis.spectroscopy import (
    resonator_qubit_mapping_multi_power as mapping_multi_power,
)
from qdash_qubex.analysis.spectroscopy.resonator_qubit_mapping import (
    _TELEGRAPH_MIN_DIFF_SIGMA,
    PHASE_NOISE_FLOOR,
    _estimate_trace_noise_scale,
    _trace_noise_scales,
    _wrap_phase,
)

FREQUENCIES = np.arange(3.0, 5.75, 0.02)
QIDS = ["0", "1", "2", "3"]


def _candidates(count: int = 4) -> list[ResonatorCandidate]:
    return [
        ResonatorCandidate(
            candidate_index=index,
            source_qid=str(index),
            frequency=10.0 + 0.05 * index,
            readout_amplitude=0.1 + 0.01 * index,
            optimal_power=-20.0 - index,
        )
        for index in range(count)
    ]


def _noise(seed: int, sigma: float = 0.02) -> np.ndarray:
    return np.random.default_rng(seed).normal(0.0, sigma, FREQUENCIES.size)


def _line(center: float, height: float, width: float = 0.05) -> np.ndarray:
    return height / (1.0 + ((FREQUENCIES - center) / width) ** 2)


# ---------------------------------------------------------------------------
# score_1d_spectroscopy_trace
# ---------------------------------------------------------------------------


def test_noise_trace_scores_near_zero() -> None:
    score = score_1d_spectroscopy_trace(FREQUENCIES, _noise(1))

    assert 0.0 <= score < 2.0


@pytest.mark.parametrize("sign", [1.0, -1.0])
def test_response_scores_high_for_peaks_and_dips(sign: float) -> None:
    trace = _noise(2) + sign * _line(4.2, 0.5)

    assert score_1d_spectroscopy_trace(FREQUENCIES, trace) > 50.0


def test_score_is_independent_of_phase_wrapping() -> None:
    trace = _noise(3) + _line(4.2, 0.5)
    wrapped = (trace + np.pi + np.pi) % (2 * np.pi) - np.pi  # shift baseline to +/-pi

    assert score_1d_spectroscopy_trace(FREQUENCIES, wrapped) == pytest.approx(
        score_1d_spectroscopy_trace(FREQUENCIES, trace), rel=1e-6
    )


def test_broad_response_outscores_single_spike_of_same_height() -> None:
    spike = _noise(4).copy()
    spike[50] += 0.5

    assert score_1d_spectroscopy_trace(
        FREQUENCIES, _noise(4) + _line(4.0, 0.5)
    ) > score_1d_spectroscopy_trace(FREQUENCIES, spike)


def test_score_ignores_non_finite_points() -> None:
    trace = _noise(5) + _line(4.2, 0.5)
    corrupted = trace.copy()
    corrupted[::10] = np.nan
    corrupted[5] = np.inf

    score = score_1d_spectroscopy_trace(FREQUENCIES, corrupted)

    assert math.isfinite(score)
    assert score > 30.0


def test_flat_short_and_all_nan_traces_score_zero() -> None:
    assert score_1d_spectroscopy_trace(FREQUENCIES, np.zeros_like(FREQUENCIES)) == 0.0
    assert score_1d_spectroscopy_trace([1.0, 2.0], [0.0, 1.0]) == 0.0
    assert score_1d_spectroscopy_trace(FREQUENCIES, np.full_like(FREQUENCIES, np.nan)) == 0.0


def test_zero_mad_uses_fixed_noise_floor_so_broad_responses_win() -> None:
    def plateau(width: int) -> np.ndarray:
        trace = np.zeros(138)
        trace[40 : 40 + width] = 1.0
        return trace

    x = np.linspace(3.0, 5.74, 138)
    scores = [score_1d_spectroscopy_trace(x, plateau(width)) for width in (3, 14, 28)]

    assert scores[0] < scores[1] < scores[2]
    assert min(scores) > 100 * DEFAULT_MIN_RESPONSE_SCORE
    assert score_1d_spectroscopy_trace(x, np.zeros(138)) == 0.0


def test_deviation_below_noise_floor_scores_zero() -> None:
    trace = np.zeros_like(FREQUENCIES)
    trace[40:43] = 1e-4  # far below PHASE_NOISE_FLOOR

    assert score_1d_spectroscopy_trace(FREQUENCIES, trace) == 0.0


def test_score_rejects_mismatched_lengths() -> None:
    with pytest.raises(ValueError, match="same length"):
        score_1d_spectroscopy_trace([1.0, 2.0, 3.0], [0.0, 1.0])


def test_broad_response_covering_half_sweep_outscores_narrow_crosstalk_spike() -> None:
    # A broad power-broadened response covering ~45% of the sweep used to inflate
    # per-trace MAD and lose to a 3-point crosstalk spike on a quiet trace.
    broad = _noise(10, sigma=0.025).copy()
    broad[20:82] = (broad[20:82] + 3.0 + np.pi) % (2 * np.pi) - np.pi  # wraps near +/-pi

    crosstalk = _noise(11, sigma=0.025).copy()
    crosstalk[90:93] -= 2.8

    assert score_1d_spectroscopy_trace(FREQUENCIES, broad) > 5.0 * score_1d_spectroscopy_trace(
        FREQUENCIES, crosstalk
    )


@pytest.mark.parametrize("index", [0, 60, -1])
def test_despike_suppresses_isolated_single_point_spike(index: int) -> None:
    spike = _noise(12, sigma=0.02).copy()
    spike[index] += 3.0

    despiked = score_1d_spectroscopy_trace(FREQUENCIES, spike, despike=True)
    raw = score_1d_spectroscopy_trace(FREQUENCIES, spike, despike=False)

    assert despiked < DEFAULT_MIN_RESPONSE_SCORE
    assert raw > 100.0


def test_despike_preserves_multi_point_boundary_response() -> None:
    trace = np.zeros_like(FREQUENCIES)
    trace[:3] = 1.0

    assert score_1d_spectroscopy_trace(FREQUENCIES, trace, despike=True) > 100.0


def test_score_mapping_grid_uses_per_column_noise_floor() -> None:
    # Candidate 0 is quiet (sigma=0.02), candidate 1 is noisier (sigma=0.08).
    # Q0 has a broad wrapped response on C0; Q1 has a broad response on C1;
    # Q0 also sees a narrow 2-point crosstalk dip on C1.
    q0_c0 = _noise(20, sigma=0.02).copy()
    q0_c0[25:85] = (q0_c0[25:85] + 2.9 + np.pi) % (2 * np.pi) - np.pi
    q0_c1 = _noise(21, sigma=0.08).copy()
    q0_c1[70:72] -= 2.0

    q1_c0 = _noise(22, sigma=0.02).copy()
    q1_c0[80] -= 2.8  # single-point crosstalk spike
    q1_c1 = _noise(23, sigma=0.08).copy()
    q1_c1[40:80] -= 2.4

    scores = score_mapping_grid(FREQUENCIES, [[q0_c0, q0_c1], [q1_c0, q1_c1]])
    result = solve_resonator_qubit_mapping(scores, ["0", "1"], _candidates(2))

    assert result.mapped_qids == ("0", "1")
    assert result.outcomes["0"].candidate_position == 0
    assert result.outcomes["1"].candidate_position == 1
    assert scores[1, 0] < DEFAULT_MIN_RESPONSE_SCORE
    assert scores[0, 0] > 10.0 * scores[0, 1]
    assert scores[1, 1] > 5.0 * scores[0, 1]


def test_quiet_high_power_crosstalk_does_not_outweigh_broad_low_power_response() -> None:
    # MUX09 Q39 failure mode: C0 is read out at low power (sigma=0.05) and shows a
    # broad power-broadened response; C1 is read out at high power (sigma=0.01) and
    # shows only two narrow multi-point crosstalk spikes. Normalizing each column
    # by its own noise scale gave C1 a 5x per-point weight and an ambiguous mapping.
    target_c0 = _noise(90, sigma=0.05).copy()
    target_c0[40:95] += 2.0
    target_c1 = _noise(91, sigma=0.01).copy()
    target_c1[30:34] += 3.0
    target_c1[100:103] -= 3.0
    other_c0 = _noise(92, sigma=0.05)
    other_c1 = _noise(93, sigma=0.01)

    scores = score_mapping_grid(FREQUENCIES, [[target_c0, target_c1], [other_c0, other_c1]])
    result = solve_resonator_qubit_mapping(scores, ["0", "1"], _candidates(2))

    outcome = result.outcomes["0"]
    assert outcome.status == "mapped"
    assert outcome.candidate_position == 0
    assert outcome.margin_ratio >= 4.0
    assert scores[1, 0] < DEFAULT_MIN_RESPONSE_SCORE
    assert result.outcomes["1"].status == "no_response"


def test_score_mapping_grid_matches_per_column_scoring_for_equal_noise_scales() -> None:
    # Identical traces per row give every column the same shared noise scale, so the
    # grid-scale normalization must reduce to plain per-column scoring.
    response = _noise(100) + _line(4.0, 1.5)
    quiet = _noise(101)
    grid = [[response, response, quiet], [quiet, quiet, response]]

    scores = score_mapping_grid(FREQUENCIES, grid)

    trace_scales = [_estimate_trace_noise_scale(response), _estimate_trace_noise_scale(quiet)]
    column_scale = float(np.percentile(trace_scales, 25))
    expected = [
        [score_1d_spectroscopy_trace(FREQUENCIES, trace, noise_scale=column_scale) for trace in row]
        for row in grid
    ]
    np.testing.assert_allclose(scores, expected)


def _telegraph(seed: int, offset: float = 0.0) -> np.ndarray:
    # 2 of every 5 bins sit 2-3 rad above the baseline: the baseline holds the
    # majority (small MAD) while 4 of 5 adjacent pairs jump (large diff sigma).
    rng = np.random.default_rng(seed)
    high = np.resize([True, False, True, False, False], FREQUENCIES.size)
    jumps = np.where(high, rng.uniform(2.0, 3.0, FREQUENCIES.size), 0.0)
    return _wrap_phase(_noise(seed) + jumps + offset)


def _mux_with_column3(column3: list[np.ndarray]) -> list[list[np.ndarray]]:
    # Qubits 0-2 respond on candidates 0-2; column 3 is supplied per row.
    return [
        [
            _noise(10 * row + column) + (_line(3.6 + 0.6 * row, 2.0) if row == column else 0.0)
            for column in range(3)
        ]
        + [column3[row]]
        for row in range(4)
    ]


@pytest.mark.parametrize("offset", [0.0, np.pi], ids=["baseline-0", "wrapped-pi"])
def test_telegraph_column_is_suppressed_and_other_qubits_map(offset: float) -> None:
    # a2-dev MUX03: a bimodal readout column scored 1000+ in several rows and
    # made the whole MUX ambiguous.
    column3 = [_telegraph(60 + row, offset) for row in range(3)]
    column3.append(_wrap_phase(_noise(63) + offset))
    if offset:
        assert np.max(np.abs(column3[0])) > 3.0

    scores = score_mapping_grid(FREQUENCIES, _mux_with_column3(column3))
    result = solve_resonator_qubit_mapping(scores, QIDS, _candidates())

    np.testing.assert_array_equal(scores[:, 3], 0.0)
    assert result.mapped_qids == ("0", "1", "2")
    assert [result.outcomes[qid].candidate_position for qid in QIDS[:3]] == [0, 1, 2]
    assert result.outcomes["3"].status == "no_response"


def test_low_snr_gaussian_column_is_not_suppressed() -> None:
    column3 = [_noise(70 + row, sigma=0.45) for row in range(4)]
    column3[3] = column3[3] + _line(4.8, 2.5, width=0.3)
    for trace in column3[:3]:
        mad_sigma, diff_sigma = _trace_noise_scales(trace)
        assert diff_sigma > _TELEGRAPH_MIN_DIFF_SIGMA
        assert diff_sigma / mad_sigma < 1.5

    scores = score_mapping_grid(FREQUENCIES, _mux_with_column3(column3))
    result = solve_resonator_qubit_mapping(scores, QIDS, _candidates())

    assert result.mapped_qids == tuple(QIDS)
    assert [result.outcomes[qid].candidate_position for qid in QIDS] == [0, 1, 2, 3]


def test_single_telegraph_row_does_not_suppress_column() -> None:
    column3 = [_telegraph(80), _noise(81), _noise(82), _noise(83) + _line(4.8, 2.0)]

    scores = score_mapping_grid(FREQUENCIES, _mux_with_column3(column3))

    assert scores[0, 3] > DEFAULT_MIN_RESPONSE_SCORE
    assert scores[3, 3] > DEFAULT_MIN_RESPONSE_SCORE


def test_single_row_grid_is_not_suppressed() -> None:
    scores = score_mapping_grid(FREQUENCIES, [[_telegraph(90), _noise(91) + _line(4.0, 2.0)]])

    assert scores[0, 0] > DEFAULT_MIN_RESPONSE_SCORE
    assert scores[0, 1] > DEFAULT_MIN_RESPONSE_SCORE


def test_flat_dead_column_is_not_treated_as_telegraph() -> None:
    dead = np.zeros(FREQUENCIES.size)
    assert _trace_noise_scales(dead) == (PHASE_NOISE_FLOOR, PHASE_NOISE_FLOOR)

    scores = score_mapping_grid(FREQUENCIES, _mux_with_column3([dead] * 4))
    result = solve_resonator_qubit_mapping(scores, QIDS, _candidates())

    np.testing.assert_array_equal(scores[:, 3], 0.0)
    assert result.mapped_qids == ("0", "1", "2")


def test_detect_telegraph_columns_matches_suppressed_score_columns() -> None:
    telegraph_grid = _mux_with_column3([_telegraph(170 + row) for row in range(4)])
    low_snr_grid = _mux_with_column3([_noise(180 + row, sigma=0.45) for row in range(4)])

    assert detect_telegraph_columns(FREQUENCIES, telegraph_grid) == [False, False, False, True]
    np.testing.assert_array_equal(score_mapping_grid(FREQUENCIES, telegraph_grid)[:, 3], 0.0)
    assert detect_telegraph_columns(FREQUENCIES, low_snr_grid) == [False] * 4
    assert detect_telegraph_columns(FREQUENCIES, []) == []


def test_trace_noise_scales_match_estimate_trace_noise_scale() -> None:
    for trace in (_noise(95), _noise(96) + _line(4.0, 2.0, width=0.4), _telegraph(97)):
        assert _estimate_trace_noise_scale(trace) == min(_trace_noise_scales(trace))


def test_multi_power_with_one_power_matches_score_mapping_grid() -> None:
    grid = _mux_with_column3([_telegraph(100), _noise(101), _noise(102), _noise(103)])

    np.testing.assert_array_equal(
        score_mapping_grid_multi_power(FREQUENCIES, [grid]), score_mapping_grid(FREQUENCIES, grid)
    )


def test_multi_power_prefers_persistent_response_over_single_power_glitch() -> None:
    def grid(seed: int, glitch: bool) -> list[list[np.ndarray]]:
        response = _noise(seed) + _line(4.0, 1.5)
        other = _noise(seed + 1) + (_line(5.0, 1.5, width=0.06) if glitch else 0.0)
        return [[response, other], [_noise(seed + 2), _noise(seed + 3)]]

    glitched = grid(110, glitch=True)
    single = score_mapping_grid(FREQUENCIES, glitched)
    scores = score_mapping_grid_multi_power(FREQUENCIES, [grid(120, glitch=False), glitched])

    assert single[0, 1] > single[0, 0]
    assert scores[0, 0] > 1.5 * scores[0, 1]


def test_multi_power_suppresses_telegraph_column_at_every_power() -> None:
    grids = [
        _mux_with_column3([_telegraph(130 + 10 * power + row) for row in range(4)])
        for power in range(2)
    ]

    scores = score_mapping_grid_multi_power(FREQUENCIES, grids)
    result = solve_resonator_qubit_mapping(scores, QIDS, _candidates())

    np.testing.assert_array_equal(scores[:, 3], 0.0)
    assert result.mapped_qids == ("0", "1", "2")


def test_multi_power_keeps_weak_response_seen_only_at_high_power() -> None:
    quiet = [_noise(150 + row) for row in range(4)]
    responding = [*quiet[:3], quiet[3] + _line(5.0, 2.0)]
    low_power = _mux_with_column3(quiet)
    high_power = _mux_with_column3(responding)

    scores = score_mapping_grid_multi_power(FREQUENCIES, [low_power, high_power])
    result = solve_resonator_qubit_mapping(scores, QIDS, _candidates())

    assert scores[3, 3] == pytest.approx(score_mapping_grid(FREQUENCIES, high_power)[3, 3] / 2)
    assert result.mapped_qids == tuple(QIDS)
    assert result.outcomes["3"].candidate_position == 3


def test_multi_power_rejects_empty_or_mismatched_power_grids() -> None:
    trace = _noise(160)
    with pytest.raises(ValueError, match="at least one power grid"):
        score_mapping_grid_multi_power(FREQUENCIES, [])
    with pytest.raises(ValueError, match=r"shape \(1, 2\)"):
        score_mapping_grid_multi_power(FREQUENCIES, [[[trace, trace]], [[trace]]])
    with pytest.raises(ValueError, match=r"shape \(1, 2\)"):
        score_mapping_grid_multi_power(FREQUENCIES, [[[trace, trace]], [[trace, trace]] * 2])


PERMUTATION = [1, 0, 3, 2]
QUBIT_CENTERS = [3.6, 4.0, 4.4, 4.8]


def _power_grid(
    seed: int,
    permutation: list[int],
    height: float,
    crosstalk: float = 0.0,
) -> list[list[np.ndarray | None]]:
    """Each qubit responds at its own frequency on its candidate, plus optional crosstalk.

    Crosstalk is a broad response of the same qubit on every other candidate, as
    seen when a saturating drive power couples into every readout resonator.
    """
    return [
        [
            _noise(seed + 4 * row + column)
            + _line(
                QUBIT_CENTERS[row],
                height if column == permutation[row] else crosstalk,
                width=0.15,
            )
            for column in range(4)
        ]
        for row in range(4)
    ]


def _solve_multi_power(
    traces_by_power: list[list[list[np.ndarray | None]]],
    powers: list[float] | None,
) -> MultiPowerMappingResult:
    return solve_resonator_qubit_mapping_multi_power(
        FREQUENCIES, traces_by_power, QIDS, _candidates(), powers=powers
    )


def _positions(result: ResonatorQubitMappingResult) -> list[int | None]:
    return [result.outcomes[qid].candidate_position for qid in QIDS]


def test_multi_power_solver_keeps_mean_mapping_when_it_maps_every_qubit() -> None:
    low = _power_grid(200, PERMUTATION, height=0.5)
    high = _power_grid(300, PERMUTATION, height=1.0)

    selection = _solve_multi_power([low, high], [-15.0, 0.0])

    assert selection.mapping is selection.mean_mapping
    assert selection.selected_power is None
    assert not selection.used_single_power
    assert selection.mapping.mapped_qids == tuple(QIDS)
    np.testing.assert_allclose(
        selection.mapping.score_matrix,
        score_mapping_grid_multi_power(FREQUENCIES, [low, high]),
    )


def test_multi_power_solver_falls_back_to_low_power_when_high_power_crosstalk_saturates() -> None:
    low = _power_grid(400, PERMUTATION, height=0.5)
    high = _power_grid(500, PERMUTATION, height=2.0, crosstalk=1.8)

    selection = _solve_multi_power([low, high], [-15.0, 0.0])

    high_only = solve_resonator_qubit_mapping(
        score_mapping_grid(FREQUENCIES, high), QIDS, _candidates()
    )
    assert high_only.mapped_qids == ()
    assert selection.mean_mapping.mapped_qids == ()
    assert selection.used_single_power
    assert selection.selected_power == -15.0
    assert selection.selected_power_index == 0
    assert selection.mapping.mapped_qids == tuple(QIDS)
    assert _positions(selection.mapping) == PERMUTATION
    np.testing.assert_allclose(selection.mapping.score_matrix, score_mapping_grid(FREQUENCIES, low))


def test_multi_power_solver_keeps_mean_when_low_power_has_no_response() -> None:
    low = _power_grid(600, PERMUTATION, height=0.0)
    high = _power_grid(700, PERMUTATION, height=1.0)

    selection = _solve_multi_power([low, high], [-15.0, 0.0])

    assert selection.selected_power is None
    assert selection.mapping is selection.mean_mapping
    assert _positions(selection.mapping) == PERMUTATION


def test_multi_power_solver_breaks_single_power_ties_by_lowest_power() -> None:
    # The two powers disagree completely, so the mean is ambiguous everywhere and
    # each single power maps every qubit to a different candidate.
    swapped = [2, 3, 0, 1]
    high = _power_grid(800, swapped, height=1.0)
    low = _power_grid(900, PERMUTATION, height=1.0)

    selection = _solve_multi_power([high, low], [0.0, -15.0])

    assert len(selection.mean_mapping.mapped_qids) < len(QIDS)
    assert selection.selected_power == -15.0
    assert selection.selected_power_index == 1
    assert _positions(selection.mapping) == PERMUTATION


def test_multi_power_solver_without_powers_tries_grids_in_input_order() -> None:
    swapped = [2, 3, 0, 1]
    first = _power_grid(800, swapped, height=1.0)
    second = _power_grid(900, PERMUTATION, height=1.0)

    selection = _solve_multi_power([first, second], None)

    assert selection.selected_power is None
    assert selection.selected_power_index == 0
    assert _positions(selection.mapping) == swapped


def test_multi_power_solver_with_one_power_matches_single_solver() -> None:
    grid = _power_grid(1000, PERMUTATION, height=1.0, crosstalk=0.6)

    selection = _solve_multi_power([grid], [0.0])
    direct = solve_resonator_qubit_mapping(
        score_mapping_grid(FREQUENCIES, grid), QIDS, _candidates()
    )

    assert selection.mapping is selection.mean_mapping
    assert selection.selected_power is None
    assert selection.mapping.summary() == direct.summary()


def test_multi_power_solver_rejects_mismatched_powers_and_grids() -> None:
    grid = _power_grid(1100, PERMUTATION, height=1.0)
    with pytest.raises(ValueError, match="one entry per power grid"):
        _solve_multi_power([grid, grid], [0.0])
    with pytest.raises(ValueError, match="at least one power grid"):
        _solve_multi_power([], None)


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
def test_multi_power_solver_rejects_non_finite_powers(bad: float) -> None:
    grid = _power_grid(1200, PERMUTATION, height=1.0)
    with pytest.raises(ValueError, match="powers must be finite"):
        _solve_multi_power([grid, grid], [-15.0, bad])
    with pytest.raises(ValueError, match="powers must be finite"):
        _solve_multi_power([grid], [bad])


def _cell_grid(
    seed: int,
    heights: dict[tuple[int, int], float],
    *,
    crosstalk_row: int | None = None,
    crosstalk: float = 0.0,
) -> list[list[np.ndarray | None]]:
    """Responses of the given ``(row, column)`` heights; ``crosstalk_row`` also hits every cell."""
    return [
        [
            _noise(seed + 4 * row + column)
            + _line(
                QUBIT_CENTERS[row],
                heights.get((row, column), crosstalk if row == crosstalk_row else 0.0),
                width=0.15,
            )
            for column in range(4)
        ]
        for row in range(4)
    ]


def _withhold_off_permutation(mapping: ResonatorQubitMappingResult) -> dict[str, str]:
    """Withhold every qubit mapped away from PERMUTATION, as onto a retained resonator."""
    return {
        qid: "retained by another qubit"
        for row, qid in enumerate(QIDS)
        if qid in mapping.mapped_qids
        and mapping.outcomes[qid].candidate_position != PERMUTATION[row]
    }


def test_multi_power_solver_ranks_powers_by_publishable_qubits_with_withhold() -> None:
    # -35 dB maps all four qubits, but two of them onto resonators other qubits keep, and
    # the average follows it; -15 dB maps three qubits cleanly and misses the fourth.
    low = _cell_grid(1300, {(0, 1): 1.0, (1, 0): 1.0, (2, 2): 1.0, (3, 3): 1.0})
    clean = _cell_grid(1400, {(0, 1): 1.0, (1, 0): 1.0, (2, 3): 1.0})
    traces = [low, clean]
    powers = [-35.0, -15.0]

    by_mapped = solve_resonator_qubit_mapping_multi_power(
        FREQUENCIES, traces, QIDS, _candidates(), powers=powers
    )
    by_publishable = solve_resonator_qubit_mapping_multi_power(
        FREQUENCIES, traces, QIDS, _candidates(), powers=powers, withhold=_withhold_off_permutation
    )

    assert by_mapped.mapping.mapped_qids == tuple(QIDS)
    assert _withhold_off_permutation(by_mapped.mapping).keys() == {"2", "3"}
    assert by_publishable.selected_power == -15.0
    assert by_publishable.mapping.mapped_qids == ("0", "1", "2")
    assert _withhold_off_permutation(by_publishable.mapping) == {}


def test_residual_peel_off_maps_a_qubit_that_responds_only_at_higher_power() -> None:
    # MUX10-like: qubits 1 and 2 map cleanly at -15 dB, but qubit 2's 0 dB crosstalk
    # leaves the 0 dB and averaged matrices ambiguous, so -15 dB is selected. Qubit 0
    # responds only at 0 dB, on its own candidate; qubit 3 is dead (MUX06-like).
    low = _cell_grid(1700, {(1, 0): 1.0, (2, 3): 1.0})
    high = _cell_grid(1800, {(0, 1): 1.7, (1, 0): 2.0}, crosstalk_row=2, crosstalk=3.0)

    selection = solve_resonator_qubit_mapping_multi_power(
        FREQUENCIES, [low, high], QIDS, _candidates(), powers=[-15.0, 0.0]
    )

    low_only = solve_resonator_qubit_mapping(
        score_mapping_grid(FREQUENCIES, low), QIDS, _candidates()
    )
    mapping = selection.mapping
    assert len(selection.mean_mapping.mapped_qids) < len(low_only.mapped_qids)
    assert selection.selected_power == -15.0
    assert low_only.mapped_qids == ("1", "2")
    assert mapping.mapped_qids == ("0", "1", "2")
    assert dict(selection.promoted_power_indices) == {"0": 1}
    assert mapping.outcomes["0"].candidate_position == 1
    assert "at 0 dB" in mapping.outcomes["0"].reason
    np.testing.assert_allclose(mapping.score_matrix[0], score_mapping_grid(FREQUENCIES, high)[0])
    assert mapping.outcomes["0"].score == pytest.approx(mapping.score_matrix[0, 1])
    for qid in ("1", "2", "3"):
        kept, solved = mapping.outcomes[qid], low_only.outcomes[qid]
        assert (kept.status, kept.candidate_position, kept.score, kept.reason) == (
            solved.status,
            solved.candidate_position,
            solved.score,
            solved.reason,
        )
    np.testing.assert_allclose(mapping.score_matrix[1:], low_only.score_matrix[1:])
    assert mapping.outcomes["3"].status == "no_response"


def test_residual_peel_off_keeps_margin_threshold_on_the_residual_submatrix() -> None:
    # Qubit 0 responds equally on both unused candidates at 0 dB, so it stays ambiguous.
    low = _cell_grid(1900, {(1, 0): 1.0, (2, 3): 1.0})
    high = _cell_grid(2000, {(0, 1): 1.7, (0, 2): 1.7, (1, 0): 2.0}, crosstalk_row=2, crosstalk=3.0)

    selection = solve_resonator_qubit_mapping_multi_power(
        FREQUENCIES, [low, high], QIDS, _candidates(), powers=[-15.0, 0.0]
    )

    assert selection.selected_power == -15.0
    assert selection.promoted_power_indices == {}
    assert selection.mapping.mapped_qids == ("1", "2")


def _three_qubit_grid(seed: int, heights: dict[tuple[int, int], float]) -> list[list[np.ndarray]]:
    """Three measured qubits against four candidates; the fourth's owner is unmeasured."""
    return [
        [
            _noise(seed + 4 * row + column)
            + _line(QUBIT_CENTERS[row], heights.get((row, column), 0.0), width=0.15)
            for column in range(4)
        ]
        for row in range(3)
    ]


def test_residual_promotion_that_would_withhold_a_publishable_qubit_is_rejected() -> None:
    # At -15 dB qubit 0 maps onto qubit 1's stored resonator C1, overriding qubit 1 as a
    # silent holder, and qubit 2 maps onto its own C2. At 0 dB qubit 1 alone responds
    # on C3, which unmeasured qubit 3 keeps: promoting it would withhold qubit 1, and
    # then qubit 0, whose override applies only to an unmapped holder.
    qids = ["0", "1", "2"]
    candidates = _candidates()
    retained = {candidate.source_qid: candidate.frequency for candidate in candidates}
    withhold = functools.partial(
        withheld_mapped_qids, retained_frequencies=retained, tolerance=1e-6
    )
    low = _three_qubit_grid(2100, {(0, 1): 1.0, (2, 2): 1.0})
    high = _three_qubit_grid(2200, {(0, 1): 1.0, (1, 3): 1.0, (2, 2): 1.0})

    def solve(policy: Callable[..., Any] | None) -> MultiPowerMappingResult:
        return solve_resonator_qubit_mapping_multi_power(
            FREQUENCIES, [low, high], qids, candidates, powers=[-15.0, 0.0], withhold=policy
        )

    unguarded = solve(None).mapping
    guarded = solve(withhold)

    assert unguarded.mapped_qids == ("0", "1", "2")
    assert set(withhold(unguarded)) == {"0", "1"}
    assert guarded.selected_power == -15.0
    assert guarded.promoted_power_indices == {}
    assert guarded.mapping.mapped_qids == ("0", "2")
    assert withhold(guarded.mapping) == {}
    assert guarded.mapping.outcomes["1"].status == "no_response"


@pytest.mark.parametrize(
    ("holder_high_score", "promoted"),
    [(40.0, False), (10.0, True)],
    ids=["same-power-ratio-2.5-rejected", "same-power-ratio-10-published"],
)
def test_promoted_qubit_overrides_a_holder_only_on_same_power_scores(
    monkeypatch: pytest.MonkeyPatch, holder_high_score: float, promoted: bool
) -> None:
    # Low power maps Q0 and Q1; Q2 and Q3 are silent there. At high power Q2 scores 100
    # on C2, which Q3 keeps, and Q3 scores holder_high_score on it; Q0's crosstalk keeps
    # the high and averaged matrices from beating the low one. Against Q3's stale
    # low-power 0, any ratio would pass min_override_ratio=5.
    low = np.zeros((4, 4))
    low[0, 0] = low[1, 1] = 50.0
    high = np.zeros((4, 4))
    high[0, :2] = 150.0
    high[2, 2] = 100.0
    high[3, 2] = holder_high_score
    monkeypatch.setattr(
        mapping_multi_power, "score_mapping_grids_per_power", lambda *_args, **_kwargs: [low, high]
    )
    candidates = _candidates()
    retained = {
        "0": candidates[0].frequency,
        "1": candidates[1].frequency,
        "2": candidates[3].frequency,
        "3": candidates[2].frequency,
    }
    withhold = functools.partial(
        withheld_mapped_qids, retained_frequencies=retained, tolerance=1e-6, min_override_ratio=5.0
    )

    # Scores are patched; placeholder traces only mark every cell measured.
    measured = np.zeros_like(FREQUENCIES)
    selection = solve_resonator_qubit_mapping_multi_power(
        FREQUENCIES,
        [[[measured] * 4] * 4] * 2,
        QIDS,
        candidates,
        powers=[-15.0, 0.0],
        withhold=withhold,
    )

    assert selection.selected_power == -15.0
    if promoted:
        assert dict(selection.promoted_power_indices) == {"2": 1}
        assert selection.mapping.mapped_qids == ("0", "1", "2")
        assert withhold(selection.mapping) == {}
    else:
        assert selection.promoted_power_indices == {}
        assert selection.mapping.mapped_qids == ("0", "1")


@pytest.mark.parametrize(
    ("holder_measured", "promoted"),
    [(False, False), (True, True)],
    ids=["unmeasured-holder-blocks", "measured-silent-holder-overridable"],
)
def test_promoted_qubit_never_overrides_an_unmeasured_holder_cell(
    monkeypatch: pytest.MonkeyPatch, holder_measured: bool, promoted: bool
) -> None:
    # As above, but Q3 scores 0.0 on C2 at high power. A blanked cell, as a reused
    # power grid carries, also scores 0.0, yet it is no evidence Q3 is silent there.
    low = np.zeros((4, 4))
    low[0, 0] = low[1, 1] = 50.0
    high = np.zeros((4, 4))
    high[0, :2] = 150.0
    high[2, 2] = 100.0
    monkeypatch.setattr(
        mapping_multi_power, "score_mapping_grids_per_power", lambda *_args, **_kwargs: [low, high]
    )
    candidates = _candidates()
    retained = {
        "0": candidates[0].frequency,
        "1": candidates[1].frequency,
        "2": candidates[3].frequency,
        "3": candidates[2].frequency,
    }
    withhold = functools.partial(
        withheld_mapped_qids, retained_frequencies=retained, tolerance=1e-6, min_override_ratio=5.0
    )
    trace = np.zeros_like(FREQUENCIES)
    low_grid: list[list[np.ndarray | None]] = [[trace] * 4 for _ in range(4)]
    high_grid: list[list[np.ndarray | None]] = [[trace] * 4 for _ in range(4)]
    if not holder_measured:
        high_grid[3][2] = None

    selection = solve_resonator_qubit_mapping_multi_power(
        FREQUENCIES, [low_grid, high_grid], QIDS, candidates, powers=[-15.0, 0.0], withhold=withhold
    )

    assert selection.selected_power == -15.0
    if promoted:
        assert dict(selection.promoted_power_indices) == {"2": 1}
        assert withhold(selection.mapping) == {}
    else:
        assert selection.promoted_power_indices == {}
        assert selection.mapping.mapped_qids == ("0", "1")


# ---------------------------------------------------------------------------
# solve_resonator_qubit_mapping
# ---------------------------------------------------------------------------


def test_recovers_permuted_mapping() -> None:
    permutation = [2, 0, 3, 1]
    scores = np.full((4, 4), 0.5)
    for row, column in enumerate(permutation):
        scores[row, column] = 40.0 + row

    result = solve_resonator_qubit_mapping(scores, QIDS, _candidates())

    assert [result.outcomes[qid].candidate_position for qid in QIDS] == permutation
    assert all(result.outcomes[qid].status == "mapped" for qid in QIDS)
    assert result.mapped_candidate("0") == _candidates()[2]
    assert result.best_total_score == pytest.approx(sum(40.0 + row for row in range(4)))
    assert result.mapped_qids == tuple(QIDS)


def test_crosstalk_is_resolved_by_one_to_one_assignment() -> None:
    # Qubit 1 responds at candidate 0 through crosstalk, but candidate 0 clearly
    # belongs to qubit 0, so qubit 1 keeps candidate 1.
    scores = np.array(
        [
            [60.0, 0.0, 0.0, 0.0],
            [12.0, 10.0, 0.0, 0.0],
            [0.0, 0.0, 30.0, 0.0],
            [0.0, 0.0, 0.0, 30.0],
        ]
    )

    result = solve_resonator_qubit_mapping(scores, QIDS, _candidates())

    assert result.outcomes["1"].candidate_position == 1
    assert result.outcomes["1"].status == "mapped"
    assert result.outcomes["1"].margin_ratio == pytest.approx(70.0 / 12.0)


def test_tied_candidates_are_ambiguous() -> None:
    scores = np.array(
        [
            [20.0, 20.0, 0.0, 0.0],
            [20.0, 20.0, 0.0, 0.0],
            [0.0, 0.0, 30.0, 0.0],
            [0.0, 0.0, 0.0, 30.0],
        ]
    )

    result = solve_resonator_qubit_mapping(scores, QIDS, _candidates())

    assert result.outcomes["0"].status == "ambiguous"
    assert result.outcomes["1"].status == "ambiguous"
    assert result.outcomes["0"].margin_ratio == pytest.approx(1.0)
    assert result.mapped_candidate("0") is None
    assert result.outcomes["2"].status == "mapped"
    assert result.outcomes["3"].status == "mapped"
    assert result.margin_ratio == pytest.approx(1.0)
    assert result.runner_up_total_score == pytest.approx(result.best_total_score)


def test_exact_tie_is_ambiguous_even_at_unit_margin_ratio() -> None:
    result = solve_resonator_qubit_mapping(
        np.array([[20.0, 20.0], [20.0, 20.0]]), ["0", "1"], _candidates(2), min_margin_ratio=1.0
    )

    assert result.outcomes["0"].status == "ambiguous"
    assert result.outcomes["1"].status == "ambiguous"
    assert "ties" in result.outcomes["0"].reason
    assert result.mapped_qids == ()


def test_unit_margin_ratio_still_maps_a_strict_winner() -> None:
    result = solve_resonator_qubit_mapping(
        np.array([[20.0, 19.0], [19.0, 20.0]]), ["0", "1"], _candidates(2), min_margin_ratio=1.0
    )

    assert result.mapped_qids == ("0", "1")


def test_low_margin_is_ambiguous() -> None:
    scores = np.array([[20.0, 15.0], [0.0, 0.0]])

    result = solve_resonator_qubit_mapping(scores, ["0", "1"], _candidates(2), min_margin_ratio=2.0)

    assert result.outcomes["0"].status == "ambiguous"
    assert result.outcomes["0"].candidate_position == 0
    assert result.outcomes["0"].margin_ratio == pytest.approx(20.0 / 15.0)
    assert "below min_margin_ratio" in result.outcomes["0"].reason


def test_silent_qubit_is_no_response_and_frees_its_candidate() -> None:
    scores = np.array(
        [
            [40.0, 0.2, 0.1, 0.3],
            [0.4, 1.0, 0.2, 0.1],  # dead qubit
            [0.0, 0.0, 35.0, 0.0],
            [0.0, 0.0, 0.0, 25.0],
        ]
    )

    result = solve_resonator_qubit_mapping(scores, QIDS, _candidates())

    assert result.outcomes["1"].status == "no_response"
    assert result.outcomes["1"].candidate_position is None
    assert math.isnan(result.outcomes["1"].margin_ratio)
    assert [result.outcomes[qid].status for qid in ("0", "2", "3")] == ["mapped"] * 3


def test_qubit_whose_candidates_are_taken_is_ambiguous() -> None:
    scores = np.array([[50.0, 0.0], [8.0, 0.0], [0.0, 40.0]])

    result = solve_resonator_qubit_mapping(scores, ["0", "1", "2"], _candidates(2))

    assert result.outcomes["0"].status == "mapped"
    assert result.outcomes["1"].status == "ambiguous"
    assert result.outcomes["1"].candidate_position is None
    assert result.outcomes["2"].status == "mapped"


def test_fewer_qubits_than_candidates() -> None:
    scores = np.array([[0.0, 0.0, 30.0, 0.0], [0.0, 25.0, 0.0, 0.0]])

    result = solve_resonator_qubit_mapping(scores, ["4", "5"], _candidates())

    assert result.outcomes["4"].candidate_position == 2
    assert result.outcomes["5"].candidate_position == 1
    assert result.margin_ratio == math.inf


def test_non_finite_and_negative_scores_are_no_response() -> None:
    scores = np.array([[np.nan, -5.0], [np.inf, 20.0]])

    result = solve_resonator_qubit_mapping(scores, ["0", "1"], _candidates(2))

    assert result.outcomes["0"].status == "no_response"
    assert result.outcomes["1"].candidate_position == 1
    assert result.score_matrix[1, 0] == 0.0


def test_all_silent_mux_has_no_mapping() -> None:
    result = solve_resonator_qubit_mapping(np.ones((4, 4)), QIDS, _candidates())

    assert all(outcome.status == "no_response" for outcome in result.outcomes.values())
    assert result.best_total_score == 0.0
    assert result.mapped_qids == ()


def test_summary_is_json_friendly() -> None:
    scores = np.diag([30.0, 30.0])
    summary = solve_resonator_qubit_mapping(scores, ["0", "1"], _candidates(2)).summary()

    assert summary["margin_ratio"] is None  # inf is reported as None
    outcomes = summary["outcomes"]
    assert isinstance(outcomes, dict)
    assert outcomes["0"]["status"] == "mapped"


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"min_response_score": 0.0}, "min_response_score"),
        ({"min_margin_ratio": 0.5}, "min_margin_ratio"),
    ],
)
def test_rejects_invalid_thresholds(kwargs: dict[str, float], match: str) -> None:
    with pytest.raises(ValueError, match=match):
        solve_resonator_qubit_mapping(np.eye(2), ["0", "1"], _candidates(2), **kwargs)


def test_rejects_shape_mismatch_and_duplicate_qids() -> None:
    with pytest.raises(ValueError, match="shape"):
        solve_resonator_qubit_mapping(np.eye(3), ["0", "1"], _candidates(2))
    with pytest.raises(ValueError, match="unique"):
        solve_resonator_qubit_mapping(np.eye(2), ["0", "0"], _candidates(2))


# ---------------------------------------------------------------------------
# create_mapping_grid_figure
# ---------------------------------------------------------------------------


def test_grid_figure_draws_all_traces_and_marks_selection() -> None:
    permutation = [1, 0, 3, 2]
    scores = np.zeros((4, 4))
    traces: list[list[np.ndarray | None]] = []
    for row, column_selected in enumerate(permutation):
        scores[row, column_selected] = 50.0
        traces.append(
            [
                _noise(row * 4 + column) + (_line(4.0, 0.5) if column == column_selected else 0.0)
                for column in range(4)
            ]
        )
    result = solve_resonator_qubit_mapping(scores, QIDS, _candidates())

    figure = create_mapping_grid_figure(
        FREQUENCIES, traces, result, ["Q00", "Q01", "Q02", "Q03"], _candidates()
    )

    assert isinstance(figure, go.Figure)
    assert len(figure.data) == 16
    badges = [a for a in figure.layout.annotations if a.text == "SELECTED"]
    assert len(badges) == 4
    assert len(figure.layout.shapes) == 4
    titles = [a.text for a in figure.layout.annotations if a.text and "score" in a.text]
    assert len(titles) == 16
    assert "score 50.0" in titles[1]  # row 0 selects candidate 1
    assert figure.layout.yaxis.title.text == "Q00<br>mapped"


def _permuted_mapping() -> tuple[list[list[np.ndarray | None]], ResonatorQubitMappingResult]:
    permutation = [1, 0, 3, 2]
    scores = np.zeros((4, 4))
    traces: list[list[np.ndarray | None]] = []
    for row, column_selected in enumerate(permutation):
        scores[row, column_selected] = 50.0
        traces.append(
            [
                _noise(row * 4 + column) + (_line(4.0, 0.5) if column == column_selected else 0.0)
                for column in range(4)
            ]
        )
    return traces, solve_resonator_qubit_mapping(scores, QIDS, _candidates())


LABELS = ["Q00", "Q01", "Q02", "Q03"]


def test_grid_figure_with_one_power_keeps_single_trace_look() -> None:
    traces, result = _permuted_mapping()

    legacy = create_mapping_grid_figure(FREQUENCIES, traces, result, LABELS)
    single = create_mapping_grid_figure(
        FREQUENCIES, traces, result, LABELS, traces_by_power=[traces], powers=[0.0]
    )

    for figure in (legacy, single):
        assert len(figure.data) == 16
        assert all(trace.fill == "tozeroy" and trace.line.dash is None for trace in figure.data)
        assert not any(trace.showlegend for trace in figure.data)
        assert figure.layout.showlegend is None
        assert "dB" not in figure.data[0].hovertemplate
    assert legacy.layout.height == single.layout.height


def test_grid_figure_overlays_lower_power_as_dashed_line() -> None:
    low, result = _permuted_mapping()
    high = [[None if trace is None else 2.0 * trace for trace in row] for row in low]

    figure = create_mapping_grid_figure(
        FREQUENCIES, high, result, LABELS, traces_by_power=[low, high], powers=[-15.0, 0.0]
    )

    cells = [trace for trace in figure.data if not trace.showlegend]
    assert len(cells) == 32
    selected_high, selected_low = cells[2], cells[3]  # row 0 selects candidate 1
    assert selected_high.name == "Q00 / C1 (0 dB)"
    assert selected_high.fill == "tozeroy"
    assert selected_high.line.dash is None
    assert selected_high.line.width == 2.2
    assert selected_low.name == "Q00 / C1 (-15 dB)"
    assert selected_low.fill is None
    assert selected_low.line.dash == "dash"
    assert selected_low.line.width == 1.5
    assert selected_low.opacity == 0.8
    assert selected_low.line.color == selected_high.line.color
    assert "-15 dB" in selected_low.hovertemplate
    assert "0 dB" in selected_high.hovertemplate
    assert cells[0].line.width == 1.3 and cells[1].line.width == 1.0  # idle cell
    legend = [trace for trace in figure.data if trace.showlegend]
    assert [(trace.name, trace.line.dash) for trace in legend] == [
        ("0 dB", None),
        ("-15 dB", "dash"),
    ]
    assert figure.layout.showlegend is True
    assert figure.layout.legend.orientation == "h"


def test_grid_figure_distinguishes_several_lower_powers_by_dash() -> None:
    traces, result = _permuted_mapping()

    figure = create_mapping_grid_figure(
        FREQUENCIES,
        traces,
        result,
        LABELS,
        traces_by_power=[traces, traces, traces],
        powers=[-25.0, -12.5, 0.0],
    )

    legend = [trace for trace in figure.data if trace.showlegend]
    assert [(trace.name, trace.line.dash) for trace in legend] == [
        ("0 dB", None),
        ("-12.5 dB", "dash"),
        ("-25 dB", "dashdot"),
    ]


GridKwargs = Callable[[list[list[np.ndarray | None]]], dict[str, Any]]


@pytest.mark.parametrize(
    ("build", "match"),
    [
        (lambda _traces: {"traces_by_power": []}, "at least one power grid"),
        (lambda traces: {"traces_by_power": [traces, traces[:3]]}, "must be 4 x 4"),
        (lambda traces: {"traces_by_power": [traces, traces], "powers": [0.0]}, "Expected 2"),
        (lambda _traces: {"powers": [-15.0, 0.0]}, "Expected 1 power"),
    ],
)
def test_grid_figure_rejects_mismatched_power_grids(build: GridKwargs, match: str) -> None:
    traces, result = _permuted_mapping()

    with pytest.raises(ValueError, match=match):
        create_mapping_grid_figure(FREQUENCIES, traces, result, LABELS, **build(traces))


def test_grid_figure_shades_windows_of_published_qubits_only() -> None:
    permutation = [1, 0, 3, 2]
    scores = np.zeros((4, 4))
    for row, column in enumerate(permutation):
        scores[row, column] = 50.0
    traces: list[list[np.ndarray | None]] = [
        [_noise(row * 4 + column) for column in range(4)] for row in range(4)
    ]
    result = solve_resonator_qubit_mapping(scores, QIDS, _candidates())

    figure = create_mapping_grid_figure(
        FREQUENCIES,
        traces,
        result,
        ["Q00", "Q01", "Q02", "Q03"],
        withheld={"1": "test"},
        windows={"0": (3.5, 4.7), "1": (3.0, 4.2)},
    )

    shaded = [shape for shape in figure.layout.shapes if shape.fillcolor is not None]
    assert len(figure.layout.shapes) == 5
    assert len(shaded) == 1
    assert (shaded[0].x0, shaded[0].x1) == (3.5, 4.7)
    assert shaded[0].xref == "x2"  # row 0 selects candidate 1


def test_grid_figure_marks_ambiguous_selection_and_missing_traces() -> None:
    scores = np.array([[20.0, 15.0], [0.0, 0.0]])
    result = solve_resonator_qubit_mapping(scores, ["0", "1"], _candidates(2))
    traces: list[list[np.ndarray | None]] = [[_noise(1), _noise(2)], [None, _noise(3)]]

    figure = create_mapping_grid_figure(FREQUENCIES, traces, result, ["Q00", "Q01"])

    assert len(figure.data) == 3
    assert [a.text for a in figure.layout.annotations if a.text == "AMBIGUOUS"] == ["AMBIGUOUS"]


def test_grid_figure_rejects_mismatched_grid() -> None:
    result = solve_resonator_qubit_mapping(np.eye(2) * 30, ["0", "1"], _candidates(2))

    with pytest.raises(ValueError, match="traces_grid"):
        create_mapping_grid_figure(FREQUENCIES, [[_noise(1)]], result, ["Q00", "Q01"])


def test_grid_figure_uses_qubex_figure_style() -> None:
    # Q00 maps to C0; Q01 prefers C1 over C2 by too small a margin.
    scores = np.array([[30.0, 0.0, 0.0], [0.0, 20.0, 15.0]])
    result = solve_resonator_qubit_mapping(scores, ["0", "1"], _candidates(3))
    assert result.outcomes["0"].status == "mapped"
    assert result.outcomes["1"].status == "ambiguous"
    traces: list[list[np.ndarray | None]] = [
        [_noise(row * 3 + column) for column in range(3)] for row in range(2)
    ]

    figure = create_mapping_grid_figure(FREQUENCIES, traces, result, ["Q00", "Q01"])

    layout = figure.layout
    assert layout.font.family == "Times New Roman, Times, serif"
    assert layout.paper_bgcolor == "white"
    assert layout.plot_bgcolor == "rgba(0,0,0,0)"
    assert layout.title.font.size == 18
    assert layout.title.subtitle.font.size == 13
    axes = [layout[name] for name in layout if name.startswith(("xaxis", "yaxis"))]
    assert len(axes) == 12
    for axis in axes:
        assert axis.showline is True
        assert axis.mirror is True
        assert axis.linecolor == "black"
        assert axis.ticks == "inside"
        assert axis.showgrid is False
        assert axis.zeroline is False
    colors = [trace.line.color for trace in figure.data]
    assert colors == ["#0C5DA5", "#9e9e9e", "#9e9e9e", "#9e9e9e", "#FF9500", "#9e9e9e"]
    assert all(trace.fill == "tozeroy" for trace in figure.data)
    y_axes = [layout[name] for name in layout if name.startswith("yaxis")]
    assert all(axis.range[0] == pytest.approx(-0.1) and axis.range[1] > math.pi for axis in y_axes)
    for trace in figure.data:
        y_vals = np.asarray(trace.y, dtype=float)
        assert np.all((y_vals >= 0.0) & (y_vals <= math.pi + 1e-9))


# ---------------------------------------------------------------------------
# withheld_mapped_qids
# ---------------------------------------------------------------------------

RETAINED = {qid: candidate.frequency for qid, candidate in zip(QIDS, _candidates(), strict=True)}


def test_partial_chain_onto_a_retained_resonator_is_withheld_transitively() -> None:
    # 0 -> C1 (held by 1), 1 -> C2 (held by 2), 2 is silent and keeps C2.
    scores = np.array(
        [
            [0.0, 40.0, 0.0, 0.0],
            [0.0, 0.0, 40.0, 0.0],
            [0.0, 0.0, 0.0, 0.0],
            [0.0, 0.0, 0.0, 40.0],
        ]
    )
    result = solve_resonator_qubit_mapping(scores, QIDS, _candidates())
    assert result.mapped_qids == ("0", "1", "3")

    withheld = withheld_mapped_qids(result, RETAINED, tolerance=0.0005, min_override_ratio=None)

    assert set(withheld) == {"0", "1"}
    assert "retained by unmapped qid=2" in withheld["1"]
    assert "retained by unmapped qid=1" in withheld["0"]


def test_silent_holder_does_not_block_a_strong_mapped_qubit_by_default() -> None:
    # Same chain as above, but 2 is measured silent on C2 while 1 scores 40 there.
    scores = np.array(
        [
            [0.0, 40.0, 0.0, 0.0],
            [0.0, 0.0, 40.0, 0.0],
            [0.0, 0.0, 0.0, 0.0],
            [0.0, 0.0, 0.0, 40.0],
        ]
    )
    result = solve_resonator_qubit_mapping(scores, QIDS, _candidates())
    assert result.outcomes["2"].status == "no_response"

    assert withheld_mapped_qids(result, RETAINED, tolerance=0.0005) == {}


@pytest.mark.parametrize(
    ("holder_measured", "withheld"),
    [(False, {"0", "1"}), (True, set())],
    ids=["unmeasured-holder-cell-blocks", "measured-zero-holder-cell-overridable"],
)
def test_holder_override_needs_a_measured_holder_cell(
    holder_measured: bool, withheld: set[str]
) -> None:
    # 0 -> C1 (held by 1), 1 -> C2 (held by silent 2). 2's 0.0 on C2 is evidence only
    # when its cell was measured; otherwise 1, and transitively 0, are withheld.
    scores = np.array(
        [
            [0.0, 40.0, 0.0, 0.0],
            [0.0, 0.0, 40.0, 0.0],
            [0.0, 0.0, 0.0, 0.0],
            [0.0, 0.0, 0.0, 40.0],
        ]
    )
    measured = np.ones(scores.shape, dtype=bool)
    measured[2, 2] = holder_measured
    result = solve_resonator_qubit_mapping(scores, QIDS, _candidates(), measured_mask=measured)
    assert result.outcomes["2"].status == "no_response"

    assert set(withheld_mapped_qids(result, RETAINED, tolerance=0.0005)) == withheld


def test_measured_cells_marks_unmeasured_pairs() -> None:
    trace = np.zeros(3)

    mask = measured_cells([[trace, None], [None, trace]])

    np.testing.assert_array_equal(mask, [[True, False], [False, True]])


def test_measured_mask_must_match_the_score_matrix() -> None:
    with pytest.raises(ValueError, match="measured_mask must have shape"):
        solve_resonator_qubit_mapping(
            np.zeros((2, 2)), ["0", "1"], _candidates(2), measured_mask=np.ones((2, 3))
        )


def test_strong_mapped_qubit_overrides_weak_ambiguous_holder() -> None:
    # 64Qv3 MUX 14: Q56 scored 2442.6 on C0, which ambiguous Q59 still held at 122.6.
    candidates = _candidates(2)
    result = solve_resonator_qubit_mapping(
        np.array([[2442.6, 0.0], [122.6, 0.0]]), ["0", "1"], candidates
    )
    assert result.outcomes["1"].status == "ambiguous"
    retained = {"0": candidates[1].frequency, "1": candidates[0].frequency}

    assert withheld_mapped_qids(result, retained, tolerance=0.0005) == {}
    assert set(
        withheld_mapped_qids(result, retained, tolerance=0.0005, min_override_ratio=None)
    ) == {"0"}


def test_weak_score_ratio_keeps_the_holder_blocking() -> None:
    candidates = _candidates(2)
    result = solve_resonator_qubit_mapping(
        np.array([[40.0, 0.0], [12.0, 0.0]]), ["0", "1"], candidates
    )
    assert result.outcomes["1"].status == "ambiguous"
    retained = {"0": candidates[1].frequency, "1": candidates[0].frequency}

    withheld = withheld_mapped_qids(result, retained, tolerance=0.0005)

    assert set(withheld) == {"0"}
    assert "retained by unmapped qid=1" in withheld["0"]


def test_complete_swap_is_not_withheld() -> None:
    scores = np.array(
        [
            [0.0, 40.0, 0.0, 0.0],
            [40.0, 0.0, 0.0, 0.0],
            [0.0, 0.0, 40.0, 0.0],
            [0.0, 0.0, 0.0, 0.0],  # silent, keeps C3 that nobody takes
        ]
    )
    result = solve_resonator_qubit_mapping(scores, QIDS, _candidates())

    assert withheld_mapped_qids(result, RETAINED, tolerance=0.0005) == {}


def test_retained_frequency_of_unmeasured_qubit_blocks_mapping() -> None:
    result = solve_resonator_qubit_mapping(np.array([[0.0, 40.0]]), ["0"], _candidates(2))

    withheld = withheld_mapped_qids(
        result,
        {"0": None, "7": _candidates(2)[1].frequency},
        tolerance=0.0005,
        min_override_ratio=1.0,
    )

    assert set(withheld) == {"0"}


def test_grid_figure_rejects_candidates_that_do_not_match_result() -> None:
    result = solve_resonator_qubit_mapping(np.eye(2) * 30, ["0", "1"], _candidates(2))
    traces: list[list[np.ndarray | None]] = [[_noise(1)] * 3, [_noise(2)] * 3]

    with pytest.raises(ValueError, match="Expected 2 candidates"):
        create_mapping_grid_figure(FREQUENCIES, traces, result, ["Q00", "Q01"], _candidates(3))


def test_grid_figure_marks_withheld_qubits() -> None:
    result = solve_resonator_qubit_mapping(np.eye(2) * 30, ["0", "1"], _candidates(2))
    traces: list[list[np.ndarray | None]] = [[_noise(1), _noise(2)], [_noise(3), _noise(4)]]

    figure = create_mapping_grid_figure(
        FREQUENCIES, traces, result, ["Q00", "Q01"], withheld={"1": "blocked"}
    )

    badges = [a.text for a in figure.layout.annotations if a.text in {"SELECTED", "WITHHELD"}]
    assert badges == ["SELECTED", "WITHHELD"]
    assert figure.layout.yaxis3.title.text == "Q01<br>withheld"
