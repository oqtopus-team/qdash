"""Compare re-analyzed outputs with the outputs a stored task result recorded.

The comparison keeps scientific semantics: a recorded ``0`` stays a value, a missing or
non-finite value is reported as missing and never coerced to ``0``, and a delta is computed
only when the recorded unit converts to the re-analyzed unit.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

from qdash.api.schemas.reanalysis import (
    ParameterComparisonStatus,
    ReanalyzeOriginalOutputParameter,
    ReanalyzeOutputParameter,
    ReanalyzeParameterDelta,
)
from qdash.common.units import convert_unit

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

__all__ = ["compare_outputs", "original_outputs"]


class _NotNumericError(ValueError):
    """A recorded value is present but is not a real number."""


def _finite_number(value: Any) -> float | None:
    """``value`` as a float, ``None`` when missing or not finite.

    Raises:
        _NotNumericError: ``value`` is present but is not a real number (a bool counts as
            not numeric).
    """
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise _NotNumericError
    number = float(value)
    return number if math.isfinite(number) else None


def _optional_finite(value: Any) -> float | None:
    try:
        return _finite_number(value)
    except _NotNumericError:
        return None


def original_outputs(
    stored: Mapping[str, Any],
) -> list[ReanalyzeOriginalOutputParameter]:
    """The stored task result's output parameters, with non-numeric values as ``None``."""
    originals: list[ReanalyzeOriginalOutputParameter] = []
    for name, parameter in stored.items():
        if not isinstance(parameter, dict):
            continue
        originals.append(
            ReanalyzeOriginalOutputParameter(
                name=name,
                value=_optional_finite(parameter.get("value")),
                error=_optional_finite(parameter.get("error")),
                unit=str(parameter.get("unit") or ""),
            )
        )
    return originals


def _compare(
    reanalyzed: float, unit: str, original: float, original_unit: str
) -> tuple[float | None, ParameterComparisonStatus]:
    """The delta in ``unit`` and the status, for a finite recorded value."""
    if original_unit == unit:
        return reanalyzed - original, "compared"
    try:
        converted = convert_unit(original, original_unit, unit)
    except ValueError:
        return None, "unit_mismatch"
    return reanalyzed - converted, "compared"


def _delta(output: ReanalyzeOutputParameter, stored: Any) -> ReanalyzeParameterDelta:
    original_unit = ""
    original: float | None = None
    delta: float | None = None
    status: ParameterComparisonStatus = "original_missing"
    if isinstance(stored, dict):
        original_unit = str(stored.get("unit") or "")
        try:
            original = _finite_number(stored.get("value"))
        except _NotNumericError:
            status = "not_numeric"
        else:
            if original is not None:
                delta, status = _compare(output.value, output.unit, original, original_unit)
    return ReanalyzeParameterDelta(
        name=output.name,
        original_value=original,
        original_unit=original_unit,
        reanalyzed_value=output.value,
        unit=output.unit,
        delta=delta,
        status=status,
    )


def compare_outputs(
    outputs: Sequence[ReanalyzeOutputParameter], stored: Mapping[str, Any]
) -> list[ReanalyzeParameterDelta]:
    """Compare each re-analyzed output with the stored output of the same name."""
    return [_delta(output, stored.get(output.name)) for output in outputs]
