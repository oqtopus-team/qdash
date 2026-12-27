"""Task execution result types.

These classes carry a task's measurement from ``run`` to ``postprocess`` and the
accepted or rejected result back to QDash.
"""

import math
import numbers
from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator

from qdash.plugin_sdk.figures import FigureLike
from qdash.plugin_sdk.parameters import (
    OutputParameterModel,
    ParameterModel,
    TaskWarning,
    _is_bool_like,
    _measurement_problem,
)

__all__ = [
    "PostProcessResult",
    "RunResult",
    "r2_quality_metrics",
]

_MEASURED_FIELDS = ("value", "error")


def _revalidation_input(parameter: Any) -> Any:
    """``parameter`` as field data to validate again, so a value changed after validation is seen.

    Serializer warnings are silenced because a value set after validation (for example a
    string or NaN) is reported by the validation that follows, not by the dump.
    """
    return (
        parameter.model_dump(warnings=False) if isinstance(parameter, ParameterModel) else parameter
    )


def _without_non_finite(parameter: Any) -> Any:
    """``parameter`` with an invalid ``value`` or ``error`` replaced by ``None`` (missing).

    Invalid means a bool, a NaN or infinite number, or a string that parses to one, such as
    ``"NaN"`` or ``"1e9999"``.
    """
    data = _revalidation_input(parameter)
    if not isinstance(data, dict):
        return parameter
    return {
        key: None if key in _MEASURED_FIELDS and _measurement_problem(item) is not None else item
        for key, item in data.items()
    }


def _is_finite_real(value: object) -> bool:
    if _is_bool_like(value) or not isinstance(value, numbers.Real):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


class PostProcessResult(BaseModel):
    """Result class for task postprocessing.

    Attributes
    ----------
    figures : list[FigureLike]
        Figures to save with the result: Plotly ``Figure`` or ``FigureWidget``
        objects, :class:`~qdash.plugin_sdk.figures.FigureArtifact` instances,
        Plotly JSON mappings, PNG ``bytes``, or Matplotlib-like figures (any
        object with ``savefig``). See :mod:`qdash.plugin_sdk.figures`.
    validation_error : str | None
        If set, the task will be marked as failed **after** figures and output
        parameters have been saved.  This allows callers to reject a result
        (e.g. qubit frequency out of range) while still persisting the
        measurement artifacts for inspection.
    warnings : list[TaskWarning]
        Borderline quality signals on a result the task still accepts (e.g. a
        weak peak, or a fit at the edge of its search range). Unlike
        ``validation_error`` they leave the task completed; they are recorded
        on the task result for review.
    quality_metrics : dict[str, float]
        Finite numeric fit metrics for this qid, such as ``"r2"``. QDash records them on
        the task result even when the result is rejected, and judges ``"r2"`` against the
        task's ``r2_threshold``. Bools, NaN, and infinities are refused; leave a metric out
        when the fit did not produce one, and reject the result with ``validation_error``
        when the task needs it. :func:`r2_quality_metrics` builds the ``"r2"`` entry.
    """

    model_config = {"arbitrary_types_allowed": True}

    output_parameters: dict[str, OutputParameterModel]
    figures: list[FigureLike] = Field(default_factory=list)
    raw_data: list[Any] = Field(default_factory=list)
    validation_error: str | None = None
    warnings: list[TaskWarning] = Field(default_factory=list)
    quality_metrics: dict[str, float] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def drop_non_finite_outputs_of_rejected_results(cls, data: Any) -> Any:
        """Store a rejected result's NaN or infinite outputs as missing instead of failing.

        A task may set an output to NaN and reject the result with ``validation_error``; QDash
        discards the outputs of a rejected result, so the invalid values become ``None``. An
        accepted result with a non-finite output still fails validation.
        """
        if not isinstance(data, dict) or not data.get("validation_error"):
            return data
        outputs = data.get("output_parameters")
        if not isinstance(outputs, dict):
            return data
        cleaned = {name: _without_non_finite(value) for name, value in outputs.items()}
        return {**data, "output_parameters": cleaned}

    @field_validator("output_parameters", mode="before")
    @classmethod
    def convert_output_models(cls, values: Any) -> Any:
        """Accept persisted base models while normalizing to the output role."""
        if isinstance(values, dict):
            return {name: _revalidation_input(value) for name, value in values.items()}
        return values

    @field_validator("quality_metrics", mode="before")
    @classmethod
    def _reject_invalid_quality_metrics(cls, values: Any) -> Any:
        """Refuse a metric that is a bool or not a finite real number.

        A bool would be coerced to ``1.0``/``0.0`` and pass a threshold as a perfect fit, and
        a numeric string would hide a type error, so both are refused before Pydantic coerces
        them. NumPy numbers pass; NumPy bools do not. Any mapping is checked, not only a
        ``dict``, and a plain ``dict`` is returned so nothing reaches Pydantic unchecked.
        """
        if not isinstance(values, Mapping):
            return values
        items = list(values.items())
        bad_names = sorted(repr(name) for name, _ in items if not isinstance(name, str))
        if bad_names:
            msg = f"Quality metric names must be strings (names: {', '.join(bad_names)})"
            raise ValueError(msg)
        invalid = sorted(str(name) for name, value in items if not _is_finite_real(value))
        if invalid:
            msg = (
                "Quality metrics must be finite numbers, not bools, NaN, infinities, or "
                f"other values (metrics: {', '.join(invalid)})"
            )
            raise ValueError(msg)
        return dict(items)


class RunResult(BaseModel):
    """Result class for task execution.

    ``raw_result`` carries the measurement from ``run`` to ``postprocess``. Fit quality,
    such as R², is reported by ``postprocess`` in :attr:`PostProcessResult.quality_metrics`.
    """

    model_config = {"extra": "forbid"}

    raw_result: Any

    @model_validator(mode="before")
    @classmethod
    def _reject_removed_r2(cls, data: Any) -> Any:
        """Refuse the removed ``r2`` field instead of silently dropping a task's R²."""
        if isinstance(data, Mapping) and "r2" in data:
            msg = (
                "RunResult.r2 was removed; report R² from postprocess as "
                "PostProcessResult(quality_metrics={'r2': value})"
            )
            raise ValueError(msg)
        return data


def r2_quality_metrics(r2: float | None) -> dict[str, float]:
    """``{"r2": r2}`` as :attr:`PostProcessResult.quality_metrics`, or ``{}`` without a finite R².

    A missing, bool, NaN, or infinite R² is left out, as ``quality_metrics`` refuses it; the
    task rejects such a fit itself, for example with :meth:`BaseTask.check_fit_quality`.
    """
    if r2 is None or not _is_finite_real(r2):
        return {}
    return {"r2": float(r2)}
