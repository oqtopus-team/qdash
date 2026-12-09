"""Unit rules of Qubex: its base units and the units its params files accept."""

from __future__ import annotations

from typing import Final

from qdash.common.units.convert import convert_unit, require_finite_number, scaled_unit
from qdash.common.units.types import FREQUENCY_UNITS, Unit

# Qubex ConfigLoader recognizes "us" and the micro sign (U+00B5), not Greek mu (U+03BC).
_QUBEX_UNRECOGNIZED_FILE_UNITS: Final[frozenset[str]] = frozenset({"μs"})


def _qubex_base(unit: Unit) -> Unit:
    return Unit.GHz if unit in FREQUENCY_UNITS else Unit.ns


def to_qubex_base(value: float, unit: Unit | str) -> float:
    """Convert a frequency to GHz or a time to ns, the base units of Qubex.

    Values in any other unit, such as ``a.u.`` or ``dB``, are returned unchanged.

    Raises:
        ValueError: If ``value`` is a bool or not finite.
    """
    require_finite_number(value)
    source = scaled_unit(unit)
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
    require_finite_number(value)
    if param_unit is None:
        return value
    source = scaled_unit(param_unit)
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
    target = scaled_unit(target_unit)
    if target is None or (target in FREQUENCY_UNITS) != (source in FREQUENCY_UNITS):
        raise ValueError(f"Cannot convert {param_unit!r} to the params file unit {target_unit!r}")
    return convert_unit(float(value), source, target)
