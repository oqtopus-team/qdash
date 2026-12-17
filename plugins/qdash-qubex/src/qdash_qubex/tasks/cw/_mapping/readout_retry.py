"""Single lower-readout-power retry of noisy candidate columns for CheckResonatorQubitMapping.

CheckResonatorSpectroscopy can store an optimal readout power a few dB too high.
The candidate column read out at that power then shows broadband noise for every
qubit driven, so a healthy qubit comes out ambiguous or the column is flagged as
telegraph noise. The candidate columns that qualify (see
:func:`~qdash_qubex.analysis.spectroscopy.readout_retry_columns`) are re-measured once
at a lower readout power, only for those columns, and the retried mapping is
kept only when it strictly increases the publishable qubits without losing any.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

import numpy as np

from qdash.plugin_sdk import run_logger
from qdash_qubex.analysis.spectroscopy import (
    MultiPowerMappingResult,
    ResonatorCandidate,
    ResonatorQubitMappingResult,
    accepts_readout_retry,
    lower_readout_power_candidate,
    publishable_qids,
    readout_retry_columns,
    replace_candidate_columns,
    replace_candidates,
    solve_resonator_qubit_mapping_multi_power,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

logger = logging.getLogger(__name__)

TracesByPower = list[list[list[np.ndarray | None]]]
"""Phase traces indexed ``[power][row][column]``; ``None`` marks an unmeasured pair."""


class RetryMeasurement(Protocol):
    """Measure every qubit against ``candidates`` at ``powers``.

    Records the raw spectroscopy into ``spectroscopy`` and returns the swept
    frequencies with traces indexed ``[power][row][k]`` for the ``k``-th candidate.
    """

    def __call__(
        self,
        *,
        candidates: list[ResonatorCandidate],
        powers: np.ndarray,
        frequencies: np.ndarray | None,
        spectroscopy: dict[str, Any],
    ) -> tuple[np.ndarray | None, TracesByPower]: ...


@dataclass(frozen=True)
class MappingState:
    """Candidates, traces and solved mapping that the task publishes from."""

    candidates: list[ResonatorCandidate]
    traces_by_power: TracesByPower
    selection: MultiPowerMappingResult
    withheld: dict[str, str]


def retry_noisy_columns_at_lower_readout_power(
    state: MappingState,
    *,
    frequencies: np.ndarray,
    powers: np.ndarray,
    qids: Sequence[str],
    step_db: float | None,
    thresholds: tuple[float, float],
    measure: RetryMeasurement,
    withhold: Callable[[ResonatorQubitMappingResult], dict[str, str]],
    spectroscopy: dict[str, Any],
    task_name: str,
) -> MappingState:
    """Re-measure qualifying candidate columns once at ``step_db`` and keep any improvement.

    All qualifying columns are retried together and their combined result is
    accepted or rejected as a whole, so the outcome is deterministic. On
    acceptance the retried columns' entries in ``spectroscopy`` are replaced by
    the retry's; on rejection ``spectroscopy`` is left untouched.

    Args:
        state: Mapping measured with the stored readout settings.
        frequencies: Drive frequencies in GHz shared by every trace.
        powers: Drive powers in dB of ``state.traces_by_power``, ascending.
        qids: Measured qubits in row order.
        step_db: Readout power change in dB; ``None`` or a non-negative value
            disables the retry.
        thresholds: ``(min_response_score, min_margin_ratio)`` of the solver.
        measure: Measures the retried candidates for every qubit.
        withhold: Returns the mapped qubits that must not publish.
        spectroscopy: Raw spectroscopy keyed ``"<label>@C<index>[@<power>dB]"``.
        task_name: Task name used in log messages.

    Returns:
        The retried state when it is accepted, otherwise ``state``.
    """
    if step_db is None or step_db >= 0.0:
        return state
    min_response_score, min_margin_ratio = thresholds
    initial = state.selection.mapping
    columns = readout_retry_columns(frequencies, state.traces_by_power, initial, min_response_score)
    if not columns:
        return state
    log = run_logger(logger)
    retried = [
        lower_readout_power_candidate(state.candidates[column], step_db) for column in columns
    ]
    names = ", ".join(f"C{candidate.candidate_index}" for candidate in retried)
    log.info(
        "[%s] candidate(s) %s are ambiguous or telegraph noise; "
        "retrying them once at %+g dB readout power",
        task_name,
        names,
        step_db,
    )
    retry_spectroscopy: dict[str, Any] = {}
    _, retry_traces = measure(
        candidates=retried, powers=powers, frequencies=frequencies, spectroscopy=retry_spectroscopy
    )
    traces_by_power = replace_candidate_columns(state.traces_by_power, retry_traces, columns)
    candidates = replace_candidates(state.candidates, retried)
    selection = solve_resonator_qubit_mapping_multi_power(
        frequencies,
        traces_by_power,
        list(qids),
        candidates,
        powers=powers.tolist(),
        min_response_score=min_response_score,
        min_margin_ratio=min_margin_ratio,
        withhold=withhold,
    )
    withheld = withhold(selection.mapping)
    before = publishable_qids(initial, state.withheld)
    after = publishable_qids(selection.mapping, withheld)
    if not accepts_readout_retry(initial, state.withheld, selection.mapping, withheld):
        lost = sorted(before - after)
        detail = f"it loses {lost}" if lost else "it publishes no additional qubit"
        log.info(
            "[%s] discarding the %+g dB readout retry of %s: %s; keeping the original mapping",
            task_name,
            step_db,
            names,
            detail,
        )
        return state
    log.info(
        "[%s] the %+g dB readout retry of %s recovered qid(s) %s",
        task_name,
        step_db,
        names,
        sorted(after - before),
    )
    retried_keys = {f"C{candidate.candidate_index}" for candidate in retried}
    # Drop every power's stale entry of a retried column: "<label>@C<index>[@...]".
    for key in [key for key in spectroscopy if key.split("@")[1] in retried_keys]:
        del spectroscopy[key]
    spectroscopy.update(retry_spectroscopy)
    return MappingState(candidates, traces_by_power, selection, withheld)
