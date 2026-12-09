"""Express calibration database inputs in the unit a task declares."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any, Final

from qdash.common.units import convert_unit
from qdash.plugin_sdk import Unit, parse_unit, unit_family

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


def _is_finite_number(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)


def _in_declared_unit(
    name: str, declaration: InputParameterSpec, value: Any, error: Any, stored_unit: Any
) -> tuple[Any, Any, Any]:
    """Return a stored value, error, and unit expressed in the declared frequency or time unit.

    Values are returned unchanged when the declaration has no frequency or time unit,
    when the stored unit is empty, or when the stored value is not a finite number. A
    converted value carries its error through the same conversion.

    Raises:
        ValueError: If the stored unit is unknown or in a different dimension than the
            declared unit.

    """
    target = declaration.unit
    family = unit_family(target)
    if family is None or not isinstance(stored_unit, str) or not stored_unit.strip():
        return value, error, stored_unit
    if not _is_finite_number(value):
        return value, error, stored_unit
    source = _parse_stored_unit(stored_unit)
    if source == target:
        return value, error, target
    if source is None or unit_family(source) != family:
        raise ValueError(
            f"Input parameter {name!r} is stored in {stored_unit!r}, which cannot be "
            f"converted to the declared {family} unit {target.value!r}"
        )
    converted_error = convert_unit(error, source, target) if _is_finite_number(error) else error
    return convert_unit(value, source, target), converted_error, target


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
        stored.get("unit", declaration.unit),
    )
