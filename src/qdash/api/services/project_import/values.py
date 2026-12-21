"""Checks and conversions for the parameter values an import writes."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pydantic import ValidationError as PydanticValidationError

from qdash.common.errors import ValidationError
from qdash.plugin_sdk import ParameterModel

if TYPE_CHECKING:
    from qdash.api.services.project_import.plan import PlannedItem


def validate_values(to_apply: list[PlannedItem]) -> None:
    """Reject the import before any write when a selected value is not a finite measurement.

    A measured ``0`` and a missing ``None`` are valid; bools, NaN, infinities, and strings
    that parse to them, such as ``"NaN"`` or ``"1e9999"``, are not.
    """
    problems: list[str] = []
    for item in to_apply:
        parameter = item.source_parameter
        if parameter is None:
            continue
        name = item.preview.parameter_name
        if "." in name or name.startswith("$"):
            problems.append(f"{item.preview.target_type} {item.preview.qid} {name}: invalid name")
            continue
        try:
            ParameterModel.model_validate(
                {"value": parameter.get("value"), "error": parameter.get("error")}
            )
        except PydanticValidationError as exc:
            preview = item.preview
            message = exc.errors()[0]["msg"]
            problems.append(
                f"{preview.target_type} {preview.qid} {preview.parameter_name}: {message}"
            )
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
