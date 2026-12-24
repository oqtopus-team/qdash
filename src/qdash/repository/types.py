"""Typed shapes of the plain-data results that repositories return.

Repository methods that project documents into dictionaries, instead of returning
domain models, declare these shapes so services read the keys with checked types.
The module imports no repository implementation, so protocols and implementations
can both depend on it.
"""

from datetime import datetime
from typing import Any, Literal, Protocol, TypedDict

# Sort keys passed to repository queries name a direction with this enum; services import it
# from here so they need no persistence import.
from qdash.dbmodel.odm import SortDirection

__all__ = [
    "CalibrationEntity",
    "ChipMetricsSummaryDict",
    "ChipSummaryDict",
    "EntityBriefDict",
    "EntityRecordDict",
    "MetricAggregateResult",
    "MetricAggregates",
    "MetricHeatmapDict",
    "SortDirection",
]


class ChipSummaryDict(TypedDict):
    """A chip without its qubit and coupling data, with entity counts."""

    chip_id: str
    size: int
    topology_id: str | None
    installed_at: datetime
    activity_status: Literal["active", "inactive"]
    current_cooldown_id: str | None
    note: dict[str, Any]
    qubit_count: int
    coupling_count: int


class EntityBriefDict(TypedDict):
    """A qubit or coupling with its calibration data."""

    qid: str
    chip_id: str
    status: str
    data: dict[str, Any]


class EntityRecordDict(EntityBriefDict):
    """A qubit or coupling with its calibration data and user notes."""

    note: dict[str, Any]
    metric_notes: dict[str, dict[str, Any]]


class ChipMetricsSummaryDict(TypedDict):
    """Qubit count and per-metric qubit averages of a chip."""

    qubit_count: int
    averages: dict[str, float | None]


class MetricHeatmapDict(TypedDict):
    """One metric's value per qubit or coupling, in a single unit."""

    values: dict[str, float | None]
    unit: str | None


class MetricAggregateResult(TypedDict, total=False):
    """One entity's aggregated metric value and the task result it came from."""

    value: float
    task_id: str | None
    execution_id: str
    stddev: float | None


MetricAggregates = dict[str, dict[str, MetricAggregateResult]]
"""Aggregated metric results keyed by metric name, then by qubit or coupling ID."""


class CalibrationEntity(Protocol):
    """A stored qubit or coupling whose calibration data metrics are read from."""

    @property
    def qid(self) -> str:
        """The qubit or coupling ID."""
        ...

    @property
    def data(self) -> dict[str, Any]:
        """Calibration parameters keyed by parameter name."""
        ...
