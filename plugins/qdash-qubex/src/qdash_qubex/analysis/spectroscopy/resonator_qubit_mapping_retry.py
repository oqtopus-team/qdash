"""Lower-readout-power retry of candidate columns in the resonator-to-qubit mapping.

A resonator whose stored readout power is too high can read out broadband noise
for every qubit driven, so its candidate column shows telegraph noise or makes a
healthy qubit ambiguous. These pure helpers pick the columns worth re-measuring
once at a lower readout power, build the retried candidates, splice the new
traces into the grid, and decide whether the retried mapping may replace the
original one.
"""

from __future__ import annotations

import dataclasses
import math
from typing import TYPE_CHECKING, TypeVar

from qdash_qubex.analysis.spectroscopy.resonator_qubit_mapping import (
    ResonatorCandidate,
    ResonatorQubitMappingResult,
    detect_telegraph_columns,
)

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping, Sequence

    import numpy as np
    from numpy.typing import ArrayLike

DEFAULT_READOUT_POWER_RETRY_STEP_DB = -5.0
"""Readout power change in dB of the single retry of a noisy candidate column."""


_Trace = TypeVar("_Trace", bound="np.ndarray | None")


def readout_retry_columns(
    frequencies: ArrayLike,
    traces_by_power: Sequence[Sequence[Sequence[ArrayLike | None]]],
    mapping: ResonatorQubitMappingResult,
    min_response_score: float,
) -> list[int]:
    """Return the candidate columns to re-measure at a lower readout power, ascending.

    A column qualifies when no qubit is mapped to it and either it is telegraph
    noise at any measured drive power, or an ambiguous qubit selected it or
    responds on it with at least ``min_response_score``. Columns of qubits that
    simply did not respond (no telegraph noise, no ambiguous involvement) are
    left alone, as are columns already mapped.

    Args:
        frequencies: Drive frequencies in GHz shared by every trace.
        traces_by_power: Phase traces indexed ``[power][qubit_row][candidate_column]``.
        mapping: Mapping solved from ``traces_by_power``.
        min_response_score: Minimum score of a significant response.
    """
    columns = len(mapping.candidates)
    mapped = {
        outcome.candidate_position
        for outcome in mapping.outcomes.values()
        if outcome.status == "mapped"
    }
    telegraph = [False] * columns
    for grid in traces_by_power:
        for column, flag in enumerate(detect_telegraph_columns(frequencies, grid)):
            telegraph[column] = telegraph[column] or flag
    involved = [False] * columns
    for row, qid in enumerate(mapping.qids):
        outcome = mapping.outcomes[qid]
        if outcome.status != "ambiguous":
            continue
        for column in range(columns):
            if (
                outcome.candidate_position == column
                or mapping.score_matrix[row, column] >= min_response_score
            ):
                involved[column] = True
    return [
        column
        for column in range(columns)
        if column not in mapped and (telegraph[column] or involved[column])
    ]


def lower_readout_power_candidate(
    candidate: ResonatorCandidate, step_db: float
) -> ResonatorCandidate:
    """Return ``candidate`` with its readout power changed by ``step_db`` dB.

    The amplitude scales by ``10 ** (step_db / 20)`` and a stored optimal power
    moves by ``step_db``; a candidate without one keeps none.

    Raises:
        ValueError: If ``step_db`` is not finite.
    """
    if not math.isfinite(step_db):
        raise ValueError(f"step_db must be finite, got {step_db}")
    return dataclasses.replace(
        candidate,
        readout_amplitude=candidate.readout_amplitude * 10.0 ** (step_db / 20.0),
        optimal_power=None
        if candidate.optimal_power is None
        else candidate.optimal_power + step_db,
    )


def replace_candidate_columns(
    traces_by_power: Sequence[Sequence[Sequence[_Trace]]],
    retry_traces_by_power: Sequence[Sequence[Sequence[_Trace]]],
    columns: Sequence[int],
) -> list[list[list[_Trace]]]:
    """Return a copy of ``traces_by_power`` with ``columns`` taken from the retry.

    Args:
        traces_by_power: Original traces indexed ``[power][row][column]``;
            ``None`` marks an unmeasured pair.
        retry_traces_by_power: Retried traces indexed ``[power][row][k]``, where
            ``k`` is the position of the column in ``columns``.
        columns: Candidate columns that were re-measured.

    Raises:
        ValueError: If the retry does not cover the same powers and rows, or a
            row does not hold one trace per retried column.
    """
    if len(retry_traces_by_power) != len(traces_by_power):
        raise ValueError("retry traces must cover the same drive powers")
    replaced: list[list[list[_Trace]]] = []
    for grid, retry_grid in zip(traces_by_power, retry_traces_by_power, strict=True):
        if len(retry_grid) != len(grid):
            raise ValueError("retry traces must cover the same qubit rows")
        rows: list[list[_Trace]] = []
        for row, retry_row in zip(grid, retry_grid, strict=True):
            if len(retry_row) != len(columns):
                raise ValueError("each retry row needs one trace per retried column")
            new_row = list(row)
            for column, trace in zip(columns, retry_row, strict=True):
                new_row[column] = trace
            rows.append(new_row)
        replaced.append(rows)
    return replaced


def replace_candidates(
    candidates: Sequence[ResonatorCandidate], retried: Sequence[ResonatorCandidate]
) -> list[ResonatorCandidate]:
    """Return ``candidates`` with each retried candidate in place of its original."""
    by_index = {candidate.candidate_index: candidate for candidate in retried}
    return [by_index.get(candidate.candidate_index, candidate) for candidate in candidates]


def publishable_qids(mapping: ResonatorQubitMappingResult, withheld: Collection[str]) -> set[str]:
    """Return the mapped qubits that are not withheld."""
    return set(mapping.mapped_qids) - set(withheld)


def accepts_readout_retry(
    initial: ResonatorQubitMappingResult,
    initial_withheld: Mapping[str, str],
    retried: ResonatorQubitMappingResult,
    retried_withheld: Mapping[str, str],
) -> bool:
    """Whether the retried mapping strictly improves on the initial one.

    The retry is accepted only when every qubit that published before still
    publishes and at least one more qubit does, so a retry never costs a
    qubit its verified mapping.
    """
    before = publishable_qids(initial, initial_withheld)
    after = publishable_qids(retried, retried_withheld)
    return before.issubset(after) and len(after) > len(before)
