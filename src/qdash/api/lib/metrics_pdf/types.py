"""Typed metric rows, statistics, and chart payloads for the metrics PDF report."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, TypedDict

from qdash.api.schemas.metrics import MetricValue

MetricType = Literal["qubit", "coupling"]
CouplingDirection = Literal["forward", "reverse"]
SelectionMode = Literal["latest", "best", "average"]

MetricData = dict[str, MetricValue]
"""Metric values keyed by qubit ID, or by ``"qid1-qid2"`` for couplings."""


class MetricStatistics(TypedDict):
    """Coverage and value statistics of one metric, already scaled for display."""

    coverage: float
    coverage_count: int
    total_count: int
    average: float | None
    median: float | None
    minimum: float | None
    maximum: float | None


class SummaryMetricRow(TypedDict):
    """One row of the metrics summary table."""

    title: str
    unit: str
    type: Literal["Qubit", "Coupling"]
    stats: MetricStatistics


class AnnotationFont(TypedDict):
    """Plotly font settings of a coupling edge label."""

    size: int
    color: str
    family: str


class EdgeAnnotation(TypedDict):
    """Keyword arguments of ``go.Figure.add_annotation`` for a coupling edge label."""

    x: float
    y: float
    text: str
    showarrow: bool
    font: AnnotationFont
    bgcolor: str
    borderpad: int
    textangle: int
    xanchor: Literal["center"]
    yanchor: Literal["middle"]


@dataclass(frozen=True)
class CdfSeries:
    """Scaled, ascending values of one metric plotted in a CDF chart."""

    title: str
    values: list[float]
    color_index: int
    """Position of the metric in its CDF group, so colors stay stable when metrics are empty."""
