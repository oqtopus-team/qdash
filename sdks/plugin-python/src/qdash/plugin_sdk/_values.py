"""Decode parameter values without NumPy: the checks every typed task accessor shares.

Private to the SDK. NumPy scalars are accepted where noted, but NumPy is never imported.
"""

import math
import numbers

from qdash.plugin_sdk.parameters import _is_bool_like
from qdash.plugin_sdk.units import Unit, convert_unit, normalize_unit_label


def _is_scalar_bool(value: object) -> bool:
    """Whether ``value`` is a Python bool or a NumPy boolean scalar, never an array.

    NumPy names its scalar ``bool_`` in 1.x and ``bool`` in 2.x; NumPy is never imported.
    """
    kind = type(value)
    return isinstance(value, bool) or (
        kind.__module__ == "numpy" and kind.__name__ in ("bool", "bool_")
    )


def _as_number(value: object, description: str) -> int | float:
    """Return ``value`` as a finite ``int`` or ``float``; NumPy numbers are converted.

    Raises:
        ValueError: ``value`` is a bool (Python or NumPy) or not finite.
        TypeError: ``value`` is not a real number.
    """
    if _is_bool_like(value):
        raise ValueError(f"{description} must be a number, not a bool: {value!r}")
    if not isinstance(value, numbers.Real):
        raise TypeError(f"{description} must be a number: {value!r}")
    if isinstance(value, numbers.Integral):
        return int(value)
    try:
        number = float(value)
    except OverflowError:
        number = math.inf
    if not math.isfinite(number):
        raise ValueError(f"{description} must be finite: {value!r}")
    return number


def _as_float(value: object, description: str) -> float:
    number = _as_number(value, description)
    try:
        return float(number)
    except OverflowError as e:
        raise ValueError(f"{description} must be finite: {value!r}") from e


def _as_int(value: object, description: str) -> int:
    number = _as_number(value, description)
    if isinstance(number, float) and not number.is_integer():
        raise ValueError(f"{description} must be an integer: {value!r}")
    return int(number)


def _convert_unit(value: float, stored: str, unit: Unit | str, description: str) -> float:
    """Return ``value``, stored in unit ``stored``, converted to ``unit``.

    Raises:
        ValueError: ``stored`` is empty or unknown, ``unit`` is in another unit family, or
            the converted value overflows to infinity.
    """
    target = normalize_unit_label(unit)
    source = normalize_unit_label(stored)
    if source == target:
        return value
    if source == Unit.none:
        raise ValueError(f"{description} has no unit to convert to {str(target)!r}")
    try:
        converted = convert_unit(value, source, target)
    except ValueError as e:
        raise ValueError(
            f"{description} in {str(source)!r} does not convert to {str(target)!r}: {e}"
        ) from e
    if not math.isfinite(converted):
        # A finite value can overflow when scaled to a smaller unit, such as 1e308 GHz in Hz.
        raise ValueError(f"{description} {value!r} {source} is not finite in {str(target)!r}")
    return converted
