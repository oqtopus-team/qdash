"""Express calibration database inputs in the unit a task declares."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any, Final

from qdash.plugin_sdk import Unit, convert_unit, parse_unit, unit_family

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash.plugin_sdk import InputParameterSpec

# Legacy calibration documents spell kilohertz "KHz", which ``parse_unit`` rejects.
_LEGACY_STORED_UNITS: Final[dict[str, Unit]] = {"KHz": Unit.kHz}


def _parse_stored_unit(raw: str) -> Unit | None:
    text = raw.strip()
    legacy = _LEGACY_STORED_UNITS.get(text)
    if legacy is not None:
        return legacy
    try:
        return parse_unit(text)
    except ValueError:
        return None


def _finite_number(value: Any) -> int | float | None:
    """Return ``value`` as a finite number, parsing a numeric string, or ``None``.

    ``InputParameterModel`` coerces a numeric string such as ``"-0.35953"`` to a float, so
    such a string must be checked and converted like the number it becomes.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        try:
            value = float(value.strip())
        except ValueError:
            return None
    if isinstance(value, (int, float)) and math.isfinite(value):
        return value
    return None


def _in_declared_unit(
    name: str, declaration: InputParameterSpec, value: Any, error: Any, stored_unit: Any
) -> tuple[Any, Any, Any]:
    """Return a stored value, error, and unit expressed in the declared frequency or time unit.

    Values are returned unchanged when the declaration has no frequency or time unit, or
    when the stored value is not a finite number or numeric string; a missing stored unit
    then takes the declared unit. A numeric string is checked and converted as the number it
    parses to. A converted value carries its error through the same conversion.

    Raises:
        ValueError: If the stored unit is missing or empty, unknown, or in a different
            dimension than the declared unit. A stored frequency or time value without a
            unit has an unknown scale, so it is never read as if it were in the declared
            unit.

    """
    target = declaration.unit
    family = unit_family(target)
    number = _finite_number(value) if family is not None else None
    if number is None:
        # Nothing is converted, so a record without a unit keeps the declared label.
        return value, error, target if stored_unit is None else stored_unit
    if not isinstance(stored_unit, str) or not stored_unit.strip():
        raise ValueError(
            f"Input parameter {name!r} has no stored unit; cannot convert to the declared "
            f"{family} unit {str(target)!r}"
        )
    source = _parse_stored_unit(stored_unit)
    error_number = _finite_number(error)
    if source == target:
        return number, error if error_number is None else error_number, target
    if source is None or unit_family(source) != family:
        raise ValueError(
            f"Input parameter {name!r} is stored in {stored_unit!r}, which cannot be "
            f"converted to the declared {family} unit {str(target)!r}"
        )
    converted_error = error if error_number is None else convert_unit(error_number, source, target)
    return convert_unit(number, source, target), converted_error, target


def stored_input_in_declared_unit(
    name: str, declaration: InputParameterSpec, stored: Mapping[str, Any]
) -> tuple[Any, Any, Any]:
    """Return the value, error, and unit of a database record for ``declaration``.

    A record without ``value`` resolves to the declared default, which is already in the
    declared unit, with no error.

    Raises:
        ValueError: If the stored unit cannot be converted to the declared unit.

    """
    if "value" not in stored:
        return declaration.default, 0.0, declaration.unit
    stored_error = stored.get("error")
    return _in_declared_unit(
        name,
        declaration,
        stored["value"],
        0.0 if stored_error is None else stored_error,
        stored.get("unit"),
    )
