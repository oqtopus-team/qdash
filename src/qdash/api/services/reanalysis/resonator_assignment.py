"""Which resonance of a resonator sweep is the requested qubit's, and its readout powers.

Resonances are assigned to MUX slots as the workflow assigns them: by the assignment order
the request or the stored task result gives, with partial-MUX slot guessing.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException

from qdash.analysis.spectroscopy import (
    NUM_RESONATORS,
    BareShiftBoundary,
    EstimateResonatorFrequencyConfig,
    Resonance,
    annotate_resonator_assignments,
    estimate_local_bare_shift_boundary,
    estimate_minimum_usable_power,
    estimate_optimal_powers,
    guess_sorted_slots_for_partial_mux,
    peak_positions_from_assignment_order,
    resolve_resonator_assignment_order,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    import plotly.graph_objs as go

    from qdash.api.schemas.reanalysis import ReanalyzeResonatorSpectroscopyParams

logger = logging.getLogger(__name__)

# Shown on the marked figure when a frequency window leaves a partial MUX unassigned.
WINDOWED_PARTIAL_MUX_MODE = "unassigned-partial-mux-in-frequency-window"


def pick_resonator_assignment_order(
    params: ReanalyzeResonatorSpectroscopyParams,
    stored_run_parameters: Mapping[str, Any],
) -> list[int]:
    """The override, the stored order, or the order of a stored legacy pattern."""
    if params.resonator_assignment_order is not None:
        return params.resonator_assignment_order

    stored_order = stored_run_parameters.get("resonator_assignment_order")
    if isinstance(stored_order, dict) and isinstance(stored_order.get("value"), list):
        return [int(offset) for offset in stored_order["value"]]

    # Read task results created before assignment orders were stored directly.
    pattern = None
    stored_pattern = stored_run_parameters.get("resonator_assignment_pattern")
    if isinstance(stored_pattern, dict) and "value" in stored_pattern:
        pattern = str(stored_pattern["value"])
    return list(resolve_resonator_assignment_order(pattern))


def estimate_resonator_powers(
    qid: str,
    ys: list[float],
    zs: list[list[float]],
    config: EstimateResonatorFrequencyConfig,
    resonances: list[Resonance],
    rejected: list[Resonance],
) -> tuple[list[BareShiftBoundary] | None, list[float] | None]:
    """Estimate local bare-shift boundaries and optimal powers as the workflow does.

    Returns ``(local_boundaries, optimal_powers)``; the boundaries cover the
    selected resonances followed by the rejected ones, and the optimal powers
    cover the selected ones. Both are ``None`` when the power analysis fails,
    so the frequency preview is still returned.
    """
    if not resonances and not rejected:
        return None, None
    try:
        minimum_usable_power = estimate_minimum_usable_power(
            ys,
            zs,
            config.low_power,
            correlation_coefficient_min=config.minimum_usable_power_correlation_coefficient_min,
        )
        local_boundaries = [
            estimate_local_bare_shift_boundary(ys, resonance)
            for resonance in [*resonances, *rejected]
        ]
        optimal_powers = estimate_optimal_powers(
            ys,
            local_boundaries[: len(resonances)],
            minimum_usable_power,
            fallback_low_power=config.low_power,
        )
    except Exception:
        logger.warning(
            "Resonator power analysis failed during reanalysis for qid=%s", qid, exc_info=True
        )
        return None, None
    return local_boundaries, optimal_powers


def resonance_index_for_qid(
    qid: str,
    xs: list[float],
    frequencies: list[float],
    *,
    assignment_order: list[int],
    marked_fig: go.Figure | None = None,
    guess_partial_mux: bool = True,
) -> int | None:
    """Return the index in ``frequencies`` of the requested qubit's resonance.

    Uses the workflow's assignment, including partial-MUX slot guessing. When
    ``marked_fig`` is given, each assigned resonance is labeled on it.

    With ``guess_partial_mux`` false, as when a frequency window cut the sweep,
    fewer than a full MUX of resonances is left unassigned: the window may have
    dropped any of the missing resonances, so which slots remain is unknown.
    """
    try:
        qid_int = int(qid)
    except ValueError as exc:
        raise HTTPException(
            status_code=400, detail=f"qid {qid!r} is not a valid integer qubit id."
        ) from exc
    if not frequencies:
        return None

    id_in_mux = qid_int % NUM_RESONATORS
    peak_positions = peak_positions_from_assignment_order(assignment_order)
    assigned_slot = peak_positions[id_in_mux]
    if guess_partial_mux or len(frequencies) >= NUM_RESONATORS:
        sorted_slots, assignment_mode = guess_sorted_slots_for_partial_mux(xs, frequencies)
    else:
        sorted_slots = [None] * len(frequencies)
        assignment_mode = WINDOWED_PARTIAL_MUX_MODE
    if marked_fig is not None:
        annotate_resonator_assignments(
            marked_fig,
            mux_index=qid_int // NUM_RESONATORS,
            sorted_slots=sorted_slots,
            frequencies=frequencies,
            peak_positions=peak_positions,
            assignment_mode=assignment_mode,
        )
    resonance_index = sorted_slots.index(assigned_slot) if assigned_slot in sorted_slots else None
    if resonance_index is not None and resonance_index < len(frequencies):
        return resonance_index

    logger.warning(
        "Resonator reanalysis for qid=%s produced %d frequencies (expected %d); "
        "assigned slot %d unavailable in mode %s.",
        qid,
        len(frequencies),
        NUM_RESONATORS,
        assigned_slot,
        assignment_mode,
    )
    return None
