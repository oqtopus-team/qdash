"""Checks and conversions for the parameter values an import writes."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError as PydanticValidationError

from qdash.common.errors import ValidationError
from qdash.common.units import convert_unit, pint_unit_name
from qdash.common.utils.datetime import ensure_timezone
from qdash.plugin_sdk import ParameterModel

if TYPE_CHECKING:
    from qdash.api.services.project_import.plan import PlannedItem

_MEASUREMENT_FIELDS = ("value", "error")
_TEXT_FIELDS = ("value_type", "unit", "execution_id", "task_id", "description")
# The only parameter fields that leave a deployment in a calibration archive.
PORTABLE_FIELDS = frozenset({*_MEASUREMENT_FIELDS, *_TEXT_FIELDS, "calibrated_at"})
_MAX_TEXT_LENGTH = 10_000
_MAX_INT = 2**63 - 1


def as_datetime(value: object) -> datetime | None:
    """A stored calibration time as a datetime, or None when absent or unreadable."""
    if isinstance(value, datetime):
        return value
    if isinstance(value, str) and value:
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            return None
    return None


def _utc_iso(value: object) -> str | None:
    """A calibration time as an ISO 8601 UTC string; a time without a zone is UTC."""
    moment = as_datetime(value)
    if moment is None:
        return None
    try:
        aware = ensure_timezone(moment)
    except OverflowError:
        return None
    return aware.astimezone(UTC).isoformat() if aware is not None else None


def portable_parameter(parameter: dict[str, Any]) -> dict[str, Any]:
    """The fields of a stored parameter an archive may carry, in their archive form.

    Anything outside ``PORTABLE_FIELDS`` is dropped. The measurement itself is not validated;
    see ``normalize_parameter``.
    """
    portable: dict[str, Any] = {
        field: parameter[field] for field in _MEASUREMENT_FIELDS if field in parameter
    }
    for field in _TEXT_FIELDS:
        if field in parameter:
            value = parameter[field]
            portable[field] = None if value is None else str(value)
    if "calibrated_at" in parameter:
        portable["calibrated_at"] = _utc_iso(parameter["calibrated_at"])
    return portable


def validate_portable_parameter(parameter: dict[str, Any]) -> dict[str, Any]:
    """An archived parameter in canonical form.

    Raises:
        ValueError: The parameter has an unknown field, a field of the wrong type, or a value
            that is not a finite number a calibration record can store.
    """
    unknown = sorted(set(parameter) - PORTABLE_FIELDS)
    if unknown:
        msg = f"unknown field '{unknown[0][:64]}'"
        raise ValueError(msg)
    for field in _TEXT_FIELDS:
        value = parameter.get(field)
        if value is None:
            continue
        if not isinstance(value, str) or len(value) > _MAX_TEXT_LENGTH:
            msg = f"'{field}' must be a string of at most {_MAX_TEXT_LENGTH} characters"
            raise ValueError(msg)
        if any("\ud800" <= char <= "\udfff" for char in value):
            msg = f"'{field}' is not valid Unicode text"
            raise ValueError(msg)
    calibrated_at = parameter.get("calibrated_at")
    if calibrated_at is not None and (
        not isinstance(calibrated_at, str) or _utc_iso(calibrated_at) is None
    ):
        msg = "'calibrated_at' must be an ISO 8601 time"
        raise ValueError(msg)
    for field in _MEASUREMENT_FIELDS:
        measured = parameter.get(field)
        if isinstance(measured, int) and abs(measured) > _MAX_INT:
            msg = f"'{field}' is too large an integer to store"
            raise ValueError(msg)
    normalized, problem = normalize_parameter(portable_parameter(parameter))
    if problem is not None:
        raise ValueError(problem)
    return normalized


def normalize_parameter(parameter: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
    """The parameter with its value and error as ``ParameterModel`` validates them.

    Returns the parameter to write and ``None``, or the parameter unchanged and why it cannot
    be imported. A measured ``0`` and a missing ``None`` are valid; bools, NaN, infinities,
    and strings that parse to them, such as ``"NaN"`` or ``"1e9999"``, are not. A finite
    numeric string becomes the number it denotes, so the stored value, its provenance, and
    the next comparison all see the same validated value.
    """
    try:
        model = ParameterModel.model_validate(
            {field: parameter.get(field) for field in _MEASUREMENT_FIELDS}
        )
    except PydanticValidationError as exc:
        return parameter, str(exc.errors()[0]["msg"])
    normalized = dict(parameter)
    for field in _MEASUREMENT_FIELDS:
        if field in parameter:
            normalized[field] = getattr(model, field)
    return normalized, None


def units_compatible(source_unit: str, destination_unit: str) -> bool:
    """Whether a value in ``source_unit`` may replace one recorded in ``destination_unit``.

    A missing unit on either side (legacy records) and two spellings of one unit are
    compatible, as are units of one dimension such as ``GHz`` and ``MHz``, since the imported
    value carries its own unit. Units of different dimensions, and unknown units that differ,
    are not: replacing a frequency with a time would silently change what the parameter means.
    """
    source, destination = source_unit.strip(), destination_unit.strip()
    if not source or not destination:
        return True
    if pint_unit_name(source) == pint_unit_name(destination):
        return True
    try:
        convert_unit(1.0, source, destination)
    except ValueError:
        return False
    return True


def validate_values(to_apply: list[PlannedItem]) -> None:
    """Reject the import before any write when a selected value cannot be imported."""
    problems: list[str] = []
    for item in to_apply:
        if item.source_parameter is None:
            continue
        preview = item.preview
        name = preview.parameter_name
        if "." in name or name.startswith("$"):
            problems.append(f"{preview.target_type} {preview.qid} {name}: invalid name")
        elif item.problem is not None:
            problems.append(f"{preview.target_type} {preview.qid} {name}: {item.problem}")
    if problems:
        shown = "; ".join(problems[:5])
        more = f" (and {len(problems) - 5} more)" if len(problems) > 5 else ""
        raise ValidationError(
            f"The source has values that cannot be imported: {shown}{more}", status_code=422
        )


def version_fields(
    parameter: dict[str, Any],
) -> tuple[float | int | str, str, str, float] | None:
    """The value, value type, unit, and error a parameter version stores, or None without
    a value."""
    stored = version_value(parameter.get("value"))
    if stored is None:
        return None
    error = parameter.get("error")
    return (
        stored[0],
        stored[1],
        str(parameter.get("unit") or ""),
        float(error) if isinstance(error, (int, float)) else 0.0,
    )


def version_value(value: object) -> tuple[float | int | str, str] | None:
    """The value and type a parameter version stores, or None when it has no value."""
    if value is None:
        return None
    if isinstance(value, bool):
        return str(value), "str"
    if isinstance(value, float):
        return value, "float"
    if isinstance(value, int):
        return value, "int"
    return str(value), "str"
