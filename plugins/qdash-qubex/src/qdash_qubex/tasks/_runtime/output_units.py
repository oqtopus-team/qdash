"""Express Qubex results in the storage unit a task declares for its outputs."""

from __future__ import annotations

import math
from typing import Any

import numpy as np

from qdash.plugin_sdk import Unit, convert_unit


def from_ghz(value: Any, unit: Unit | str) -> float | None:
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


def to_ghz(value: float, unit: Unit | str) -> float:
    """Convert a declared input value in ``unit`` to GHz, the frequency unit of Qubex."""
    return convert_unit(value, unit, Unit.GHz)


def from_ns(value: float, unit: Unit | str) -> float:
    """Convert a Qubex time in ns to ``unit``.

    A NaN or infinite value is returned unchanged rather than raising, so the
    output validation of the task still sees and rejects it; it is never coerced.
    """
    number = float(value)
    if not math.isfinite(number):
        return number
    return convert_unit(number, Unit.ns, unit)


def to_ns(value: float, unit: Unit | str) -> float:
    """Convert a time in ``unit`` to ns, the time unit of Qubex.

    A NaN or infinite value is returned unchanged, as in :func:`from_ns`.
    """
    number = float(value)
    if not math.isfinite(number):
        return number
    return convert_unit(number, unit, Unit.ns)
