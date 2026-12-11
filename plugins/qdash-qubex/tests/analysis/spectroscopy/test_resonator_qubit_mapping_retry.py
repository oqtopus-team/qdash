"""Tests for the lower-readout-power retry helpers of the resonator-to-qubit mapping."""

import math

import numpy as np
import pytest

from qdash_qubex.analysis.spectroscopy import (
    QubitMappingOutcome,
    ResonatorCandidate,
    ResonatorQubitMappingResult,
    accepts_readout_retry,
    lower_readout_power_candidate,
    publishable_qids,
    readout_retry_columns,
    replace_candidate_columns,
    replace_candidates,
)
from qdash_qubex.analysis.spectroscopy.resonator_qubit_mapping import MappingStatus, _wrap_phase

FREQUENCIES = np.arange(3.0, 5.75, 0.02)
QIDS = ("0", "1", "2", "3")
MIN_SCORE = 5.0


def _candidates() -> tuple[ResonatorCandidate, ...]:
    return tuple(
        ResonatorCandidate(index, str(index), 10.0 + 0.1 * index, 0.1, -20.0) for index in range(4)
    )


def _mapping(
    scores: list[list[float]], outcomes: list[tuple[MappingStatus, int | None]]
) -> ResonatorQubitMappingResult:
    return ResonatorQubitMappingResult(
        qids=QIDS,
        candidates=_candidates(),
        score_matrix=np.asarray(scores, dtype=float),
        outcomes={
            qid: QubitMappingOutcome(qid, status, position, 0.0, 1.0, "")
            for qid, (status, position) in zip(QIDS, outcomes, strict=True)
        },
        best_total_score=0.0,
        runner_up_total_score=0.0,
        margin_ratio=math.inf,
        min_response_score=MIN_SCORE,
        min_margin_ratio=2.0,
    )


def _noise(seed: int) -> np.ndarray:
    return np.random.default_rng(seed).normal(0.0, 0.02, FREQUENCIES.size)


def _telegraph(seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    high = np.resize([True, False, True, False, False], FREQUENCIES.size)
    return _wrap_phase(_noise(seed) + np.where(high, rng.uniform(2.0, 3.0, FREQUENCIES.size), 0.0))


def _grid(seed: int, telegraph_column: int | None = None) -> list[list[np.ndarray]]:
    return [
        [
            _telegraph(seed + 10 * row + column)
            if column == telegraph_column
            else _noise(seed + 10 * row + column)
            for column in range(4)
        ]
        for row in range(4)
    ]


QUIET = [_grid(100), _grid(200)]
DIAGONAL = [[50.0 if row == column else 0.0 for column in range(4)] for row in range(4)]


def test_ambiguous_qubit_retries_its_candidate_and_significant_columns() -> None:
    scores = [row[:] for row in DIAGONAL]
    scores[1] = [0.0, 0.0, 0.0, 0.0]
    scores[2] = [0.0, 3.0, 30.0, 20.0]  # C1 is below the response threshold
    scores[3] = [0.0, 0.0, 0.0, 0.0]
    mapping = _mapping(
        scores, [("mapped", 0), ("no_response", None), ("ambiguous", 2), ("no_response", None)]
    )

    assert readout_retry_columns(FREQUENCIES, QUIET, mapping, MIN_SCORE) == [2, 3]


def test_ambiguous_qubit_does_not_retry_a_mapped_column() -> None:
    scores = [row[:] for row in DIAGONAL]
    scores[3] = [40.0, 0.0, 0.0, 0.0]  # only significant on C0, which qid 0 holds
    mapping = _mapping(scores, [("mapped", 0), ("mapped", 1), ("mapped", 2), ("ambiguous", None)])

    assert readout_retry_columns(FREQUENCIES, QUIET, mapping, MIN_SCORE) == []


def test_telegraph_column_at_any_power_is_retried() -> None:
    scores = [row[:] for row in DIAGONAL]
    scores[3] = [0.0, 0.0, 0.0, 0.0]
    mapping = _mapping(scores, [("mapped", 0), ("mapped", 1), ("mapped", 2), ("no_response", None)])
    traces = [_grid(100, telegraph_column=3), _grid(200)]

    assert readout_retry_columns(FREQUENCIES, traces, mapping, MIN_SCORE) == [3]


def test_mapped_telegraph_column_is_not_retried() -> None:
    mapping = _mapping(DIAGONAL, [("mapped", column) for column in range(4)])
    traces = [_grid(100, telegraph_column=3), _grid(200)]

    assert readout_retry_columns(FREQUENCIES, traces, mapping, MIN_SCORE) == []


def test_pure_no_response_column_is_not_retried() -> None:
    scores = [row[:] for row in DIAGONAL]
    scores[3] = [0.0, 0.0, 0.0, 2.0]
    mapping = _mapping(scores, [("mapped", 0), ("mapped", 1), ("mapped", 2), ("no_response", None)])

    assert readout_retry_columns(FREQUENCIES, QUIET, mapping, MIN_SCORE) == []


def test_lower_readout_power_candidate_scales_amplitude_and_power() -> None:
    candidate = ResonatorCandidate(0, "1", 10.1, 0.1, -20.0)

    retried = lower_readout_power_candidate(candidate, -5.0)

    assert retried.readout_amplitude == pytest.approx(0.1 * 10 ** (-5.0 / 20.0))
    assert retried.optimal_power == pytest.approx(-25.0)
    assert (retried.candidate_index, retried.source_qid, retried.frequency) == (0, "1", 10.1)
    assert candidate.readout_amplitude == 0.1  # the original is unchanged


def test_lower_readout_power_candidate_without_optimal_power_keeps_none() -> None:
    retried = lower_readout_power_candidate(ResonatorCandidate(0, "1", 10.1, 0.2), -6.0)

    assert retried.optimal_power is None
    assert retried.readout_amplitude == pytest.approx(0.2 * 10 ** (-6.0 / 20.0))


@pytest.mark.parametrize("step", [math.nan, -math.inf])
def test_lower_readout_power_candidate_rejects_non_finite_step(step: float) -> None:
    with pytest.raises(ValueError, match="step_db must be finite"):
        lower_readout_power_candidate(ResonatorCandidate(0, "1", 10.1, 0.1), step)


def test_replace_candidate_columns_swaps_only_retried_columns() -> None:
    original = [[[np.full(3, 10.0 * row + column) for column in range(4)] for row in range(2)]]
    retry = [[[np.full(3, -1.0 - row), np.full(3, -10.0 - row)] for row in range(2)]]

    replaced = replace_candidate_columns(original, retry, [1, 3])

    assert [[float(trace[0]) for trace in row] for row in replaced[0]] == [
        [0.0, -1.0, 2.0, -10.0],
        [10.0, -2.0, 12.0, -11.0],
    ]
    assert float(original[0][0][1][0]) == 1.0  # the input grid is not modified


@pytest.mark.parametrize(
    ("retry", "match"),
    [
        ([], "same drive powers"),
        ([[[np.zeros(3)]]], "same qubit rows"),
        ([[[np.zeros(3)], [np.zeros(3), np.zeros(3)]]], "one trace per retried column"),
    ],
)
def test_replace_candidate_columns_rejects_mismatched_retry(
    retry: list[list[list[np.ndarray]]], match: str
) -> None:
    original = [[[np.zeros(3) for _ in range(4)] for _ in range(2)]]

    with pytest.raises(ValueError, match=match):
        replace_candidate_columns(original, retry, [1])


def test_replace_candidates_matches_candidate_index() -> None:
    candidates = list(_candidates())
    retried = lower_readout_power_candidate(candidates[2], -5.0)

    replaced = replace_candidates(candidates, [retried])

    assert replaced == [candidates[0], candidates[1], retried, candidates[3]]


def _publishing(*mapped: str) -> ResonatorQubitMappingResult:
    return _mapping(
        DIAGONAL,
        [
            ("mapped", column) if qid in mapped else ("no_response", None)
            for column, qid in enumerate(QIDS)
        ],
    )


def test_publishable_qids_excludes_withheld() -> None:
    assert publishable_qids(_publishing("0", "1"), {"1": "held"}) == {"0"}


def test_retry_that_adds_a_qubit_without_losing_any_is_accepted() -> None:
    assert accepts_readout_retry(_publishing("0", "2"), {}, _publishing("0", "1", "2"), {})


def test_retry_without_additional_publishable_qubit_is_rejected() -> None:
    assert not accepts_readout_retry(_publishing("0", "2"), {}, _publishing("0", "2"), {})
    # A newly mapped but withheld qubit does not count.
    assert not accepts_readout_retry(
        _publishing("0", "2"), {}, _publishing("0", "1", "2"), {"1": "held"}
    )


def test_retry_that_loses_a_published_qubit_is_rejected_even_with_net_gain() -> None:
    assert not accepts_readout_retry(_publishing("0", "1"), {}, _publishing("1", "2", "3"), {})
