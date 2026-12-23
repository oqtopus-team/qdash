"""Unit conversion backed by a single shared ``pint`` registry."""

from __future__ import annotations

import math
import tokenize
from typing import Any, Final

import pint

from qdash.plugin_sdk.units import Unit, require_finite_number, scaled_unit

__all__ = [
    "convert_unit",
    "pint_unit_name",
    "require_finite_number",
    "scaled_unit",
    "ureg",
]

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


def convert_unit(value: float, from_unit: Unit | str, to_unit: Unit | str) -> float:
    """Convert ``value`` from ``from_unit`` to ``to_unit``.

    ``dB`` converts only to ``dB``.

    Raises:
        ValueError: If ``value`` is a bool or not finite, a unit is unknown or malformed, the
            units have different dimensions, or a logarithmic unit is converted to another unit.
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
    except (
        tokenize.TokenError,
        SyntaxError,
        AssertionError,
        pint.errors.DefinitionSyntaxError,
        ZeroDivisionError,
        KeyError,
    ):
        # Pint's expression parser raises these for malformed strings such as "ns (" or "1/".
        # Pint 0.25 raises TokenError/AssertionError where 0.26 raises DefinitionSyntaxError.
        # On both, a literal zero divisor ("1/0") raises ZeroDivisionError, and a zero power
        # ("ns ** 0") raises KeyError while Pint builds the unit container.
        raise ValueError(f"Malformed unit in {from_unit!r} -> {to_unit!r}") from None
    return _scale(number, factor)
