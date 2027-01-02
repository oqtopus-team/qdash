"""Schema definitions for task_result router."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from qdash.datamodel.field_types import ElapsedTime
from qdash.datamodel.graph_node_id import parse_graph_node_id
from qdash.datamodel.task import TaskResultInputParameter, TaskResultOutputParameter
from qdash.datamodel.task_invocation import TaskInvocation
from qdash.plugin_sdk import ParameterModel, TaskWarning

_INVOCATION = "Planned step and call this result executed; null for older results."
_WARNINGS = "Borderline quality warnings the task reported; empty for clean or older results."
_REANALYZABLE = (
    "Whether the backend this result was measured on can re-analyze it (previews under /reanalysis)"
)
_FIGURE_COUNT = (
    "Number of figures; each index below it names one under "
    "/task-results/{task_id}/figures/{figure_index}"
)


class TaskResult(BaseModel):
    """TaskResult is a Pydantic model that represents a task result."""

    task_id: str | None = None
    execution_id: str | None = None
    qid: str | None = None
    name: str = ""  # Default empty string for name
    upstream_id: str | None = None
    status: str = "pending"  # Default status
    message: str | None = None
    input_parameters: dict[str, TaskResultInputParameter] | None = None
    output_parameters: dict[str, TaskResultOutputParameter] | None = None
    output_parameter_names: list[str] | None = None
    run_parameters: dict[str, Any] | None = None
    note: dict[str, Any] | None = None
    figure_path: list[str] | None = None
    json_figure_path: list[str] | None = None
    raw_data_path: list[str] | None = None
    start_at: datetime | None = None
    end_at: datetime | None = None
    elapsed_time: ElapsedTime = None
    task_type: str | None = None
    invocation: TaskInvocation | None = Field(default=None, description=_INVOCATION)
    warnings: list[TaskWarning] = Field(default_factory=list, description=_WARNINGS)
    reanalyzable: bool = Field(default=False, description=_REANALYZABLE)
    default_view: bool = True


class LatestTaskResultResponse(BaseModel):
    """Response model for fetching the latest tasks grouped by qid/coupling_id."""

    task_name: str
    result: dict[str, TaskResult]


class TaskResultSummary(BaseModel):
    """Latest state of one qubit or coupling, without parameters, notes, or artifact paths.

    Read the full result by ``task_id`` when it is opened.
    """

    task_id: str | None = None
    execution_id: str | None = None
    qid: str | None = None
    name: str = ""
    status: str = "pending"
    message: str | None = None
    output_parameter_names: list[str] | None = None
    figure_count: int = Field(default=0, description=_FIGURE_COUNT)
    start_at: datetime | None = None
    end_at: datetime | None = None
    elapsed_time: ElapsedTime = None
    task_type: str | None = None
    invocation: TaskInvocation | None = Field(
        default=None, description=f"{_INVOCATION} Its settings are always left out."
    )
    warnings: list[TaskWarning] = Field(default_factory=list, description=_WARNINGS)
    default_view: bool = True


class LatestTaskResultSummaryResponse(BaseModel):
    """Latest task result summaries keyed by qubit or coupling ID."""

    task_name: str
    result: dict[str, TaskResultSummary]


class TaskHistoryResponse(BaseModel):
    """Response model for fetching task history."""

    name: str
    data: dict[str, TaskResult]


class TaskResultListItem(BaseModel):
    """Compact task result row for investigation lists."""

    task_id: str
    task_name: str
    qid: str
    chip_id: str
    status: str
    execution_id: str
    user_id: str | None = None
    username: str = ""
    message: str = ""
    has_stack_trace: bool = False
    figure_count: int = Field(default=0, description=_FIGURE_COUNT)
    source_task_id: str | None = None
    invocation: TaskInvocation | None = Field(default=None, description=_INVOCATION)
    warnings: list[TaskWarning] = Field(default_factory=list, description=_WARNINGS)
    start_at: datetime | None = None
    end_at: datetime | None = None
    elapsed_time: ElapsedTime = None


class TaskResultListResponse(BaseModel):
    """Paginated task result list response."""

    items: list[TaskResultListItem]
    total: int = Field(
        description=(
            "Number of matching results; the number of returned items when include_counts is false"
        )
    )
    skip: int
    limit: int
    status_counts: dict[str, int] = Field(
        description="Matching results by status; empty when include_counts is false"
    )
    next_cursor: str | None = Field(
        default=None,
        description=(
            "Cursor of the page that follows this one; absent when the page is not full or "
            "ends with a result that has no start time"
        ),
    )


class TimeSeriesProjection(BaseModel):
    """Projection model for time series data query."""

    qid: str
    output_parameters: dict[str, TaskResultOutputParameter]
    start_at: datetime


class TimeSeriesData(BaseModel):
    """Response model for time series data."""

    data: dict[str, list[ParameterModel]] = {}

    model_config = ConfigDict(arbitrary_types_allowed=True)


class TaskResultExcludeRequest(BaseModel):
    """Request body for toggling exclusion on a task result."""

    excluded: bool
    reason: str = ""


class TaskResultExcludeResponse(BaseModel):
    """Response after toggling exclusion on a task result."""

    task_id: str
    excluded: bool
    excluded_reason: str
    excluded_by_user_id: str | None = None
    excluded_by: str | None
    excluded_at: datetime | None


class DownloadFiguresAsZipRequest(BaseModel):
    """Request body for downloading task-result artifacts as a ZIP archive."""

    paths: list[str] = []
    filename: str = "figures.zip"


class TaskResultFilterParams(BaseModel):
    """Query filters of the cross-task result list."""

    status: str | None = Field(default=None, description="Task status filter")
    chip_id: str | None = Field(default=None, description="Chip ID filter")
    task_name: str | None = Field(default=None, description="Task name filter")
    qid: str | None = Field(default=None, description="Qubit or coupling ID filter")
    execution_id: str | None = Field(default=None, description="Execution ID filter")
    username: str | None = Field(default=None, description="Username filter")
    start_from: datetime | None = Field(
        default=None, description="Inclusive start time lower bound"
    )
    start_to: datetime | None = Field(default=None, description="Inclusive start time upper bound")
    message_contains: str | None = Field(
        default=None, description="Case-insensitive message search"
    )
    step_id: str | None = Field(
        default=None, description="Planned step id filter (invocation.step_id)"
    )
    call_id: str | None = Field(
        default=None, description="Planned call id filter (invocation.call_id)"
    )
    graph_node_id: str | None = Field(
        default=None,
        description=(
            "Execution graph node filter: the ``node_id`` of a node of "
            "GET /executions/{execution_id}/graph. Selects exactly the results that node "
            "counts, which step_id, call_id and task_name cannot when some of them are absent"
        ),
    )

    @field_validator("graph_node_id")
    @classmethod
    def _names_a_graph_node(cls, value: str | None) -> str | None:
        if value is not None:
            parse_graph_node_id(value)
        return value


class TaskResultPaginationParams(BaseModel):
    """Page of the cross-task result list."""

    skip: int = Field(default=0, ge=0, description="Number of rows to skip")
    limit: int = Field(default=50, ge=1, le=500, description="Maximum rows to return")
    include_counts: bool = Field(
        default=True,
        description=(
            "Include status counts and total count. When false, they are not computed: "
            "status_counts is empty and total is the number of returned items."
        ),
    )
    sort_order: Literal["desc", "asc"] = Field(
        default="desc", description="Sort direction by start_at"
    )
    cursor: str | None = Field(
        default=None,
        description=(
            "Opaque pagination cursor from a previous response with the same filters and "
            "sort_order. The page starts after that response, and skip is ignored."
        ),
    )


class TimeSeriesTaskResultParams(BaseModel):
    """Query parameters of the parameter time series."""

    chip_id: str = Field(description="Chip ID")
    parameter: str = Field(description="Parameter name")
    start_at: str = Field(description="Start time in ISO format")
    end_at: str = Field(description="End time in ISO format")
    tag: str | None = Field(default=None, description="Tag to filter by")
    qid: str | None = Field(default=None, description="Optional qubit ID to filter by")
