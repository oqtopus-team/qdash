"""Schema definitions for metrics router."""

import math
from datetime import datetime

from pydantic import BaseModel, Field, field_validator

from qdash.datamodel.task import TaskResultInputParameter, TaskResultOutputParameter


class MetricValue(BaseModel):
    """Single metric value with metadata."""

    value: float | None = None
    task_id: str | None = None
    execution_id: str | None = None
    stddev: float | None = None

    @field_validator("value", "stddev", mode="before")
    @classmethod
    def sanitize_float(cls, v: float | None) -> float | None:
        """Convert non-JSON-compliant floats (inf, nan) to None."""
        if v is not None and not math.isfinite(v):
            return None
        return v


class ChipMetricsResponse(BaseModel):
    """Complete chip metrics response."""

    chip_id: str
    username: str
    qubit_count: int
    within_hours: int | None = None
    start_at: datetime | None = None
    end_at: datetime | None = None
    qubit_metrics: dict[str, dict[str, MetricValue]]
    coupling_metrics: dict[str, dict[str, MetricValue]]


class MetricHistoryItem(BaseModel):
    """Single historical metric data point."""

    value: float | None
    execution_id: str
    task_id: str | None = None
    timestamp: datetime
    calibrated_at: datetime | None = None
    name: str | None = None
    input_parameters: dict[str, TaskResultInputParameter] | None = None
    output_parameters: dict[str, TaskResultOutputParameter] | None = None
    excluded: bool = False
    excluded_reason: str = ""
    excluded_by_user_id: str | None = None
    excluded_by: str | None = None
    excluded_at: datetime | None = None


class QubitMetricHistoryResponse(BaseModel):
    """Historical metric data for a single qubit."""

    chip_id: str
    qid: str
    metric_name: str
    username: str
    history: list[MetricHistoryItem]


class CompactMetricPoint(BaseModel):
    """One chart point of a metric: its value and the result it came from.

    Task parameters, notes, and artifact paths are left out; read them from the task result
    ``task_id`` names.
    """

    value: float | None = Field(description="Metric value in the metric's canonical unit")
    error: float | None = Field(
        default=None, description="Reported uncertainty of the value, in the same unit"
    )
    unit: str | None = Field(
        default=None, description="Unit of value and error; null when the record names none"
    )
    execution_id: str
    task_id: str | None = None
    timestamp: datetime
    calibrated_at: datetime | None = None
    name: str | None = Field(default=None, description="Name of the task that measured the value")
    excluded: bool = False
    excluded_reason: str = ""
    excluded_by_user_id: str | None = None
    excluded_by: str | None = None
    excluded_at: datetime | None = None


class MetricSeriesResponse(BaseModel):
    """Compact series of one metric for a single qubit or coupling, newest first."""

    chip_id: str
    qid: str = Field(description="Qubit ID, or coupling ID for a coupling metric")
    metric_name: str
    username: str
    points: list[CompactMetricPoint]
