"""Unit conversion backed by a single shared ``pint`` registry."""

from __future__ import annotations

import math
from typing import Any, Final

import pint

from qdash.common.units.types import FREQUENCY_UNITS, TIME_UNITS, Unit

ureg: Any = pint.UnitRegistry()
"""Shared registry; QDash count units are separate dimensions so they never convert to time."""
# pint's own ``au`` is the astronomical unit; QDash uses it for arbitrary units.
ureg.define("arbitrary_unit = [arbitrary] = au")
ureg.define("ndelay = [ndelay]")
ureg.define("word = [capture_word]")
ureg.define("sample = [sample] = _ = samples")

_PINT_ALIASES: Final[dict[str, str]] = {
    "": "dimensionless",
    "%": "percent",
    "μs": "us",
    "µs": "us",
    "a.u.": "au",
    "KHz": "kHz",
}
# Applied inside compound labels such as ``MHz/a.u.``.
_PINT_REPLACEMENTS: Final[tuple[tuple[str, str], ...]] = (
    ("a.u.", "au"),
    ("μs", "us"),
    ("µs", "us"),
    ("KHz", "kHz"),
)

# Case-insensitive spellings of the frequency and time units, as params files may write them.
_SCALED_UNITS_BY_KEY: Final[dict[str, Unit]] = {
    **{unit.value.lower(): unit for unit in FREQUENCY_UNITS | TIME_UNITS},
    "us": Unit.us,
    "µs": Unit.us,
}
# Logarithmic units convert only to themselves: QDash stores dB without saying whether it is
# a power ratio (10 log10) or an amplitude ratio (20 log10), so a linear value is ambiguous.
_LOGARITHMIC_PINT_UNITS: Final[frozenset[str]] = frozenset({"dB"})


def pint_unit_name(unit: str) -> str:
    """Normalize a QDash unit label to a pint unit name (``%`` → ``percent``, ``μs`` → ``us``)."""
    text = unit.strip()
    if text in _PINT_ALIASES:
        return _PINT_ALIASES[text]
    for alias, name in _PINT_REPLACEMENTS:
        text = text.replace(alias, name)
    return text


def _scale(value: float, factor: float) -> float:
    # pint derives factors through base units, so us -> ns comes out as 999.9999999999999.
    # Multiplying or dividing by the integral ratio instead rounds the result only once
    # (25.5 us is exactly 25500.0 ns).
    if factor >= 1:
        rounded = round(factor)
        if math.isclose(factor, rounded, rel_tol=1e-9):
            return value * rounded
        return value * factor
    inverse = round(1 / factor)
    if inverse >= 1 and math.isclose(1 / factor, inverse, rel_tol=1e-9):
        return value / inverse
    return value * factor


def require_finite_number(value: float) -> float:
    """Return ``value`` as a float.

    Raises:
        ValueError: If ``value`` is a bool, not a number, or not finite.
    """
    # bool is an int subclass; True must not convert as 1.
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"Expected a finite number, got {value!r}")  # noqa: TRY004 - invalid value; callers expect ValueError
    if not math.isfinite(value):
        raise ValueError(f"Expected a finite number, got {value!r}")
    return float(value)


def convert_unit(value: float, from_unit: Unit | str, to_unit: Unit | str) -> float:
    """Convert ``value`` from ``from_unit`` to ``to_unit``.

    ``dB`` converts only to ``dB``.

    Raises:
        ValueError: If ``value`` is a bool or not finite, a unit is unknown, the units have
            different dimensions, or a logarithmic unit is converted to another unit.
    """
    number = require_finite_number(value)
    source, target = pint_unit_name(from_unit), pint_unit_name(to_unit)
    if source in _LOGARITHMIC_PINT_UNITS or target in _LOGARITHMIC_PINT_UNITS:
        if source == target:
            return number
        raise ValueError(
            f"Cannot convert {from_unit!r} to {to_unit!r}: logarithmic units convert only "
            "to themselves"
        )
    try:
        factor = float(ureg.Quantity(1.0, source).to(target).magnitude)
    except pint.errors.DimensionalityError:
        raise ValueError(f"Cannot convert {from_unit!r} to {to_unit!r}") from None
    except (pint.errors.UndefinedUnitError, AttributeError, TypeError) as exc:
        raise ValueError(f"Unknown unit in {from_unit!r} -> {to_unit!r}: {exc}") from None
    return _scale(number, factor)


def scaled_unit(unit: Unit | str) -> Unit | None:
    """Return the frequency or time unit ``unit`` names, matching case-insensitively.

    ``None`` means ``unit`` is neither a frequency nor a time unit.
    """
    return _SCALED_UNITS_BY_KEY.get(unit.strip().lower())
