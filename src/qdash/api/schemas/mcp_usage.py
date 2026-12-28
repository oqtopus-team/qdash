"""Schema definitions for the usage aggregates of MCP tool calls."""

from datetime import datetime
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from qdash.api.schemas.forum import AGENT_TOOL_NAME_PATTERN, AgentFeedbackToolCall
from qdash.datamodel.agent_feedback import AgentToolCallErrorCode, AgentToolCallSource
from qdash.datamodel.mcp_usage import MCP_USAGE_RETENTION_DAYS, McpUsageSort

MAX_USAGE_EVENTS = 100
# A semantic version such as 1.13.0 or 1.13.0-rc.1+build.1, perhaps after a v; dev for a checkout, or
# unknown for anything else. The server follows it too (packages/qdash-mcp/src/version.ts).
MCP_VERSION_PATTERN = (
    r"^(?:dev|unknown|v?(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)"
    r"(?:-(?:0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*)"
    r"(?:\.(?:0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*))*)?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?)$"
)


class McpUsageEvent(AgentFeedbackToolCall):
    """One finished tool call: never its arguments, result, script, user, or error text.

    A failed call returned no data, so truncated must be None for it.
    """

    @model_validator(mode="after")
    def _failed_call_has_no_truncation(self) -> Self:
        if self.outcome == "error" and self.truncated is not None:
            raise ValueError("truncated must be None for the outcome error")
        return self


class McpUsageEventsCreate(BaseModel):
    """Tool calls one MCP server instance reports."""

    model_config = ConfigDict(extra="forbid")

    mcp_version: str = Field(
        ...,
        max_length=64,
        pattern=MCP_VERSION_PATTERN,
        description="Version of the QDash MCP server: a release, dev, or unknown",
    )
    client_name: str | None = Field(
        default=None,
        max_length=128,
        description=(
            "Product name of the MCP client, perhaps with its version, such as codex or "
            "claude-code/2.1. Any other text is not stored; None when unknown."
        ),
    )
    events: list[McpUsageEvent] = Field(
        ...,
        min_length=1,
        max_length=MAX_USAGE_EVENTS,
        description="The calls, counted in the hour QDash receives them",
    )


class McpUsageSummaryParams(BaseModel):
    """Window, filters, and ranking of the usage summary."""

    days: int = Field(
        default=7,
        ge=1,
        le=MCP_USAGE_RETENTION_DAYS,
        description="Days before until that the window covers, unless since is given",
    )
    since: datetime | None = Field(
        default=None, description="Start of the window; without an offset, in UTC"
    )
    until: datetime | None = Field(
        default=None, description="End of the window, exclusive; now when omitted"
    )
    source: Literal["all", "mcp", "code_mode"] = Field(
        default="all",
        description="Only calls of the client (mcp), or only those of scripts (code_mode)",
    )
    mcp_version: str | None = Field(
        default=None, max_length=64, description="Only calls of this server version"
    )
    tool: str | None = Field(
        default=None, pattern=AGENT_TOOL_NAME_PATTERN, description="Only calls of this tool"
    )
    sort_by: McpUsageSort = Field(
        default="errors", description="Count or size that ranks the items, largest first"
    )
    limit: int = Field(default=50, ge=1, le=100, description="Max items to return")


class McpUsageTotals(BaseModel):
    """Counts of tool calls. call_count is the denominator of each count but truncated_count."""

    call_count: int = Field(..., description="Calls")
    error_count: int = Field(..., description="Failed calls, of call_count")
    error_counts: dict[AgentToolCallErrorCode, int] = Field(
        ..., description="Failed calls by category; a category without one is left out"
    )
    truncated_count: int = Field(
        ..., description="Calls whose result left data out, of truncation_known_count"
    )
    truncation_known_count: int = Field(
        ..., description="Calls known to have left data out or not; failed calls are not"
    )
    oversized_count: int = Field(
        ...,
        description="Calls with a result of oversized_threshold_bytes or more, of call_count",
    )
    retry_count: int = Field(
        ...,
        description=(
            "Calls right after a failed call of the same tool in their session, of call_count. "
            "Calls to a server without sessions never count as retries."
        ),
    )
    avg_duration_ms: float | None = Field(..., description="Mean duration; None without calls")
    max_duration_ms: int | None = Field(..., description="Longest call; None without calls")
    avg_response_bytes: float | None = Field(
        ..., description="Mean size of the results; None without calls"
    )
    max_response_bytes: int | None = Field(..., description="Largest result; None without calls")


class McpUsageItem(McpUsageTotals):
    """Counts of one tool's calls from one source to one server version."""

    tool: str = Field(
        ..., description="Name of the tool, or (refused) for names the server does not offer"
    )
    source: AgentToolCallSource = Field(
        ...,
        description=(
            "mcp for calls of the client, code_mode for those of a qdash_execute script, which "
            "happen within that tool's own mcp call"
        ),
    )
    mcp_version: str = Field(..., description="Version of the QDash MCP server")
    client_names: list[str] = Field(
        ..., description="Clients that made the calls, in alphabetical order, at most 20"
    )


class McpUsageSummaryResponse(BaseModel):
    """What the MCP tool calls of a project looked like in a window."""

    window_start: datetime = Field(
        ..., description="Start of the window, moved back to the full hour that calls count in"
    )
    window_end: datetime = Field(
        ..., description="End of the window, moved on to the full hour or, before that, now"
    )
    oversized_threshold_bytes: int = Field(
        ..., description="Size from which a result counts as oversized"
    )
    totals: McpUsageTotals = Field(
        ..., description="Every call in the window that passes the filters"
    )
    items: list[McpUsageItem] = Field(..., description="Calls by tool, source, and version, ranked")
    total_items: int = Field(..., description="Items before limit was applied")
    has_more: bool = Field(..., description="Whether limit left items out")
