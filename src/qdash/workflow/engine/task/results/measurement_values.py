"""The finite-value rules every engine stage applies to measured and override values.

Output validation (``TaskResultProcessor``), publication (``ResultSaver``), quality metric
and R² judging, and plugin before-hook overrides all decide here whether a value is a
finite number, so a measured ``0`` stays a value, ``None`` stays missing, and NaN or
infinity is never stored.
"""

import math
import numbers
from collections.abc import Mapping, Sequence

from qdash.datamodel.task import TaskResultParameterModel
from qdash.plugin_sdk import ParameterModel


def is_invalid_measurement(value: object) -> bool:
    """Whether ``value`` cannot be stored as a measurement; ``None`` (missing) passes.

    A finite real number passes. A bool, NumPy bool, NaN, infinity, string (even ``"5.25"``,
    since a validated model never holds one), or any other object does not; such a value
    reaches here only by mutating or copying a model without validation.
    """
    if value is None:
        return False
    if isinstance(value, bool) or getattr(getattr(value, "dtype", None), "kind", None) == "b":
        return True
    if not isinstance(value, numbers.Real):
        return True
    if isinstance(value, numbers.Integral):
        return False
    return not math.isfinite(value)


def invalid_measured_field(value: object, error: object) -> tuple[str, object] | None:
    """The first of an output's ``value`` and ``error`` that cannot be stored, or ``None``.

    The single output-value rule shared by ``TaskResultProcessor`` and the result saver's
    persistence check: each field must pass :func:`is_invalid_measurement`. Returns the
    field name (``"value"`` or ``"error"``) and the offending item.
    """
    for field_name, item in (("value", value), ("error", error)):
        if is_invalid_measurement(item):
            return field_name, item
    return None


def measured_fields(parameter: object) -> tuple[object, object]:
    """The ``value`` and ``error`` of a parameter model, a mapping, or a bare value."""
    if isinstance(parameter, Mapping):
        return parameter.get("value"), parameter.get("error")
    if isinstance(parameter, (ParameterModel, TaskResultParameterModel)):
        return parameter.value, parameter.error
    return parameter, None


def is_non_finite_float(item: object) -> bool:
    """Whether ``item`` is a float NaN or infinity; any other object is not."""
    return isinstance(item, float) and not math.isfinite(item)


def has_non_finite_float(value: object) -> bool:
    """Whether ``value``, a scalar or a list or tuple of them, holds a float NaN or infinity."""
    items: Sequence[object] = value if isinstance(value, (list, tuple)) else (value,)
    return any(is_non_finite_float(item) for item in items)


def is_finite_number(item: object) -> bool:
    """Whether ``item`` is a finite ``int`` or ``float``, never a ``bool`` or a string."""
    if isinstance(item, bool) or not isinstance(item, (int, float)):
        return False
    return math.isfinite(item)
