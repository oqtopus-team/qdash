"""Task execution result types.

These classes are used for communication between task preprocessing,
execution, and postprocessing phases.
"""

from typing import Any

from pydantic import BaseModel, Field, field_validator

from qdash.plugin_sdk.figures import FigureLike
from qdash.plugin_sdk.parameters import (
    InputParameterModel,
    OutputParameterModel,
    ParameterModel,
    RunParameterModel,
    TaskWarning,
)


class PreProcessResult(BaseModel):
    """Result class for task preprocessing.

    Attributes
    ----------
    input_parameters : dict[str, InputParameterModel]
        Calibration parameters loaded from backend (for provenance tracking).
    run_parameters : dict[str, RunParameterModel]
        Experiment configuration parameters (shots, ranges, etc.).
    """

    input_parameters: dict[str, InputParameterModel] = Field(default_factory=dict)
    run_parameters: dict[str, RunParameterModel] = Field(default_factory=dict)

    @field_validator("input_parameters", mode="before")
    @classmethod
    def convert_input_models(cls, values: Any) -> Any:
        """Accept persisted base models while normalizing to the input role."""
        if isinstance(values, dict):
            return {
                name: value.model_dump() if isinstance(value, ParameterModel) else value
                for name, value in values.items()
            }
        return values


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
    """

    model_config = {"arbitrary_types_allowed": True}

    output_parameters: dict[str, OutputParameterModel]
    figures: list[FigureLike] = Field(default_factory=list)
    raw_data: list[Any] = Field(default_factory=list)
    validation_error: str | None = None
    warnings: list[TaskWarning] = Field(default_factory=list)

    @field_validator("output_parameters", mode="before")
    @classmethod
    def convert_output_models(cls, values: Any) -> Any:
        """Accept persisted base models while normalizing to the output role."""
        if isinstance(values, dict):
            return {
                name: value.model_dump() if isinstance(value, ParameterModel) else value
                for name, value in values.items()
            }
        return values


class RunResult(BaseModel):
    """Result class for task execution."""

    raw_result: Any
    r2: dict[str, float | None] | None = None

    def has_r2(self) -> bool:
        """Check if the result has R2 value."""
        return self.r2 is not None
