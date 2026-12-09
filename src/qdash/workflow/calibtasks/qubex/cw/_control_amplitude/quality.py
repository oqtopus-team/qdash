"""Quality warnings CheckControlAmplitude attaches to a published result."""

from collections.abc import Mapping
from typing import Any

import numpy as np

from qdash.datamodel.task import TaskWarning
from qdash.workflow.calibtasks.quality_warnings import FLOAT_TOLERANCE, frequency_edge_warning
from qdash.workflow.calibtasks.qubex.cw._control_amplitude.fit import finite

# A coarse control amplitude at or above this is at the drive ceiling.
SATURATED_CONTROL_AMPLITUDE = 0.99
LOW_FIT_R2 = "low_fit_r2"


def rejected_fit_warning(result: Mapping[str, Any]) -> TaskWarning:
    """Why no attempt was accepted, naming the best observed R²."""
    attempts = result.get("attempts") or []
    min_r2 = finite(result.get("min_r2"))
    best_r2 = finite(result.get("r2"))
    best = "no converged fit" if best_r2 is None else f"best R²={best_r2:.3f}"
    amplitude = finite(result.get("control_amplitude"))
    at = "" if amplitude is None else f" at control_amplitude={amplitude:.6g}"
    gate = "" if min_r2 is None else f" (min R²={min_r2:g})"
    reason = result.get("fit_reason")
    detail = f"; {reason}" if reason else ""
    return TaskWarning(
        code=LOW_FIT_R2,
        message=(
            f"No sqrt-Lorentzian fit accepted over {len(attempts)} drive amplitude(s){gate}: "
            f"{best}{at}{detail}; kept the input control_frequency"
        ),
    )


def quality_warnings(
    amplitude: float | None,
    fitted_frequency: float | None,
    sweep: np.ndarray | None,
) -> list[TaskWarning]:
    """Borderline signals on an accepted result: a saturated drive, or a fit at the sweep edge.

    ``sweep`` is the drive sweep the fit ran over, or None when it is unknown.
    """
    warnings: list[TaskWarning] = []
    if amplitude is not None and amplitude >= SATURATED_CONTROL_AMPLITUDE - FLOAT_TOLERANCE:
        warnings.append(
            TaskWarning(
                code="amplitude_saturated",
                message=(
                    f"coarse_control_amplitude={amplitude:.6g} (>= {SATURATED_CONTROL_AMPLITUDE})"
                ),
            )
        )
    if fitted_frequency is not None and sweep is not None and len(sweep) > 0:
        edge = frequency_edge_warning(
            fitted_frequency, float(sweep[0]), float(sweep[-1]), range_name="sweep"
        )
        if edge is not None:
            warnings.append(edge)
    return warnings
