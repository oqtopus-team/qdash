"""Quality warnings several calibration tasks report on results they still accept.

A frequency estimated within a few MHz of the range it was searched in is often the range
clipping a peak that lies outside it, rather than the peak itself.
"""

from __future__ import annotations

import math

from qdash.plugin_sdk.parameters import TaskWarning

__all__ = [
    "FLOAT_TOLERANCE",
    "FREQUENCY_EDGE_MARGIN_GHZ",
    "FREQUENCY_NEAR_WINDOW_EDGE",
    "frequency_edge_warning",
]

FREQUENCY_NEAR_WINDOW_EDGE = "frequency_near_window_edge"
# How close to a search bound a frequency is flagged (GHz): one 5 MHz grid step.
FREQUENCY_EDGE_MARGIN_GHZ = 0.005
# Absorbs float noise in frequencies stored on that grid.
FLOAT_TOLERANCE = 1e-9


def frequency_edge_warning(
    frequency: float, low: float, high: float, *, range_name: str
) -> TaskWarning | None:
    """A warning when ``frequency`` lies within 5 MHz of ``[low, high]``'s bounds, else None.

    ``range_name`` names the range in the message, e.g. ``window`` or ``sweep``.
    """
    if not all(math.isfinite(value) for value in (frequency, low, high)) or low >= high:
        return None
    edge = min(abs(frequency - low), abs(frequency - high))
    if edge > FREQUENCY_EDGE_MARGIN_GHZ + FLOAT_TOLERANCE:
        return None
    return TaskWarning(
        code=FREQUENCY_NEAR_WINDOW_EDGE,
        message=(
            f"coarse_qubit_frequency={frequency:.6g} GHz is {edge * 1000:.1f} MHz from the "
            f"{range_name} [{low:.6g}, {high:.6g}] GHz"
        ),
    )
