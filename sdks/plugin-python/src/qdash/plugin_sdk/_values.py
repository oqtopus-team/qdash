"""Decode parameter values without NumPy: the checks every typed task accessor shares.

Private to the SDK. NumPy scalars are accepted where noted, but NumPy is never imported.
"""

import math
import numbers
from typing import Any

from qdash.plugin_sdk.parameters import SWEEP_VALUE_TYPES, _is_bool_like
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


def _sweep_points(value_type: str, value: object, description: str) -> list[int | float]:
    """Return the points a sweep run parameter value describes, expanded without NumPy.

    Raises:
        TypeError: ``value`` is not a sequence, or a point or bound is not a number.
        ValueError: ``value_type`` is not a sweep, a point or bound is a bool, not finite,
            or (for ``range``) not integral, the step is zero, or the sweep has no points.
    """
    if isinstance(value, (str, bool)) or not isinstance(value, (list, tuple)):
        raise TypeError(f"{description} must be a sweep: {value!r}")
    if value_type == "list":
        points: list[int | float] = [_as_number(p, f"{description} point") for p in value]
    elif value_type in SWEEP_VALUE_TYPES:
        if len(value) != 3:
            raise ValueError(f"{description} {value_type} needs three values: {value!r}")
        points = _expand_sweep(value_type, tuple(value), description)
    else:
        raise ValueError(f"{description} has value_type {value_type!r}, which is not a sweep")
    if not points:
        raise ValueError(f"{description} sweep {value_type}{tuple(value)!r} has no points")
    return points


def _expand_sweep(value_type: str, bounds: tuple[Any, ...], description: str) -> list[int | float]:
    """Expand a sweep constructor the way NumPy (or ``range``) would, in pure Python."""
    if value_type == "range":
        start, stop, step = (_as_int(bound, f"{description} bound") for bound in bounds)
        if step == 0:
            raise ValueError(f"{description} range step must not be zero")
        return list(range(start, stop, step))
    first, second, third = (_as_float(bound, f"{description} bound") for bound in bounds)
    if value_type == "np.arange":
        if third == 0:
            raise ValueError(f"{description} np.arange step must not be zero")
        count = max(0, math.ceil((second - first) / third))
        return [first + index * third for index in range(count)]
    num = _as_int(third, f"{description} point count")
    if num < 0:
        raise ValueError(f"{description} point count must not be negative: {num}")
    points = _linspace(first, second, num)
    if value_type == "np.logspace":
        try:
            return [_as_float(10.0**point, f"{description} point") for point in points]
        except OverflowError as e:
            raise ValueError(f"{description} np.logspace point is not finite") from e
    return list(points)


def _linspace(start: float, stop: float, num: int) -> list[float]:
    if num == 1:
        return [start]
    step = (stop - start) / (num - 1) if num > 1 else 0.0
    points = [start + index * step for index in range(num)]
    if points:
        # NumPy sets the endpoint exactly, so rounding never moves it.
        points[-1] = stop
    return points
