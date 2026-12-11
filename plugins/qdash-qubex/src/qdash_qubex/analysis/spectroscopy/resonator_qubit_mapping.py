"""Resonator-to-qubit mapping from a grid of 1D high-power qubit spectroscopy traces.

Resonator spectroscopy finds the resonators of a MUX but cannot tell which qubit
each one reads. Driving qubit ``i`` at high power while reading out at resonator
candidate ``j`` produces a dispersive phase response only when candidate ``j`` is
coupled to qubit ``i``. Measuring every (qubit, candidate) pair gives a score
matrix whose best one-to-one assignment is the mapping.

This module is pure analysis: it scores traces and solves the assignment. The
review figure lives in :mod:`resonator_qubit_mapping_figure` and is re-exported
here. It does not estimate qubit frequencies.
"""

from __future__ import annotations

import itertools
import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

import numpy as np

from qdash_qubex.analysis.spectroscopy.resonator_qubit_mapping_figure import (
    create_mapping_grid_figure,  # noqa: F401  # re-export for existing import paths
)

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence

    from numpy.typing import ArrayLike

MappingStatus = Literal["mapped", "no_response", "ambiguous"]

DEFAULT_NOISE_FLOOR_SIGMA = 3.0
"""Robust z-score below which a trace point counts as noise."""

DEFAULT_MIN_RESPONSE_SCORE = 5.0
"""Minimum score of a significant response (sigma-points above the noise floor)."""

DEFAULT_MIN_MARGIN_RATIO = 2.0
"""Minimum ratio between the selected cells and the strongest competing cells."""

MAX_MAPPING_SIZE = 6
"""Largest number of qubits or candidates solved by exact enumeration."""

_MAD_TO_SIGMA = 1.4826
_MIN_TRACE_POINTS = 5
PHASE_NOISE_FLOOR = 1e-3
"""Smallest noise scale in rad, used when the MAD is zero or below it."""

# A readout column whose phase telegraphs between two levels keeps most points
# near the baseline (small MAD) while adjacent points jump by radians (large
# adjacent-difference sigma). Gaussian noise and smooth qubit responses keep
# diff_sigma / mad_sigma near or below 1, so a column with several rows above
# both thresholds is a broken readout, not a response.
_TELEGRAPH_MIN_DIFF_SIGMA = 0.20
_TELEGRAPH_MIN_DIFF_MAD_RATIO = 2.0
_TELEGRAPH_MIN_ROWS = 2


@dataclass(frozen=True)
class ResonatorCandidate:
    """A resonator found by resonator spectroscopy, with its provisional readout settings.

    Attributes:
        candidate_index: Position of the candidate in frequency order.
        source_qid: Qubit whose calibration currently stores these values.
        frequency: Resonator (readout) frequency in GHz.
        readout_amplitude: Readout amplitude in a.u. chosen for this resonator.
        optimal_power: Readout power in dB chosen for this resonator, if stored.
    """

    candidate_index: int
    source_qid: str
    frequency: float
    readout_amplitude: float
    optimal_power: float | None = None


@dataclass(frozen=True)
class QubitMappingOutcome:
    """Mapping decision for one qubit.

    Attributes:
        qid: Qubit ID.
        status: ``"mapped"`` when the qubit has a verified candidate,
            ``"no_response"`` when no candidate gives a significant response, and
            ``"ambiguous"`` when the response does not single out one candidate.
        candidate_position: Index into the result's candidates of the selected
            candidate, or ``None`` when none is selected.
        score: Score of the selected cell (or the qubit's best cell when none is
            selected).
        margin_ratio: Ratio between the selected cells and the strongest
            alternative that moves this qubit; ``inf`` without a competitor.
        reason: Human-readable explanation of the status.
    """

    qid: str
    status: MappingStatus
    candidate_position: int | None
    score: float
    margin_ratio: float
    reason: str


@dataclass(frozen=True)
class ResonatorQubitMappingResult:
    """Solved resonator-to-qubit mapping for one MUX.

    Attributes:
        qids: Qubit IDs in score-matrix row order.
        candidates: Candidates in score-matrix column order.
        score_matrix: Cleaned scores, shape ``(len(qids), len(candidates))``.
        outcomes: Per-qubit decision keyed by qid.
        best_total_score: Total significant score of the best assignment.
        runner_up_total_score: Total significant score of the best different
            assignment, or ``0.0`` when there is none.
        margin_ratio: Ratio of the cells the best and runner-up assignments
            disagree on; ``inf`` when there is no runner-up.
        min_response_score: Threshold used for significant responses.
        min_margin_ratio: Threshold used for unambiguous assignments.
    """

    qids: tuple[str, ...]
    candidates: tuple[ResonatorCandidate, ...]
    score_matrix: np.ndarray
    outcomes: dict[str, QubitMappingOutcome]
    best_total_score: float
    runner_up_total_score: float
    margin_ratio: float
    min_response_score: float
    min_margin_ratio: float

    def outcome(self, qid: str) -> QubitMappingOutcome | None:
        """Return the outcome for ``qid``, or ``None`` when it was not measured."""
        return self.outcomes.get(qid)

    def mapped_candidate(self, qid: str) -> ResonatorCandidate | None:
        """Return the verified candidate of ``qid``, or ``None`` unless it is mapped."""
        outcome = self.outcomes.get(qid)
        if outcome is None or outcome.status != "mapped" or outcome.candidate_position is None:
            return None
        return self.candidates[outcome.candidate_position]

    @property
    def mapped_qids(self) -> tuple[str, ...]:
        """Qubits with a verified candidate, in row order."""
        return tuple(qid for qid in self.qids if self.outcomes[qid].status == "mapped")

    def summary(self) -> dict[str, object]:
        """Return a JSON-friendly summary for logs and raw results."""
        return {
            "qids": list(self.qids),
            "candidates": [
                {
                    "candidate_index": candidate.candidate_index,
                    "source_qid": candidate.source_qid,
                    "frequency": candidate.frequency,
                    "readout_amplitude": candidate.readout_amplitude,
                    "optimal_power": candidate.optimal_power,
                }
                for candidate in self.candidates
            ],
            "score_matrix": self.score_matrix.tolist(),
            "outcomes": {
                qid: {
                    "status": outcome.status,
                    "candidate_position": outcome.candidate_position,
                    "score": outcome.score,
                    "margin_ratio": _finite_or_none(outcome.margin_ratio),
                    "reason": outcome.reason,
                }
                for qid, outcome in self.outcomes.items()
            },
            "best_total_score": self.best_total_score,
            "runner_up_total_score": self.runner_up_total_score,
            "margin_ratio": _finite_or_none(self.margin_ratio),
            "min_response_score": self.min_response_score,
            "min_margin_ratio": self.min_margin_ratio,
        }


def _finite_or_none(value: float) -> float | None:
    return value if math.isfinite(value) else None


# ---------------------------------------------------------------------------
# Trace scoring
# ---------------------------------------------------------------------------


def score_1d_spectroscopy_trace(
    frequencies: ArrayLike,
    phase_values: ArrayLike,
    *,
    noise_floor_sigma: float = DEFAULT_NOISE_FLOOR_SIGMA,
    noise_scale: float | None = None,
    despike: bool = True,
) -> float:
    """Score how strongly a 1D phase trace departs from its noise floor.

    The baseline is the circular median of the phase, so a response of either
    sign and phases wrapped near +/-pi are handled alike. When ``noise_scale``
    is not provided, the noise scale is the smaller of the trace MAD and the
    adjacent-difference MAD (divided by ``sqrt(2)``), floored at
    ``PHASE_NOISE_FLOOR``: this prevents a broad high-power qubit response
    covering a large fraction of the sweep from inflating its own noise scale.
    When ``despike`` is enabled, a 3-point median filter is applied to the
    absolute circular phase deviation before scoring so isolated single-point
    crosstalk spikes or glitches do not rival broad power-broadened responses.
    The score is the area of the robust z-score above ``noise_floor_sigma``;
    pure noise scores near zero.

    Args:
        frequencies: Drive frequencies in GHz, one per phase value.
        phase_values: Measured phases in rad.
        noise_floor_sigma: Robust z-score treated as the noise floor.
        noise_scale: Optional pre-estimated phase noise standard deviation in
            rad (e.g. a shared per-resonator noise floor from
            :func:`score_mapping_grid`). Floored at ``PHASE_NOISE_FLOOR``.
        despike: Whether to apply a 3-point median filter to ``|Δφ|`` before
            scoring so isolated single-point spikes are suppressed.

    Returns:
        A non-negative score; ``0.0`` for traces too short, flat or non-finite.

    Raises:
        ValueError: If the arrays differ in length, the floor is negative, or
            ``noise_scale`` is not finite and positive.
    """
    if not math.isfinite(noise_floor_sigma) or noise_floor_sigma < 0:
        raise ValueError("noise_floor_sigma must be finite and non-negative")
    if noise_scale is not None and (not math.isfinite(noise_scale) or noise_scale <= 0):
        raise ValueError("noise_scale must be finite and positive")
    x = np.asarray(frequencies, dtype=float).ravel()
    y = np.asarray(phase_values, dtype=float).ravel()
    if x.shape != y.shape:
        raise ValueError(
            f"frequencies and phase_values must have the same length, got {x.size} and {y.size}"
        )
    finite = np.isfinite(x) & np.isfinite(y)
    y = y[finite]
    if y.size < _MIN_TRACE_POINTS:
        return 0.0

    baseline = _circular_median(y)
    abs_deviation = np.abs(_wrap_phase(y - baseline))
    if noise_scale is not None:
        scale = max(float(noise_scale), PHASE_NOISE_FLOOR)
    else:
        scale = _estimate_trace_noise_scale(y, baseline=baseline)

    signal = _median3(abs_deviation) if despike else abs_deviation
    z_scores = signal / scale
    excess = np.clip(z_scores - noise_floor_sigma, 0.0, None)
    score = float(np.sum(excess))
    return score if math.isfinite(score) else 0.0


def score_mapping_grid(
    frequencies: ArrayLike,
    traces_grid: Sequence[Sequence[ArrayLike | None]],
    *,
    noise_floor_sigma: float = DEFAULT_NOISE_FLOOR_SIGMA,
    despike: bool = True,
) -> np.ndarray:
    """Score a full (qubit, candidate) grid using a shared per-candidate noise floor.

    Every trace in a column reads out the same resonator candidate at the same
    readout amplitude, and at most one qubit in the MUX is resonantly coupled to
    it. Estimating each column's noise scale as the lower quartile (25th
    percentile) of its per-trace noise scales adapts to each resonator's readout
    SNR while preventing a broad high-power response from inflating its own
    noise scale.

    The column scale only sets the noise floor a trace must exceed. The excess
    phase above that floor is normalized by one grid-wide scale (the median of
    the column scales), so candidates read out at different amplitudes compare
    by excess phase in rad: otherwise a quiet high-power column would weight a
    narrow crosstalk spike far above a true response on a noisier low-power
    column. With equal column scales the result matches per-column scoring.

    A column with telegraph (bimodal) readout noise is suppressed: when at least
    ``_TELEGRAPH_MIN_ROWS`` of its traces have an adjacent-difference sigma of at
    least ``_TELEGRAPH_MIN_DIFF_SIGMA`` rad and at least
    ``_TELEGRAPH_MIN_DIFF_MAD_RATIO`` times their MAD sigma, the MAD-based floor
    underestimates the jumps and would score the column above true responses
    elsewhere. Such a column scores ``0.0`` in every row and is left out of the
    grid-wide scale.

    Args:
        frequencies: Drive frequencies in GHz shared by every trace.
        traces_grid: Phase traces indexed ``[qubit_row][candidate_column]``;
            ``None`` marks an unmeasured pair (scored as ``0.0``).
        noise_floor_sigma: Robust z-score treated as the noise floor.
        despike: Whether to suppress isolated 1-point spikes before scoring.

    Returns:
        Score matrix with shape ``(n_rows, n_cols)``.
    """
    n_rows, n_cols = _grid_shape(traces_grid)
    scores = np.zeros((n_rows, n_cols), dtype=float)
    if n_rows == 0 or n_cols == 0:
        return scores

    x = np.asarray(frequencies, dtype=float).ravel()
    col_shared_scales, telegraph = _column_noise_scales(x, traces_grid)

    valid_scales = [scale for scale in col_shared_scales if scale is not None]
    grid_scale: float | None = (
        max(float(np.median(valid_scales)), PHASE_NOISE_FLOOR) if valid_scales else None
    )

    for column, shared_scale in enumerate(col_shared_scales):
        if telegraph[column]:
            continue
        weight = 1.0
        if shared_scale is not None and grid_scale is not None:
            weight = shared_scale / grid_scale
        for row in range(n_rows):
            trace = traces_grid[row][column]
            if trace is None:
                continue
            scores[row, column] = weight * score_1d_spectroscopy_trace(
                x,
                trace,
                noise_floor_sigma=noise_floor_sigma,
                noise_scale=shared_scale,
                despike=despike,
            )
    return scores


def detect_telegraph_columns(
    frequencies: ArrayLike,
    traces_grid: Sequence[Sequence[ArrayLike | None]],
) -> list[bool]:
    """Return which candidate columns :func:`score_mapping_grid` suppresses as telegraph noise.

    Args:
        frequencies: Drive frequencies in GHz shared by every trace.
        traces_grid: Phase traces indexed ``[qubit_row][candidate_column]``;
            ``None`` marks an unmeasured pair.

    Returns:
        One flag per column, ``True`` when the column scores ``0.0`` in every row.
    """
    _grid_shape(traces_grid)
    if len(traces_grid) == 0:
        return []
    x = np.asarray(frequencies, dtype=float).ravel()
    return _column_noise_scales(x, traces_grid)[1]


def _grid_shape(traces_grid: Sequence[Sequence[ArrayLike | None]]) -> tuple[int, int]:
    n_rows = len(traces_grid)
    n_cols = len(traces_grid[0]) if n_rows > 0 else 0
    if any(len(row) != n_cols for row in traces_grid):
        raise ValueError("traces_grid rows must all have the same length")
    return n_rows, n_cols


def _column_noise_scales(
    x: np.ndarray,
    traces_grid: Sequence[Sequence[ArrayLike | None]],
) -> tuple[list[float | None], list[bool]]:
    """Return each column's shared noise scale and whether it is telegraph noise.

    A telegraph column, or one without a usable trace, has no shared scale.
    """
    shared_scales: list[float | None] = []
    telegraph: list[bool] = []
    for column in range(len(traces_grid[0])):
        col_scales: list[float] = []
        n_telegraph = 0
        for row in traces_grid:
            trace = row[column]
            if trace is None:
                continue
            y = np.asarray(trace, dtype=float).ravel()
            if y.shape != x.shape:
                raise ValueError(
                    f"frequencies and phase_values must have the same length, "
                    f"got {x.size} and {y.size}"
                )
            valid = y[np.isfinite(x) & np.isfinite(y)]
            if valid.size >= _MIN_TRACE_POINTS:
                mad_sigma, diff_sigma = _trace_noise_scales(valid)
                col_scales.append(min(mad_sigma, diff_sigma))
                n_telegraph += _is_telegraph_trace(mad_sigma, diff_sigma)
        is_telegraph = n_telegraph >= _TELEGRAPH_MIN_ROWS
        telegraph.append(is_telegraph)
        shared_scales.append(
            max(float(np.percentile(col_scales, 25)), PHASE_NOISE_FLOOR)
            if col_scales and not is_telegraph
            else None
        )
    return shared_scales, telegraph


def score_mapping_grid_multi_power(
    frequencies: ArrayLike,
    traces_by_power: Sequence[Sequence[Sequence[ArrayLike | None]]],
    *,
    noise_floor_sigma: float = DEFAULT_NOISE_FLOOR_SIGMA,
    despike: bool = True,
) -> np.ndarray:
    """Score a (qubit, candidate) grid measured at several drive powers.

    Each power grid is scored on its own with :func:`score_mapping_grid`, so the
    shared per-candidate noise floor and the telegraph-column guard apply at
    every power. The result is the elementwise mean over powers: a response that
    persists across powers keeps its score, while a glitch at a single power is
    diluted. With one power the result equals :func:`score_mapping_grid`.

    Args:
        frequencies: Drive frequencies in GHz shared by every trace.
        traces_by_power: Phase traces indexed ``[power][qubit_row][candidate_column]``;
            ``None`` marks an unmeasured pair.
        noise_floor_sigma: Robust z-score treated as the noise floor.
        despike: Whether to suppress isolated 1-point spikes before scoring.

    Returns:
        Score matrix with shape ``(n_rows, n_cols)``.

    Raises:
        ValueError: If no power grid is given or the power grids differ in shape.
    """
    per_power = _score_per_power(
        frequencies, traces_by_power, noise_floor_sigma=noise_floor_sigma, despike=despike
    )
    return np.asarray(np.mean(per_power, axis=0), dtype=float)


def _score_per_power(
    frequencies: ArrayLike,
    traces_by_power: Sequence[Sequence[Sequence[ArrayLike | None]]],
    *,
    noise_floor_sigma: float,
    despike: bool,
) -> list[np.ndarray]:
    """Score each power grid with :func:`score_mapping_grid` after checking shapes."""
    if len(traces_by_power) == 0:
        raise ValueError("traces_by_power must contain at least one power grid")
    first = traces_by_power[0]
    n_rows = len(first)
    n_cols = len(first[0]) if n_rows > 0 else 0
    for grid in traces_by_power:
        if len(grid) != n_rows or any(len(row) != n_cols for row in grid):
            raise ValueError(
                f"every power grid in traces_by_power must have shape ({n_rows}, {n_cols})"
            )
    return [
        score_mapping_grid(frequencies, grid, noise_floor_sigma=noise_floor_sigma, despike=despike)
        for grid in traces_by_power
    ]


def _trace_noise_scales(
    phase_values: np.ndarray,
    *,
    baseline: float | None = None,
) -> tuple[float, float]:
    """Return ``(mad_sigma, diff_sigma)`` in rad for a finite phase trace.

    ``mad_sigma`` is the MAD of the wrapped deviation from the circular median
    (or ``baseline``); ``diff_sigma`` is the MAD of wrapped adjacent differences
    divided by ``sqrt(2)``, and equals ``mad_sigma`` for fewer than 2 points.
    Both are floored at ``PHASE_NOISE_FLOOR``.
    """
    center = _circular_median(phase_values) if baseline is None else baseline
    deviation = _wrap_phase(phase_values - center)
    mad_sigma = _floor_noise_scale(
        _MAD_TO_SIGMA * float(np.median(np.abs(deviation - np.median(deviation))))
    )
    if phase_values.size < 2:
        return mad_sigma, mad_sigma
    diffs = _wrap_phase(np.diff(phase_values))
    diff_sigma = _floor_noise_scale(
        _MAD_TO_SIGMA * float(np.median(np.abs(diffs))) / math.sqrt(2.0)
    )
    return mad_sigma, diff_sigma


def _floor_noise_scale(scale: float) -> float:
    if not math.isfinite(scale) or scale < PHASE_NOISE_FLOOR:
        return PHASE_NOISE_FLOOR
    return scale


def _is_telegraph_trace(mad_sigma: float, diff_sigma: float) -> bool:
    return (
        diff_sigma >= _TELEGRAPH_MIN_DIFF_SIGMA
        and diff_sigma / mad_sigma >= _TELEGRAPH_MIN_DIFF_MAD_RATIO
    )


def _estimate_trace_noise_scale(
    values: np.ndarray,
    *,
    baseline: float | None = None,
) -> float:
    """Estimate robust phase noise sigma in rad, resistant to broad responses."""
    return min(_trace_noise_scales(values, baseline=baseline))


def _median3(values: np.ndarray) -> np.ndarray:
    """3-point median filter with reflected boundaries to suppress isolated 1-point spikes."""
    if values.size < 3:
        return values
    padded = np.pad(values, 1, mode="reflect")
    return np.asarray(
        np.median(np.stack((padded[:-2], padded[1:-1], padded[2:]), axis=0), axis=0),
        dtype=float,
    )


def _abs_phase_deviation(values: np.ndarray) -> np.ndarray:
    """Return ``|Δφ|`` in ``[0, pi]`` relative to the circular median, keeping NaNs."""
    finite = np.isfinite(values)
    if not np.any(finite):
        return np.full_like(values, np.nan, dtype=float)
    baseline = _circular_median(values[finite])
    result = np.full(values.shape, np.nan, dtype=float)
    result[finite] = np.abs(_wrap_phase(values[finite] - baseline))
    return result


def _wrap_phase(values: np.ndarray) -> np.ndarray:
    return np.asarray((values + np.pi) % (2 * np.pi) - np.pi, dtype=float)


def _circular_median(values: np.ndarray) -> float:
    """Median of phases taken around their circular mean, robust to wrapping."""
    mean_angle = float(np.angle(np.mean(np.exp(1j * values))))
    return mean_angle + float(np.median(_wrap_phase(values - mean_angle)))


# ---------------------------------------------------------------------------
# Assignment
# ---------------------------------------------------------------------------


def solve_resonator_qubit_mapping(
    score_matrix: ArrayLike,
    qids: Sequence[str],
    candidates: Sequence[ResonatorCandidate],
    *,
    min_response_score: float = DEFAULT_MIN_RESPONSE_SCORE,
    min_margin_ratio: float = DEFAULT_MIN_MARGIN_RATIO,
) -> ResonatorQubitMappingResult:
    """Assign each qubit at most one candidate and each candidate at most one qubit.

    Cells scoring below ``min_response_score`` are treated as no response and
    never support an assignment. Every one-to-one assignment over the remaining
    cells is enumerated exactly, and the one with the highest total score wins.

    A qubit whose cells are all below the threshold is ``"no_response"``. An
    assigned qubit is ``"mapped"`` only when every alternative assignment that
    moves it loses by at least ``min_margin_ratio``: on the chain of changes
    through that qubit, the selected scores must be that many times the
    alternative's scores. Independent changes elsewhere in the MUX do not count.
    Otherwise, or when its significant candidates are all taken by stronger
    qubits, it is ``"ambiguous"``. A qubit must also win strictly, so an exact
    tie is ambiguous even with ``min_margin_ratio=1.0``.

    Args:
        score_matrix: Scores with one row per qubit and one column per candidate.
            NaN, infinite and negative scores count as no response.
        qids: Qubit IDs in row order.
        candidates: Candidates in column order.
        min_response_score: Minimum score of a significant response.
        min_margin_ratio: Minimum winning ratio for a mapped qubit, at least 1;
            ties are rejected regardless.

    Returns:
        The solved mapping.

    Raises:
        ValueError: On a shape mismatch, duplicate qids, invalid thresholds, or a
            problem larger than ``MAX_MAPPING_SIZE``.
    """
    if not math.isfinite(min_response_score) or min_response_score <= 0:
        raise ValueError("min_response_score must be finite and positive")
    if not math.isfinite(min_margin_ratio) or min_margin_ratio < 1.0:
        raise ValueError("min_margin_ratio must be finite and at least 1.0")
    qid_tuple = tuple(str(qid) for qid in qids)
    if len(set(qid_tuple)) != len(qid_tuple):
        raise ValueError(f"qids must be unique, got {list(qid_tuple)}")
    candidate_tuple = tuple(candidates)
    raw = np.asarray(score_matrix, dtype=float)
    if raw.ndim != 2 or raw.shape != (len(qid_tuple), len(candidate_tuple)):
        raise ValueError(
            f"score_matrix must have shape ({len(qid_tuple)}, {len(candidate_tuple)}), "
            f"got {raw.shape}"
        )
    if len(qid_tuple) > MAX_MAPPING_SIZE or len(candidate_tuple) > MAX_MAPPING_SIZE:
        raise ValueError(
            f"Exact mapping supports at most {MAX_MAPPING_SIZE} qubits and candidates, "
            f"got {len(qid_tuple)} x {len(candidate_tuple)}"
        )

    scores = np.where(np.isfinite(raw), raw, 0.0)
    scores = np.clip(scores, 0.0, None)
    significant = np.where(scores >= min_response_score, scores, 0.0)

    assignments = list(_enumerate_assignments(significant))
    totals = [_total(significant, assignment) for assignment in assignments]
    best_index = max(range(len(assignments)), key=lambda index: totals[index])
    best = assignments[best_index]
    best_total = totals[best_index]

    runner_up_total = 0.0
    global_margin = math.inf
    others = [index for index in range(len(assignments)) if index != best_index]
    if others:
        runner_up_index = max(others, key=lambda index: totals[index])
        runner_up_total = totals[runner_up_index]
        global_margin = _change_ratio(significant, best, assignments[runner_up_index])

    outcomes: dict[str, QubitMappingOutcome] = {}
    for row, qid in enumerate(qid_tuple):
        best_column = int(np.argmax(scores[row])) if scores.shape[1] else None
        row_best = float(scores[row, best_column]) if best_column is not None else 0.0
        if not np.any(significant[row] > 0):
            outcomes[qid] = QubitMappingOutcome(
                qid=qid,
                status="no_response",
                candidate_position=None,
                score=row_best,
                margin_ratio=math.nan,
                reason=(
                    f"best candidate score {row_best:.2f} is below "
                    f"min_response_score={min_response_score:g}"
                ),
            )
            continue

        column = best[row]
        if column is None:
            outcomes[qid] = QubitMappingOutcome(
                qid=qid,
                status="ambiguous",
                candidate_position=None,
                score=row_best,
                margin_ratio=1.0,
                reason=(
                    "every candidate with a significant response is claimed by a stronger qubit"
                ),
            )
            continue

        margin = min(
            (
                _change_ratio(significant, best, alternative, around_row=row)
                for alternative in assignments
                if alternative[row] != column
            ),
            default=math.inf,
        )
        cell_score = float(scores[row, column])
        # An exact tie never maps, even with min_margin_ratio=1.0: the winner
        # would be an arbitrary pick among equally good assignments.
        strictly_wins = margin > 1.0 and not math.isclose(margin, 1.0)
        if strictly_wins and margin >= min_margin_ratio:
            status: MappingStatus = "mapped"
            reason = (
                f"candidate {column} wins with score {cell_score:.2f} and "
                f"margin_ratio {_format_ratio(margin)}"
            )
        else:
            status = "ambiguous"
            reason = (
                f"candidate {column} scores {cell_score:.2f}, but margin_ratio "
                f"{_format_ratio(margin)} is below min_margin_ratio={min_margin_ratio:g}"
                if strictly_wins
                else f"candidate {column} ties another assignment (margin_ratio "
                f"{_format_ratio(margin)})"
            )
        outcomes[qid] = QubitMappingOutcome(
            qid=qid,
            status=status,
            candidate_position=column,
            score=cell_score,
            margin_ratio=margin,
            reason=reason,
        )

    return ResonatorQubitMappingResult(
        qids=qid_tuple,
        candidates=candidate_tuple,
        score_matrix=scores,
        outcomes=outcomes,
        best_total_score=best_total,
        runner_up_total_score=runner_up_total,
        margin_ratio=global_margin,
        min_response_score=float(min_response_score),
        min_margin_ratio=float(min_margin_ratio),
    )


@dataclass(frozen=True)
class MultiPowerMappingResult:
    """Mapping chosen among the power-averaged and single-power score matrices.

    Attributes:
        mapping: Selected mapping; its ``score_matrix`` is the matrix it was solved on.
        mean_mapping: Mapping solved on the scores averaged over powers.
        selected_power: Drive power in dB of the selected single-power mapping, or
            ``None`` when the power-averaged mapping was kept.
        selected_power_index: Index into the input powers of the selected
            single-power mapping, or ``None`` when the power-averaged mapping was kept.
    """

    mapping: ResonatorQubitMappingResult
    mean_mapping: ResonatorQubitMappingResult
    selected_power: float | None
    selected_power_index: int | None

    @property
    def used_single_power(self) -> bool:
        """Whether a single-power mapping replaced the power-averaged one."""
        return self.selected_power_index is not None


def solve_resonator_qubit_mapping_multi_power(
    frequencies: ArrayLike,
    traces_by_power: Sequence[Sequence[Sequence[ArrayLike | None]]],
    qids: Sequence[str],
    candidates: Sequence[ResonatorCandidate],
    *,
    powers: Sequence[float] | None = None,
    noise_floor_sigma: float = DEFAULT_NOISE_FLOOR_SIGMA,
    despike: bool = True,
    min_response_score: float = DEFAULT_MIN_RESPONSE_SCORE,
    min_margin_ratio: float = DEFAULT_MIN_MARGIN_RATIO,
) -> MultiPowerMappingResult:
    """Solve the mapping on power-averaged scores, falling back to a single power.

    The power-averaged scores (as from :func:`score_mapping_grid_multi_power`)
    dilute a glitch at one power, but a high drive power whose crosstalk saturates
    every cell dominates the average and leaves the whole MUX ambiguous even when
    a lower power alone separates the qubits. Each power's score matrix is
    therefore also solved, and the mapping with the most ``"mapped"`` qubits wins.
    On a tie the power-averaged mapping is kept when it reaches the best count;
    otherwise the lowest power reaching it wins, as it carries the least crosstalk.
    With one power the result equals :func:`solve_resonator_qubit_mapping`.

    Args:
        frequencies: Drive frequencies in GHz shared by every trace.
        traces_by_power: Phase traces indexed ``[power][qubit_row][candidate_column]``;
            ``None`` marks an unmeasured pair.
        qids: Qubit IDs in row order.
        candidates: Candidates in column order.
        powers: Drive power in dB of each grid in ``traces_by_power``. Single
            powers are tried from the lowest; without it, in input order.
        noise_floor_sigma: Robust z-score treated as the noise floor.
        despike: Whether to suppress isolated 1-point spikes before scoring.
        min_response_score: Minimum score of a significant response.
        min_margin_ratio: Minimum winning ratio for a mapped qubit, at least 1.

    Returns:
        The selected mapping together with the power-averaged one.

    Raises:
        ValueError: If no power grid is given, the grids differ in shape,
            ``powers`` does not match the grids or is not finite, or the mapping
            inputs are invalid.
    """
    if powers is not None and len(powers) != len(traces_by_power):
        raise ValueError(
            f"powers must have one entry per power grid, got {len(powers)} for "
            f"{len(traces_by_power)} grids"
        )
    if powers is not None and not all(math.isfinite(float(power)) for power in powers):
        raise ValueError(f"powers must be finite, got {list(powers)}")
    per_power = _score_per_power(
        frequencies, traces_by_power, noise_floor_sigma=noise_floor_sigma, despike=despike
    )

    def solve(scores: np.ndarray) -> ResonatorQubitMappingResult:
        return solve_resonator_qubit_mapping(
            scores,
            qids,
            candidates,
            min_response_score=min_response_score,
            min_margin_ratio=min_margin_ratio,
        )

    mean_mapping = solve(np.asarray(np.mean(per_power, axis=0), dtype=float))
    if len(per_power) == 1:
        return MultiPowerMappingResult(
            mapping=mean_mapping,
            mean_mapping=mean_mapping,
            selected_power=None,
            selected_power_index=None,
        )

    order = list(range(len(per_power)))
    if powers is not None:
        order.sort(key=lambda index: float(powers[index]))

    best_mapping = mean_mapping
    best_index: int | None = None
    for index in order:
        mapping = solve(per_power[index])
        # Strictly more mapped qubits is required, so the mean and then the
        # lowest power win ties.
        if len(mapping.mapped_qids) > len(best_mapping.mapped_qids):
            best_mapping = mapping
            best_index = index

    return MultiPowerMappingResult(
        mapping=best_mapping,
        mean_mapping=mean_mapping,
        selected_power=(
            float(powers[best_index]) if powers is not None and best_index is not None else None
        ),
        selected_power_index=best_index,
    )


def _enumerate_assignments(significant: np.ndarray) -> Iterator[tuple[int | None, ...]]:
    """Yield every one-to-one partial assignment over significant cells.

    Rows map to a column index or ``None``; only cells with a positive score are
    used, so assignments that differ only on insignificant cells are not repeated.
    """
    n_rows, _ = significant.shape
    options = [
        [None, *(int(column) for column in np.flatnonzero(significant[row] > 0))]
        for row in range(n_rows)
    ]
    for assignment in itertools.product(*options):
        used = [column for column in assignment if column is not None]
        if len(used) == len(set(used)):
            yield assignment


def _total(significant: np.ndarray, assignment: tuple[int | None, ...]) -> float:
    return float(
        sum(significant[row, column] for row, column in enumerate(assignment) if column is not None)
    )


def _change_ratio(
    significant: np.ndarray,
    selected: tuple[int | None, ...],
    alternative: tuple[int | None, ...],
    *,
    around_row: int | None = None,
) -> float:
    """Selected scores over alternative scores on the rows the two disagree on.

    With ``around_row``, only the connected chain of changes through that row
    counts: rows are linked when one row's selected candidate is another's
    alternative candidate. Independent changes elsewhere, such as a tie between
    two other qubits, then do not dilute this row's margin.
    """
    changed = [
        row
        for row, (chosen, other) in enumerate(zip(selected, alternative, strict=True))
        if chosen != other
    ]
    rows = set(changed)
    if around_row is not None:
        rows = _change_component(selected, alternative, changed, around_row)
    selected_sum = 0.0
    alternative_sum = 0.0
    for row in rows:
        chosen = selected[row]
        other = alternative[row]
        if chosen is not None:
            selected_sum += float(significant[row, chosen])
        if other is not None:
            alternative_sum += float(significant[row, other])
    if alternative_sum <= 0:
        return math.inf if selected_sum > 0 else 1.0
    return selected_sum / alternative_sum


def _change_component(
    selected: tuple[int | None, ...],
    alternative: tuple[int | None, ...],
    changed: list[int],
    start: int,
) -> set[int]:
    """Changed rows reachable from ``start`` through shared candidates."""
    component = {start}
    frontier = [start]
    while frontier:
        row = frontier.pop()
        columns = {selected[row], alternative[row]} - {None}
        for other in changed:
            if other in component:
                continue
            if columns & ({selected[other], alternative[other]} - {None}):
                component.add(other)
                frontier.append(other)
    return component


def _format_ratio(value: float) -> str:
    return "inf" if math.isinf(value) else f"{value:.2f}"


# ---------------------------------------------------------------------------
# Publishing
# ---------------------------------------------------------------------------


def withheld_mapped_qids(
    result: ResonatorQubitMappingResult,
    retained_frequencies: Mapping[str, float | None],
    *,
    tolerance: float,
    min_override_ratio: float | None = 5.0,
) -> dict[str, str]:
    """Return the mapped qubits that must not publish, with the reason.

    A qubit that is not published keeps its stored resonator frequency. If a
    mapped qubit published the frequency that another, unpublished qubit keeps,
    both qubits would read the same resonator. Starting from the mapped qubits,
    any qubit whose candidate is still retained by an unpublished qubit is
    withheld, and this repeats until nothing changes, because a withheld qubit
    keeps its own frequency too. A complete swap among mapped qubits stays
    publishable; a partial chain that ends at an unpublished qubit is withheld.

    A holder that was measured and came out ``ambiguous`` or ``no_response``
    does not block the mapped qubit when the mapped qubit's score on the shared
    candidate is at least ``min_override_ratio`` times the holder's score on it:
    the measurement shows the resonator belongs to the mapped qubit, and the
    holder's stored value is the stale one. Unmeasured holders and withheld
    mapped qubits always block, because there is no score to compare.

    Args:
        result: Solved mapping.
        retained_frequencies: Stored resonator frequency of each MUX qubit in GHz,
            ``None`` when it has none. Qubits that were not measured belong here
            too.
        tolerance: Frequencies closer than this (GHz) are the same resonator.
        min_override_ratio: Minimum ratio of the mapped qubit's score to a
            measured, unmapped holder's score on the shared candidate for the
            mapped qubit to publish anyway. ``None`` disables the override.

    Returns:
        Withheld qid -> reason, in no particular order.
    """
    publishable = set(result.mapped_qids)
    withheld: dict[str, str] = {}
    changed = True
    while changed:
        changed = False
        for qid in sorted(publishable, key=result.qids.index):
            candidate = result.mapped_candidate(qid)
            if candidate is None:
                continue
            for other, frequency in retained_frequencies.items():
                if other == qid or other in publishable or frequency is None:
                    continue
                if abs(frequency - candidate.frequency) < tolerance:
                    if _overrides_unmapped_holder(result, qid, other, min_override_ratio):
                        continue
                    publishable.discard(qid)
                    withheld[qid] = (
                        f"candidate C{candidate.candidate_index} "
                        f"({candidate.frequency:.6f} GHz) is still retained by unmapped "
                        f"qid={other}"
                    )
                    changed = True
                    break
    return withheld


def _overrides_unmapped_holder(
    result: ResonatorQubitMappingResult,
    qid: str,
    holder: str,
    min_override_ratio: float | None,
) -> bool:
    """Return whether mapped ``qid`` clearly outscores ``holder`` on its candidate."""
    if min_override_ratio is None:
        return False
    holder_outcome = result.outcome(holder)
    if holder_outcome is None or holder_outcome.status not in ("ambiguous", "no_response"):
        return False
    position = result.outcomes[qid].candidate_position
    if position is None:
        return False
    winner_score = float(result.score_matrix[result.qids.index(qid), position])
    holder_score = float(result.score_matrix[result.qids.index(holder), position])
    if not math.isfinite(winner_score):
        return False
    return winner_score / max(holder_score, 1e-9) >= min_override_ratio
