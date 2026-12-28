"""Document model for the usage aggregates of MCP tool calls."""

from datetime import datetime
from typing import Annotated, ClassVar

from pydantic import ConfigDict, Field
from pymongo import ASCENDING, IndexModel

from qdash.datamodel.agent_feedback import AgentToolCallErrorCode, AgentToolCallSource
from qdash.datamodel.mcp_usage import MCP_USAGE_RETENTION_DAYS
from qdash.dbmodel.odm import Document


class McpToolUsageBucketDocument(Document):
    """Counts of one tool's calls in one project, UTC hour, source, server version, and client.

    It holds no argument, result, script, user, or error text of a call.
    """

    project_id: Annotated[str, Field(description="Project the calls were made in")]
    bucket_start: Annotated[datetime, Field(description="Top of the UTC hour the calls count in")]
    tool: Annotated[str, Field(description="Name of the QDash tool, or (refused)")]
    source: Annotated[
        AgentToolCallSource,
        Field(description="mcp for a call of the client, code_mode for one of a script"),
    ]
    mcp_version: Annotated[str, Field(description="Version of the QDash MCP server")]
    client_name: Annotated[
        str | None,
        Field(default=None, max_length=128, description="Redacted client name; None when unknown"),
    ]
    call_count: Annotated[int, Field(description="Calls, the denominator of most counts")]
    error_count: Annotated[int, Field(description="Failed calls")]
    error_counts: Annotated[
        dict[AgentToolCallErrorCode, int],
        Field(default_factory=dict, description="Failed calls by category; none is left out"),
    ]
    truncated_count: Annotated[int, Field(description="Calls whose result left data out")]
    truncation_known_count: Annotated[
        int,
        Field(
            description="Calls that say whether data was left out: truncated_count's denominator"
        ),
    ]
    oversized_count: Annotated[
        int, Field(description="Calls with a result of OVERSIZED_RESPONSE_BYTES or more")
    ]
    retry_count: Annotated[
        int, Field(description="Calls that came right after a failed call of the same tool")
    ]
    total_duration_ms: Annotated[int, Field(description="Sum of the calls' durations")]
    max_duration_ms: Annotated[int, Field(description="Longest call")]
    total_response_bytes: Annotated[int, Field(description="Sum of the results' sizes")]
    max_response_bytes: Annotated[int, Field(description="Largest result")]

    class Settings:
        """Settings for the document."""

        name = "mcp_tool_usage_bucket"
        indexes: ClassVar = [
            IndexModel(
                [
                    ("project_id", ASCENDING),
                    ("bucket_start", ASCENDING),
                    ("tool", ASCENDING),
                    ("source", ASCENDING),
                    ("mcp_version", ASCENDING),
                    ("client_name", ASCENDING),
                ],
                unique=True,
                name="bucket_unique_idx",
            ),
            IndexModel(
                [("project_id", ASCENDING), ("bucket_start", ASCENDING)],
                name="project_bucket_idx",
            ),
            IndexModel(
                [("bucket_start", ASCENDING)],
                expireAfterSeconds=MCP_USAGE_RETENTION_DAYS * 24 * 60 * 60,
                name="bucket_start_ttl_idx",
            ),
        ]

    model_config = ConfigDict(from_attributes=True)
