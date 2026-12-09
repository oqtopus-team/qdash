"""Express Qubex results in the storage unit a task declares for its outputs."""

from __future__ import annotations

import math
from typing import Any

import numpy as np

from qdash.common.units import convert_unit
from qdash.plugin_sdk import Unit


def from_ghz(value: Any, unit: Unit) -> float | None:
    """Convert a Qubex frequency in GHz to ``unit``, or return ``None`` if it is unreadable.

    Anything ``float()`` reads as a finite number, such as a numpy scalar or a numeric
    string, is converted. Bools and missing, non-numeric, or non-finite values give ``None``,
    because an output parameter cannot hold them; validate the raw Qubex value instead.
    """
    if isinstance(value, (bool, np.bool_)):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return convert_unit(number, Unit.GHz, unit)


def to_ghz(value: float, unit: Unit) -> float:
    """Convert a declared input value in ``unit`` to GHz, the frequency unit of Qubex."""
    return convert_unit(value, unit, Unit.GHz)
