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

# Lenient spellings accepted for Qubex params files, which Qubex matches case-insensitively.
_SCALED_UNITS_BY_KEY: Final[dict[str, Unit]] = {
    **{unit.value.lower(): unit for unit in FREQUENCY_UNITS | TIME_UNITS},
    "us": Unit.us,
    "µs": Unit.us,
}
# Logarithmic units convert only to themselves: QDash stores dB without saying whether it is
# a power ratio (10 log10) or an amplitude ratio (20 log10), so a linear value is ambiguous.
_LOGARITHMIC_PINT_UNITS: Final[frozenset[str]] = frozenset({"dB"})
# Qubex ConfigLoader recognizes "us" and the micro sign (U+00B5), not Greek mu (U+03BC).
_QUBEX_UNRECOGNIZED_FILE_UNITS: Final[frozenset[str]] = frozenset({"μs"})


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


def _require_finite_number(value: float) -> float:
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
    number = _require_finite_number(value)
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


def _scaled_unit(unit: Unit | str) -> Unit | None:
    """Return the frequency or time unit ``unit`` names, matching case-insensitively."""
    return _SCALED_UNITS_BY_KEY.get(unit.strip().lower())


def _qubex_base(unit: Unit) -> Unit:
    return Unit.GHz if unit in FREQUENCY_UNITS else Unit.ns


def to_qubex_base(value: float, unit: Unit | str) -> float:
    """Convert a frequency to GHz or a time to ns, the base units of Qubex.

    Values in any other unit, such as ``a.u.`` or ``dB``, are returned unchanged.

    Raises:
        ValueError: If ``value`` is a bool or not finite.
    """
    _require_finite_number(value)
    source = _scaled_unit(unit)
    if source is None:
        return value
    return convert_unit(value, source, _qubex_base(source))


def convert_param_value_for_yaml(
    value: float | int | str,
    param_unit: str | None,
    file_unit: str | None,
) -> float | int | str:
    """Convert a parameter value into the unit a Qubex params file expects.

    A file that declares ``meta.unit`` receives the value in that unit. A file
    without one is read by Qubex in its base units, so frequencies are written
    in GHz and times in ns. Values whose unit is not a frequency or time unit,
    such as ``a.u.`` or ``dB``, are written unchanged.

    Raises:
        ValueError: If ``value`` is a bool or not finite, or ``file_unit`` uses Greek mu,
            which Qubex cannot read, or is not in the same dimension as ``param_unit``.
    """
    if isinstance(value, str):
        return value
    _require_finite_number(value)
    if param_unit is None:
        return value
    source = _scaled_unit(param_unit)
    if source is None:
        return value
    target_unit = file_unit.strip() if file_unit is not None else ""
    if not target_unit:
        return convert_unit(float(value), source, _qubex_base(source))
    if target_unit.lower() in _QUBEX_UNRECOGNIZED_FILE_UNITS:
        raise ValueError(
            f"Params file meta.unit {target_unit!r} uses Greek mu (U+03BC), which Qubex "
            "does not recognize; declare 'us' or 'µs' (U+00B5) instead"
        )
    target = _scaled_unit(target_unit)
    if target is None or (target in FREQUENCY_UNITS) != (source in FREQUENCY_UNITS):
        raise ValueError(f"Cannot convert {param_unit!r} to the params file unit {target_unit!r}")
    return convert_unit(float(value), source, target)
