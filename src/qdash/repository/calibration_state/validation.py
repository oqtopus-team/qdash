"""Input checks every calibration state write applies before it touches storage.

A parameter name becomes one field path (``data.<name>``), so it must be a single safe
field name. A measured ``value`` or ``error`` keeps the scientific semantics of the plugin
contract: a measured ``0`` stays a value and ``None`` means missing, while a bool, NaN, an
infinity, or a string that parses to one is never stored.
"""

from __future__ import annotations

import math
import numbers
from collections.abc import Mapping
from decimal import Decimal
from typing import TYPE_CHECKING

from pydantic import BaseModel

if TYPE_CHECKING:
    from collections.abc import Sequence

    from qdash.repository.calibration_state.types import CalibrationTarget

_MEASURED_FIELDS = ("value", "error")
_TARGET_TYPES = frozenset({"qubit", "coupling"})


def check_target(target: CalibrationTarget) -> None:
    """Refuse a target without a chip, a qid, or a known type."""
    if not target.chip_id or not target.qid:
        raise ValueError("A calibration target needs a chip ID and a qid")
    check_target_type(target.target_type)


def check_target_type(target_type: str) -> None:
    """Refuse a target type other than qubit and coupling."""
    if target_type not in _TARGET_TYPES:
        raise ValueError(f"Unknown calibration target type '{target_type}'")


def check_bulk_read(
    project_id: str,
    chip_id: str,
    target_type: str,
    qids: Sequence[str],
    names: Sequence[str] | None,
) -> list[str]:
    """Check a read of many targets of one project, chip and type, before any query, and
    return its distinct qids in order. Raises ``ValueError`` as a read of one target would
    for the same project, chip, type, qid or parameter name, even when there is no qid."""
    if not project_id:
        raise ValueError("Only a calibration target in a project can be read")
    if not chip_id:
        raise ValueError("A calibration target needs a chip ID and a qid")
    check_target_type(target_type)
    if names is not None:
        for name in names:
            check_parameter_name(name)
    unique = list(dict.fromkeys(qids))
    if not all(unique):
        raise ValueError("A calibration target needs a chip ID and a qid")
    return unique


def check_parameter_name(name: object) -> str:
    """Return ``name`` when it can be written as one ``data`` field, else raise ``ValueError``."""
    if (
        not isinstance(name, str)
        or not name
        or "." in name
        or "\x00" in name
        or name.startswith("$")
    ):
        raise ValueError(f"Parameter name {name!r} cannot be written as one field")
    return name


def _measurement_problem(item: object) -> str | None:
    """Why ``item`` cannot be a measured ``value`` or ``error``, or None when it can.

    ``None``, finite real numbers (not bools), and strings that do not parse to a non-finite
    number pass. A bool, NaN, an infinity, a string such as ``"NaN"`` or ``"1e9999"``, and
    any container or other object do not.
    """
    if item is None:
        return None
    if isinstance(item, bool) or getattr(getattr(item, "dtype", None), "kind", None) == "b":
        return "is a bool, not a number"
    if isinstance(item, numbers.Integral):
        return None
    if isinstance(item, Decimal):
        finite = item.is_finite() and math.isfinite(float(item))
        return None if finite else "is not a finite number"
    if isinstance(item, numbers.Real):
        return None if math.isfinite(float(item)) else "is not a finite number"
    if isinstance(item, str):
        try:
            number = float(item)
        except OverflowError:
            number = math.inf
        except ValueError:
            return None
        return None if math.isfinite(number) else "is not a finite number"
    return f"is a {type(item).__name__}, not a number or a string"


def _measured_fields(parameter: object) -> dict[str, object]:
    """The ``value`` and ``error`` a parameter mapping, model, or bare value carries."""
    if isinstance(parameter, Mapping):
        return {name: parameter.get(name) for name in _MEASURED_FIELDS}
    if isinstance(parameter, BaseModel):
        fields = type(parameter).model_fields
        return {name: getattr(parameter, name) for name in _MEASURED_FIELDS if name in fields}
    return {"value": parameter}


def check_parameter_value(name: str, parameter: object) -> None:
    """Refuse a parameter whose measured ``value`` or ``error`` cannot be stored."""
    for field_name, item in _measured_fields(parameter).items():
        problem = _measurement_problem(item)
        if problem is not None:
            raise ValueError(f"Parameter '{name}' {field_name} {item!r} {problem}")


def check_parameters(parameters: Mapping[str, object]) -> None:
    """Refuse parameters a calibration write would refuse, before any other side effect."""
    if not parameters:
        raise ValueError("A calibration write needs at least one parameter")
    for name, parameter in parameters.items():
        check_parameter_value(check_parameter_name(name), parameter)
