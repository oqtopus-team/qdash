"""Schemas for re-running a task's analysis on stored task results.

These endpoints let the chip page re-execute the resonator/qubit frequency
estimators on an already-saved spectroscopy figure, or re-fit a task such as
CheckT1 from its stored NetCDF raw data, with new parameters and without
re-running the experiment on hardware. Responses compare the re-analyzed
outputs with the values the stored result recorded.
"""

from __future__ import annotations

import json
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# Largest inline figure accepted, as serialized JSON. Stored spectroscopy figures are a few MB.
MAX_INLINE_FIGURE_BYTES = 20 * 1024 * 1024

FREQUENCY_MIN_DESCRIPTION = (
    "Lowest frequency (GHz) to analyze. Columns below it are dropped from the heatmap "
    "before the analysis runs, and the returned figure shows only the analyzed window. "
    "Use it to exclude a spur or edge noise without measuring again."
)
FREQUENCY_MAX_DESCRIPTION = (
    "Highest frequency (GHz) to analyze. Columns above it are dropped from the heatmap "
    "before the analysis runs, and the returned figure shows only the analyzed window. "
    "Must be greater than frequency_min when both are given."
)


class _FrequencyWindowParams(BaseModel):
    """An optional frequency window that restricts the analyzed heatmap columns."""

    frequency_min: float | None = Field(
        default=None, allow_inf_nan=False, description=FREQUENCY_MIN_DESCRIPTION
    )
    frequency_max: float | None = Field(
        default=None, allow_inf_nan=False, description=FREQUENCY_MAX_DESCRIPTION
    )

    @model_validator(mode="after")
    def validate_frequency_window(self) -> _FrequencyWindowParams:
        if (
            self.frequency_min is not None
            and self.frequency_max is not None
            and self.frequency_min >= self.frequency_max
        ):
            raise ValueError("frequency_min must be less than frequency_max")
        return self


class ReanalyzeResonatorSpectroscopyParams(_FrequencyWindowParams):
    """Optional analysis-parameter overrides for resonator spectroscopy.

    Any field left ``None`` falls back to the default in
    :class:`EstimateResonatorFrequencyConfig`.
    """

    num_resonators: int | None = Field(
        default=None,
        description="Number of resonators to detect in the MUX (typically 4).",
    )
    high_power_min: float | None = Field(
        default=None, description="Minimum power (dB) for the high-power region."
    )
    high_power_max: float | None = Field(
        default=None, description="Maximum power (dB) for the high-power region."
    )
    low_power: float | None = Field(
        default=None, description="Power level (dB) sampled for low-power peaks."
    )
    bare_shift_estimator_type: Literal["config", "high_frequency_strength"] | None = Field(
        default=None,
        description=(
            "If 'high_frequency_strength', the high/low-power boundary is "
            "auto-detected from the FFT energy of each row, overriding "
            "high_power_min/max/low_power."
        ),
    )
    bare_shift_strength_limit: float | None = Field(
        default=None,
        description="Strength cutoff for the high_frequency_strength estimator.",
    )
    resonator_assignment_order: list[Annotated[int, Field(ge=0, le=3)]] | None = Field(
        default=None,
        min_length=4,
        max_length=4,
        json_schema_extra={"uniqueItems": True},
        description=(
            "Qubit offsets in increasing resonator-frequency order. "
            "Must contain each offset from 0 to 3 exactly once."
        ),
    )

    @field_validator("resonator_assignment_order")
    @classmethod
    def validate_resonator_assignment_order(cls, value: list[int] | None) -> list[int] | None:
        if value is None:
            return value
        if len(value) != 4 or set(value) != set(range(4)):
            raise ValueError(
                "resonator_assignment_order must contain each qubit offset 0..3 exactly once"
            )
        return value


class ReanalyzeQubitSpectroscopyParams(_FrequencyWindowParams):
    """Optional analysis-parameter overrides for qubit spectroscopy."""

    binarize_threshold_sigma_plus: float | None = Field(default=None)
    binarize_threshold_sigma_minus: float | None = Field(default=None)
    top_power: float | None = Field(
        default=None,
        allow_inf_nan=False,
        description=(
            "Power (dB) just above the strongest analyzed row; peak heights are measured "
            "from it. Rows at or above top_power are dropped before the analysis runs, "
            "so the returned figure shows only the rows below it."
        ),
    )
    f01_height_min: float | None = Field(default=None)
    f12_distance_min: float | None = Field(default=None)
    f12_distance_max: float | None = Field(default=None)
    f12_height_min: float | None = Field(default=None)
    retry_with_trim: bool | None = Field(
        default=None,
        description=(
            "If true, retry after trimming the highest-power row when no f01 is found. "
            "If f01 is still not found, trim one additional row and retry once more."
        ),
    )


class ReanalyzeRequest(BaseModel):
    """Common request envelope for both spectroscopy reanalyses."""

    source_task_id: str | None = Field(
        default=None,
        description=(
            "Task result to re-analyze. If omitted (and no figure is given), the latest "
            "matching task result for the (chip_id, qid) is used. Cannot be combined with "
            "figure."
        ),
    )
    figure: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Plotly figure JSON of a raw spectroscopy measurement to re-analyze instead of a "
            "stored task result. The first trace must have type 'heatmap' with plain lists of "
            "finite numbers: x (frequency, GHz) and y (power, dB) of at least 2 values each, "
            "and z with one row per y and one value per x. A figure labeled as marked is "
            "rejected. Only that heatmap, a named colorscale, and plain-text titles and sizes "
            "are kept; other traces and layout content (images, templates, shapes, "
            "annotations) are dropped. Stored run parameters do not apply, so unset "
            "parameters use the analysis defaults. At most 20 MiB as JSON. Cannot be combined "
            "with source_task_id."
        ),
    )
    include_image: bool = Field(
        default=False,
        description=(
            "If true, also render the marked figure as a PNG and return it base64-encoded "
            "in image_base64. Rendering adds latency, so the chip page leaves it off."
        ),
    )

    @field_validator("figure")
    @classmethod
    def validate_figure(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is None:
            return value
        size = len(json.dumps(value, separators=(",", ":")).encode("utf-8"))
        if size > MAX_INLINE_FIGURE_BYTES:
            raise ValueError(
                f"figure is {size} bytes as JSON; at most {MAX_INLINE_FIGURE_BYTES} are accepted"
            )
        data = value.get("data")
        if not isinstance(data, list) or not data:
            raise ValueError("figure must have a non-empty 'data' list of traces")
        first = data[0]
        if not isinstance(first, dict) or first.get("z") is None:
            raise ValueError("figure's first trace must be a heatmap with 'x', 'y', and 'z'")
        return value

    @model_validator(mode="after")
    def validate_single_source(self) -> ReanalyzeRequest:
        if (
            self.figure is not None
            and self.source_task_id is not None
            and self.source_task_id != ""
        ):
            raise ValueError("give either source_task_id or figure, not both")
        return self


class ReanalyzeResonatorSpectroscopyRequest(ReanalyzeRequest):
    """Request body for re-running CheckResonatorSpectroscopy analysis."""

    parameters: ReanalyzeResonatorSpectroscopyParams = Field(
        default_factory=ReanalyzeResonatorSpectroscopyParams
    )


class ReanalyzeQubitSpectroscopyRequest(ReanalyzeRequest):
    """Request body for re-running CheckQubitSpectroscopy analysis."""

    parameters: ReanalyzeQubitSpectroscopyParams = Field(
        default_factory=ReanalyzeQubitSpectroscopyParams
    )


class ReanalyzeT1Params(BaseModel):
    """Optional analysis-parameter overrides for T1 re-analysis."""

    time_min: float | None = Field(
        default=None,
        ge=0,
        allow_inf_nan=False,
        description=(
            "Shortest delay (μs) to fit. Earlier points are dropped before the exponential "
            "decay is fitted, and the returned figure shows only the fitted points."
        ),
    )
    time_max: float | None = Field(
        default=None,
        gt=0,
        allow_inf_nan=False,
        description=(
            "Longest delay (μs) to fit. Later points are dropped before the exponential "
            "decay is fitted. Must be greater than time_min when both are given."
        ),
    )

    @model_validator(mode="after")
    def validate_time_window(self) -> ReanalyzeT1Params:
        if (
            self.time_min is not None
            and self.time_max is not None
            and self.time_min >= self.time_max
        ):
            raise ValueError("time_min must be less than time_max")
        return self


class ReanalyzeT1Request(BaseModel):
    """Request body for re-fitting a stored CheckT1 result from its NetCDF raw data.

    Unknown fields are rejected: T1 is re-fitted only from stored raw data, so a ``figure``
    must not be dropped silently and the latest stored result analyzed instead.
    """

    model_config = ConfigDict(extra="forbid")

    source_task_id: str | None = Field(
        default=None,
        description=(
            "Task result to re-analyze. If omitted, the latest CheckT1 result for the "
            "(chip_id, qid) is used. Its stored raw-data files are read; no figure is needed."
        ),
    )
    include_image: bool = Field(
        default=False,
        description=(
            "If true, also render the marked figure as a PNG and return it base64-encoded "
            "in image_base64."
        ),
    )
    parameters: ReanalyzeT1Params = Field(default_factory=ReanalyzeT1Params)


class ReanalyzeOutputParameter(BaseModel):
    """A single re-analyzed output value."""

    name: str
    value: float
    unit: str = ""


class ReanalyzeOriginalOutputParameter(BaseModel):
    """An output parameter as the stored task result recorded it."""

    name: str
    value: float | None = Field(
        default=None,
        description=(
            "The recorded value. Null when the value is missing, not finite, or not a number; "
            "a recorded 0 stays 0."
        ),
    )
    error: float | None = Field(
        default=None, description="The recorded error, or null when none is recorded."
    )
    unit: str = ""


ParameterComparisonStatus = Literal["compared", "original_missing", "not_numeric", "unit_mismatch"]


class ReanalyzeParameterDelta(BaseModel):
    """One re-analyzed output compared with the value the stored task result recorded."""

    name: str
    original_value: float | None = Field(
        default=None,
        description="The recorded value in original_unit, or null when it is missing.",
    )
    original_unit: str = ""
    reanalyzed_value: float
    unit: str = Field(default="", description="Unit of reanalyzed_value and delta.")
    delta: float | None = Field(
        default=None,
        description=(
            "reanalyzed_value minus the recorded value converted to unit. Null unless "
            "status is compared."
        ),
    )
    status: ParameterComparisonStatus = Field(
        ...,
        description=(
            "compared: delta is set. original_missing: the result recorded no finite value "
            "for this output. not_numeric: the recorded value is not a number. "
            "unit_mismatch: the recorded unit cannot be converted to unit, so no delta is "
            "computed."
        ),
    )


class ReanalyzeResponse(BaseModel):
    """Preview response from a reanalyze endpoint.

    ``figure`` carries a Plotly figure as a plain JSON dict so the UI can
    render it directly. The DB is *not* mutated by this endpoint; commit
    will be added in a follow-up.
    """

    source_task_id: str | None = Field(
        default=None,
        description=(
            "Task result whose data was re-analyzed; null when an inline figure was re-analyzed."
        ),
    )
    source_task_name: str = Field(
        ...,
        description=(
            "Task whose analysis ran: the stored result's task name, or the endpoint's task "
            "for an inline figure."
        ),
    )
    qid: str
    figure: dict[str, Any] = Field(
        ...,
        description="Plotly figure JSON of the re-analyzed result with markers.",
    )
    output_parameters: list[ReanalyzeOutputParameter]
    original_output_parameters: list[ReanalyzeOriginalOutputParameter] = Field(
        default_factory=list,
        description=(
            "Output parameters the stored task result recorded; empty for an inline figure."
        ),
    )
    parameter_deltas: list[ReanalyzeParameterDelta] = Field(
        default_factory=list,
        description=(
            "Each re-analyzed output compared with the stored result's value, in "
            "output_parameters order; empty for an inline figure."
        ),
    )
    image_base64: str | None = Field(
        default=None,
        description=(
            "Base64-encoded PNG of the marked figure. Set only when include_image was true "
            "and the server could render the figure."
        ),
    )
    image_media_type: str | None = Field(
        default=None,
        description="Media type of image_base64 (image/png), or null when no image is returned.",
    )
    image_error: str | None = Field(
        default=None,
        description=(
            "A fixed message saying the requested image could not be rendered; the cause is "
            "logged on the server only. Null when no image was requested or rendering "
            "succeeded."
        ),
    )
    committed: bool = Field(
        default=False,
        description="Always false in this version; persisting changes will land later.",
    )
