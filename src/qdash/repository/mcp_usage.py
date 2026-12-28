"""Hourly usage aggregates of MCP tool calls."""

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, cast, get_args

from pymongo.errors import DuplicateKeyError

from qdash.datamodel.agent_feedback import AgentToolCallErrorCode, AgentToolCallSource
from qdash.dbmodel.workspace.mcp_usage import McpToolUsageBucketDocument

_ERROR_CODES = cast("tuple[AgentToolCallErrorCode, ...]", get_args(AgentToolCallErrorCode))
_SUMMED = (
    "call_count",
    "error_count",
    "truncated_count",
    "truncation_known_count",
    "oversized_count",
    "retry_count",
    "total_duration_ms",
    "total_response_bytes",
)
_LARGEST = ("max_duration_ms", "max_response_bytes")


@dataclass(frozen=True, slots=True)
class McpUsageKey:
    """What the calls of one bucket share besides their project."""

    bucket_start: datetime
    tool: str
    source: AgentToolCallSource
    mcp_version: str
    client_name: str | None


@dataclass(slots=True)
class McpUsageCounts:
    """Counts of a set of calls."""

    call_count: int = 0
    error_count: int = 0
    error_counts: dict[AgentToolCallErrorCode, int] = field(default_factory=dict)
    truncated_count: int = 0
    truncation_known_count: int = 0
    oversized_count: int = 0
    retry_count: int = 0
    total_duration_ms: int = 0
    max_duration_ms: int = 0
    total_response_bytes: int = 0
    max_response_bytes: int = 0

    def add(self, other: "McpUsageCounts") -> None:
        """Count the calls of *other* as well."""
        for name in _SUMMED:
            setattr(self, name, getattr(self, name) + getattr(other, name))
        for name in _LARGEST:
            setattr(self, name, max(getattr(self, name), getattr(other, name)))
        for code, count in other.error_counts.items():
            self.error_counts[code] = self.error_counts.get(code, 0) + count


@dataclass(frozen=True, slots=True)
class McpUsageGroup:
    """The calls of one tool, source, and server version in a window."""

    tool: str
    source: AgentToolCallSource
    mcp_version: str
    counts: McpUsageCounts
    client_names: list[str]


def _match(
    project_id: str | None, since: datetime, until: datetime, **filters: str | None
) -> dict[str, Any]:
    """Select the buckets that start in ``[since, until)`` and pass the filters that are not None."""
    optional = {"project_id": project_id, **filters}
    return {
        "bucket_start": {"$gte": since, "$lt": until},
        **{name: value for name, value in optional.items() if value is not None},
    }


def _count_fields() -> dict[str, Any]:
    """The ``$group`` fields that ``_counts`` reads."""
    return {
        **{name: {"$sum": f"${name}"} for name in _SUMMED},
        **{name: {"$max": f"${name}"} for name in _LARGEST},
        **{f"error_{code}": {"$sum": f"$error_counts.{code}"} for code in _ERROR_CODES},
    }


def _counts(row: dict[str, Any]) -> McpUsageCounts:
    return McpUsageCounts(
        **{name: row[name] for name in (*_SUMMED, *_LARGEST)},
        error_counts={code: row[f"error_{code}"] for code in _ERROR_CODES if row[f"error_{code}"]},
    )


class MongoMcpUsageRepository:
    """The buckets of every project; a write names one, and a read names one or covers all."""

    def add(self, project_id: str, buckets: Iterable[tuple[McpUsageKey, McpUsageCounts]]) -> None:
        """Add counts to their buckets, each in one atomic update."""
        for key, counts in buckets:
            bucket = {
                "project_id": project_id,
                "bucket_start": key.bucket_start,
                "tool": key.tool,
                "source": key.source,
                "mcp_version": key.mcp_version,
                "client_name": key.client_name,
            }
            increments = {name: getattr(counts, name) for name in _SUMMED}
            increments |= {f"error_counts.{code}": n for code, n in counts.error_counts.items()}
            update = {
                "$inc": increments,
                "$max": {name: getattr(counts, name) for name in _LARGEST},
            }
            collection = McpToolUsageBucketDocument.get_collection()
            try:
                collection.update_one(bucket, update, upsert=True)
            except DuplicateKeyError:
                # Another writer inserted the bucket meanwhile; now there is one to update.
                collection.update_one(bucket, update, upsert=True)

    def summarize(
        self,
        project_id: str | None,
        *,
        since: datetime,
        until: datetime,
        source: AgentToolCallSource | None = None,
        mcp_version: str | None = None,
        tool: str | None = None,
    ) -> list[McpUsageGroup]:
        """The calls in the buckets that start in ``[since, until)``, in no set order.

        Without a *project_id* the calls of every project count.
        """
        match = _match(project_id, since, until, source=source, mcp_version=mcp_version, tool=tool)
        group: dict[str, Any] = {
            "_id": {"tool": "$tool", "source": "$source", "mcp_version": "$mcp_version"},
            "client_names": {"$addToSet": "$client_name"},
            **_count_fields(),
        }
        rows = McpToolUsageBucketDocument.aggregate([{"$match": match}, {"$group": group}]).run()
        return [
            McpUsageGroup(
                tool=row["_id"]["tool"],
                source=row["_id"]["source"],
                mcp_version=row["_id"]["mcp_version"],
                counts=_counts(row),
                client_names=sorted(name for name in row["client_names"] if name is not None),
            )
            for row in rows
        ]

    def hourly(
        self,
        project_id: str | None,
        *,
        since: datetime,
        until: datetime,
        source: AgentToolCallSource | None = None,
        tool: str | None = None,
    ) -> dict[datetime, McpUsageCounts]:
        """The calls by the UTC hour in ``[since, until)`` they count in; idle hours are left out.

        Without a *project_id* the calls of every project count.
        """
        match = _match(project_id, since, until, source=source, tool=tool)
        group = {"_id": "$bucket_start", **_count_fields()}
        rows = McpToolUsageBucketDocument.aggregate([{"$match": match}, {"$group": group}]).run()
        # The driver returns UTC times without an offset.
        return {row["_id"].replace(tzinfo=UTC): _counts(row) for row in rows}
