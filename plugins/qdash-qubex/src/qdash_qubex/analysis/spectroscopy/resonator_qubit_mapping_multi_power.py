"""Choose a resonator-to-qubit mapping among several drive powers.

A MUX is measured at a few drive powers. The power-averaged scores dilute a
glitch at one power, a low power avoids drive crosstalk, and a high power is
needed for a weakly coupled qubit. :func:`solve_resonator_qubit_mapping_multi_power`
picks the base mapping that publishes the most qubits, then maps the qubits it
left out on the candidates nobody claimed, one higher power at a time.
"""

from __future__ import annotations

import dataclasses
import math
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import numpy as np

from qdash_qubex.analysis.spectroscopy.resonator_qubit_mapping import (
    DEFAULT_MIN_MARGIN_RATIO,
    DEFAULT_MIN_RESPONSE_SCORE,
    DEFAULT_NOISE_FLOOR_SIGMA,
    QubitMappingOutcome,
    ResonatorCandidate,
    ResonatorQubitMappingResult,
    measured_cells,
    score_mapping_grids_per_power,
    solve_resonator_qubit_mapping,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from numpy.typing import ArrayLike

    WithholdPolicy = Callable[[ResonatorQubitMappingResult], Mapping[str, str]]
    """Return the mapped qubits of a mapping that must not publish, with the reason."""


@dataclass(frozen=True)
class MultiPowerMappingResult:
    """Mapping chosen among the power-averaged and single-power score matrices.

    Attributes:
        mapping: Selected mapping. Its ``score_matrix`` is the matrix the base
            mapping was solved on, except that the row of a promoted qubit holds
            that qubit's scores at the power it was promoted at. Its
            ``best_total_score``, ``runner_up_total_score`` and ``margin_ratio``
            describe the base assignment only: promoted rows come from other
            powers, which share no score scale with the base matrix, so there is
            no runner-up over the merged rows. Per-qubit ``outcomes`` are exact.
        mean_mapping: Mapping solved on the scores averaged over powers.
        selected_power: Drive power in dB of the selected single-power mapping, or
            ``None`` when the power-averaged mapping was kept.
        selected_power_index: Index into the input powers of the selected
            single-power mapping, or ``None`` when the power-averaged mapping was kept.
        promoted_power_indices: Qubits the base mapping left unmapped that a higher
            power mapped on the unused candidates, keyed by qid, with the index
            into the input powers that mapped them.
    """

    mapping: ResonatorQubitMappingResult
    mean_mapping: ResonatorQubitMappingResult
    selected_power: float | None
    selected_power_index: int | None
    promoted_power_indices: Mapping[str, int] = field(default_factory=dict)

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
    withhold: WithholdPolicy | None = None,
) -> MultiPowerMappingResult:
    """Solve the mapping on power-averaged scores, falling back to a single power.

    The power-averaged scores (as from
    :func:`~qdash_qubex.analysis.spectroscopy.score_mapping_grid_multi_power`)
    dilute a glitch at one power, but a high drive power whose crosstalk saturates
    every cell dominates the average and leaves the whole MUX ambiguous even when
    a lower power alone separates the qubits. Each power's score matrix is
    therefore also solved, and the mapping that publishes the most qubits wins.
    With ``withhold``, a qubit it withholds does not publish, so a very low power
    whose extra assignment only collides with a retained resonator does not beat
    a cleaner power; ties are broken by the number of ``"mapped"`` qubits. On a
    tie the power-averaged mapping is kept when it reaches the best count;
    otherwise the lowest power reaching it wins, as it carries the least crosstalk.

    One power for the whole MUX can still drop a weakly coupled qubit that
    responds only at a higher power. The qubits left unmapped are then solved
    again against the candidates no mapped qubit uses, at every power above the
    selected one (every power when the average was kept) in ascending order.
    A qubit that is ``"mapped"`` on that residual submatrix, with the same
    ``min_response_score`` and ``min_margin_ratio``, is promoted into the
    mapping. Mapped qubits are never changed. With ``withhold``, a promotion is
    accepted only when the promoted qubit publishes and every qubit that
    published before still does: a promoted qubit on a resonator that another
    qubit keeps would otherwise be withheld and, in turn, withhold a mapped
    qubit that had overridden it as an unmapped holder. A rejected promotion
    leaves its qubit and candidate free for the higher powers that follow. With one power the result equals
    :func:`~qdash_qubex.analysis.spectroscopy.solve_resonator_qubit_mapping`.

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
        withhold: Returns the mapped qubits of a mapping that must not publish;
            ``None`` ranks mappings by their mapped qubits alone.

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
    per_power = score_mapping_grids_per_power(
        frequencies, traces_by_power, noise_floor_sigma=noise_floor_sigma, despike=despike
    )
    measured_per_power = [measured_cells(grid) for grid in traces_by_power]
    # A cell missing at any power has a diluted mean, so the mean counts it as unmeasured.
    measured_at_every_power = np.logical_and.reduce(measured_per_power)

    def solve(
        scores: np.ndarray,
        rows: Sequence[str] = qids,
        columns: Sequence[ResonatorCandidate] = candidates,
        measured: np.ndarray | None = None,
    ) -> ResonatorQubitMappingResult:
        return solve_resonator_qubit_mapping(
            scores,
            rows,
            columns,
            min_response_score=min_response_score,
            min_margin_ratio=min_margin_ratio,
            measured_mask=None if measured is None or measured.all() else measured,
        )

    def rank(mapping: ResonatorQubitMappingResult) -> tuple[int, int]:
        mapped = set(mapping.mapped_qids)
        withheld = set(withhold(mapping)) if withhold is not None else set()
        return len(mapped - withheld), len(mapped)

    mean_mapping = solve(
        np.asarray(np.mean(per_power, axis=0), dtype=float), measured=measured_at_every_power
    )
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
    best_rank = rank(mean_mapping)
    best_index: int | None = None
    for index in order:
        mapping = solve(per_power[index], measured=measured_per_power[index])
        mapping_rank = rank(mapping)
        # A strictly better rank is required, so the mean and then the lowest
        # power win ties.
        if mapping_rank > best_rank:
            best_mapping, best_rank, best_index = mapping, mapping_rank, index

    higher = order if best_index is None else order[order.index(best_index) + 1 :]
    merged = best_mapping
    promoted: dict[str, int] = {}
    for index in higher:
        rows = [row for row, qid in enumerate(merged.qids) if qid not in merged.mapped_qids]
        used = {merged.outcomes[qid].candidate_position for qid in merged.mapped_qids}
        columns = [column for column in range(len(merged.candidates)) if column not in used]
        if not rows or not columns:
            break
        power_scores = np.clip(np.nan_to_num(per_power[index], nan=0.0, posinf=0.0), 0.0, None)
        residual = solve(
            power_scores[np.ix_(rows, columns)],
            [merged.qids[row] for row in rows],
            [merged.candidates[column] for column in columns],
        )
        label = f"{float(powers[index]):g} dB" if powers is not None else f"power #{index}"
        for row in rows:
            outcome = residual.outcomes[merged.qids[row]]
            if outcome.status != "mapped" or outcome.candidate_position is None:
                continue
            proposed = _promote(
                merged,
                row,
                columns[outcome.candidate_position],
                outcome,
                power_scores,
                label,
                measured_per_power[index],
            )
            if withhold is not None and not _keeps_publishing(
                merged, proposed, merged.qids[row], withhold
            ):
                continue
            merged = proposed
            promoted[merged.qids[row]] = index

    return MultiPowerMappingResult(
        mapping=merged,
        mean_mapping=mean_mapping,
        selected_power=(
            float(powers[best_index]) if powers is not None and best_index is not None else None
        ),
        selected_power_index=best_index,
        promoted_power_indices=promoted,
    )


def _keeps_publishing(
    current: ResonatorQubitMappingResult,
    proposed: ResonatorQubitMappingResult,
    qid: str,
    withhold: WithholdPolicy,
) -> bool:
    """Whether promoting ``qid`` publishes it without withholding a qubit that published."""
    publishable = set(current.mapped_qids) - set(withhold(current))
    proposed_publishable = set(proposed.mapped_qids) - set(withhold(proposed))
    return qid in proposed_publishable and publishable <= proposed_publishable


def _promote(
    mapping: ResonatorQubitMappingResult,
    row: int,
    column: int,
    outcome: QubitMappingOutcome,
    power_scores: np.ndarray,
    power_label: str,
    power_measured: np.ndarray | None = None,
) -> ResonatorQubitMappingResult:
    """Return ``mapping`` with the qubit of ``row`` mapped to ``column`` as the residual solved.

    ``outcome`` comes from the residual submatrix of ``power_scores``; the
    qubit's score row is replaced by its row of ``power_scores`` so the merged
    score matrix agrees with its outcome, and ``power_scores`` is recorded in
    ``override_score_matrices`` so a holder override compares the qubit with the
    holder at the same power, with ``power_measured`` as its measured mask so an
    unmeasured holder cell at that power blocks the override. Every other qubit, and the aggregate
    ``best_total_score``, ``runner_up_total_score`` and ``margin_ratio`` of the
    base assignment, are kept as they are.
    """
    qid = mapping.qids[row]
    margin = "inf" if math.isinf(outcome.margin_ratio) else f"{outcome.margin_ratio:.2f}"
    outcomes = dict(mapping.outcomes)
    outcomes[qid] = QubitMappingOutcome(
        qid=qid,
        status="mapped",
        candidate_position=column,
        score=outcome.score,
        margin_ratio=outcome.margin_ratio,
        reason=(
            f"candidate {column} wins with score {outcome.score:.2f} and margin_ratio "
            f"{margin} among the unmapped qubits and unused candidates at {power_label}"
        ),
    )
    scores = mapping.score_matrix.copy()
    scores[row] = power_scores[row]
    override_measured_masks = {
        key: mask for key, mask in mapping.override_measured_masks.items() if key != qid
    }
    if power_measured is not None and not power_measured.all():
        override_measured_masks[qid] = power_measured
    return dataclasses.replace(
        mapping,
        outcomes=outcomes,
        score_matrix=scores,
        override_score_matrices={**mapping.override_score_matrices, qid: power_scores},
        override_measured_masks=override_measured_masks,
    )
