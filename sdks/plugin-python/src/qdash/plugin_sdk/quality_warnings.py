"""Quality warnings several calibration tasks report on results they still accept.

A frequency estimated within a few MHz of the range it was searched in is often the range
clipping a peak that lies outside it, rather than the peak itself.
"""

from __future__ import annotations

import math

from qdash.plugin_sdk.parameters import TaskWarning, _is_bool_like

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
    frequency: float,
    low: float,
    high: float,
    *,
    range_name: str,
    parameter_name: str = "coarse_qubit_frequency",
    margin_ghz: float = FREQUENCY_EDGE_MARGIN_GHZ,
) -> TaskWarning | None:
    """A warning when ``frequency`` lies within ``margin_ghz`` of ``[low, high]``'s bounds.

    ``range_name`` names the range in the message, e.g. ``window`` or ``sweep``, and
    ``parameter_name`` names the estimated frequency. Returns None for an interior
    frequency, and for a bool or non-finite value, an empty range, or a negative margin,
    which leave nothing to compare against.
    """
    values = (frequency, low, high, margin_ghz)
    if any(_is_bool_like(value) or not math.isfinite(value) for value in values):
        return None
    if low >= high or margin_ghz < 0:
        return None
    edge = min(abs(frequency - low), abs(frequency - high))
    if edge > margin_ghz + FLOAT_TOLERANCE:
        return None
    return TaskWarning(
        code=FREQUENCY_NEAR_WINDOW_EDGE,
        message=(
            f"{parameter_name}={frequency:.6g} GHz is {edge * 1000:.1f} MHz from the "
            f"{range_name} [{low:.6g}, {high:.6g}] GHz"
        ),
    )
