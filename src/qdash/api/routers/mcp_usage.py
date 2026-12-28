"""MCP usage router for QDash API."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query, status

from qdash.api.dependencies.aliases import McpUsageServiceDep
from qdash.api.lib.auth import BearerCredentialsDep
from qdash.api.lib.project import OwnerProjectContextDep, ProjectContextDep
from qdash.api.schemas.error import Detail
from qdash.api.schemas.mcp_usage import (
    McpUsageEventsCreate,
    McpUsageSummaryParams,
    McpUsageSummaryResponse,
)

router = APIRouter()


@router.post(
    "/mcp-usage/events",
    summary="Record MCP tool calls",
    operation_id="recordMcpUsageEvents",
    status_code=status.HTTP_204_NO_CONTENT,
)
def record_mcp_usage_events(
    body: McpUsageEventsCreate,
    ctx: ProjectContextDep,
    service: McpUsageServiceDep,
    credentials: BearerCredentialsDep,
) -> None:
    """Add finished MCP tool calls to the active project's hourly usage counts.

    The MCP server reports them. QDash keeps counts only, and not who made the calls.
    """
    service.record(ctx.project_id, body, secrets=(credentials.credentials,))


@router.get(
    "/mcp-usage/summary",
    summary="Summarize MCP tool usage",
    operation_id="getMcpUsageSummary",
    response_model=McpUsageSummaryResponse,
    responses={
        400: {"model": Detail, "description": "since is not before until"},
        403: {"model": Detail, "description": "The user does not own the project"},
    },
)
def get_mcp_usage_summary(
    ctx: OwnerProjectContextDep,
    service: McpUsageServiceDep,
    params: Annotated[McpUsageSummaryParams, Query()],
) -> McpUsageSummaryResponse:
    """Rank the active project's MCP tools by errors, truncation, size, or calls.

    Only project owners may read it. Calls are counted per hour and kept for 90 days.
    """
    return service.summary(ctx.project_id, params)
