"""Which MCP tools fail, answer at length, or cut their results, in counts per project.

The MCP server reports facts about finished tool calls (``packages/qdash-mcp/src/usage.ts``).
They are added to hourly buckets and not kept one by one, and nothing says whose agent called.
Any member's server reports; only the project's owners read the summary.

The texts a report holds, the names of a tool and of the client and the server's version, come from
outside. Each is stored only if it has the form of what it should be and holds no credential.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from qdash.api.lib.errors import ValidationError
from qdash.api.schemas.mcp_usage import McpUsageItem, McpUsageSummaryResponse, McpUsageTotals
from qdash.api.services.forum.agent_feedback import REFUSED_TOOL, redact_feedback
from qdash.common.utils.datetime import now
from qdash.datamodel.mcp_usage import OVERSIZED_RESPONSE_BYTES
from qdash.repository.mcp_usage import (
    McpUsageCounts,
    McpUsageGroup,
    McpUsageKey,
    MongoMcpUsageRepository,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from qdash.api.schemas.mcp_usage import (
        McpUsageEvent,
        McpUsageEventsCreate,
        McpUsageSummaryParams,
    )
    from qdash.datamodel.mcp_usage import McpUsageSort

MAX_CLIENT_NAMES = 20
# How a version with a credential in it is stored.
UNKNOWN_VERSION = "unknown"
_HOUR = timedelta(hours=1)
# The rules of packages/qdash-mcp/src/metadata.ts; the shared cases in
# packages/qdash-mcp/test/fixtures/usage-metadata-cases.json keep the two in step.
# One product token such as ``claude-code``, then perhaps a version. Words separated by spaces
# could be anything, a person's name included, so only the names of known clients may have them.
_CLIENT_NAME = re.compile(
    r"(?P<product>Visual Studio Code(?: - Insiders)?"
    r"|(?=.{1,40}(?:[ /]|\Z))[A-Za-z][A-Za-z0-9]*(?:[-_][A-Za-z0-9]+)*)"
    # ``2.1``, ``v1.108.0``, or ``1.2.0-beta.3``.
    r"(?:[ /]v?(?P<numbers>[0-9]{1,6}(?:\.[0-9]{1,6}){0,2})"
    r"(?P<suffix>[-+][A-Za-z][A-Za-z0-9]{0,15}(?:[.-][A-Za-z0-9]{1,16}){0,3})?)?"
)
# Digits as in a phone or an identity number, also with separators between them. A name has a digit
# or two, and the numbers of a version have eight at most, as in 2026.12.31.
_FIVE_DIGITS = re.compile(r"(?:[0-9][^0-9]*){5}")
_NINE_DIGITS = re.compile(r"(?:[0-9][^0-9]*){9}")
# In a server's version: nine digits in a row, more than a date has, nine in its own three numbers,
# or groups of digits after them.
_VERSION_NUMBER = re.compile(
    r"[0-9]{9}|^v?(?:[0-9]\.?){8,}[0-9]|[-+].*[0-9]{2,}[-._][0-9]{2,}[-._][0-9]{2,}"
)
# Words of at most 16 characters, so a long random string is no tool's name.
_TOOL_NAME = re.compile(r"qdash_[a-z][a-z0-9]{0,15}(?:_[a-z0-9]{1,16})*")
_CREDENTIAL_WORD = re.compile(
    r"token|passw(?:or)?d|secret|credential|authorization|bearer|cookie"
    r"|(?:api|access|private)[_-]?key",
    re.IGNORECASE,
)
_QDASH_KEY = re.compile(r"qdash_[A-Za-z0-9_-]{16,}", re.IGNORECASE)
# A run of letters and digits long enough to be a key, or a UUID.
_OPAQUE = re.compile(
    r"[A-Za-z0-9]{20,}"
    r"|(?=[A-Za-z]*[0-9])(?=[0-9]*[A-Za-z])[A-Za-z0-9]{16,}"
    r"|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}",
    re.IGNORECASE,
)
_SORT_FIELDS: dict[McpUsageSort, str] = {
    "errors": "error_count",
    "truncation": "truncated_count",
    "oversized": "oversized_count",
    "calls": "call_count",
    "max_response_bytes": "max_response_bytes",
}


def _holds_credential(text: str, secrets: Sequence[str]) -> bool:
    """Whether *text* holds, names, or looks like a credential."""
    return (
        _CREDENTIAL_WORD.search(text) is not None
        or _OPAQUE.search(text) is not None
        or redact_feedback(text, secrets) != text
    )


def safe_client_name(name: str | None, secrets: Sequence[str] = ()) -> str | None:
    """*name* if it is a product's name and perhaps its version, else None.

    It is kept whole or not at all: replacing the credential in a text would keep what was around
    it, such as a person's name or a path.
    """
    text = (name or "").strip()
    match = _CLIENT_NAME.fullmatch(text)
    refused = (
        match is None
        or _FIVE_DIGITS.search(match["product"]) is not None
        or _NINE_DIGITS.search(match["numbers"] or "") is not None
        or _FIVE_DIGITS.search(match["suffix"] or "") is not None
        or _QDASH_KEY.search(text) is not None
        or _holds_credential(text, secrets)
    )
    return None if refused else text


def safe_version(version: str, secrets: Sequence[str] = ()) -> str:
    """*version*, which has the form of one, or ``UNKNOWN_VERSION`` if it holds what is none."""
    refused = _VERSION_NUMBER.search(version) is not None or _holds_credential(version, secrets)
    return UNKNOWN_VERSION if refused else version


def safe_tool_name(name: str, secrets: Sequence[str] = ()) -> str:
    """*name*, or ``REFUSED_TOOL`` when it cannot be a tool's name."""
    is_name = (
        _TOOL_NAME.fullmatch(name) is not None
        and _FIVE_DIGITS.search(name) is None
        and not _holds_credential(name, secrets)
    )
    return name if is_name else REFUSED_TOOL


def _counts(event: McpUsageEvent) -> McpUsageCounts:
    return McpUsageCounts(
        call_count=1,
        error_count=int(event.outcome == "error"),
        error_counts={event.error_code: 1} if event.error_code is not None else {},
        truncated_count=int(event.truncated is True),
        truncation_known_count=int(event.truncated is not None),
        oversized_count=int(event.response_bytes >= OVERSIZED_RESPONSE_BYTES),
        retry_count=int(event.retry_count > 0),
        total_duration_ms=event.duration_ms,
        max_duration_ms=event.duration_ms,
        total_response_bytes=event.response_bytes,
        max_response_bytes=event.response_bytes,
    )


def _hour(moment: datetime) -> datetime:
    return moment.replace(minute=0, second=0, microsecond=0)


def _utc(moment: datetime) -> datetime:
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)


def _window(params: McpUsageSummaryParams, current: datetime) -> tuple[datetime, datetime]:
    """The full hours that cover the requested window, up to *current*.

    A window that has not begun yet stays as it is: the hour it falls in has calls from before it.
    """
    try:
        until = _utc(params.until) if params.until is not None else current
        since = _utc(params.since) if params.since is not None else until - timedelta(params.days)
        if since >= until:
            raise ValidationError("since must be before until")
        if since >= current:
            return since, until
        end = until if until == _hour(until) else _hour(until) + _HOUR
    except OverflowError as exc:
        raise ValidationError("since and until must be dates QDash can represent") from exc
    return _hour(since), min(end, current)


def _totals(counts: McpUsageCounts) -> McpUsageTotals:
    calls = counts.call_count
    return McpUsageTotals(
        call_count=calls,
        error_count=counts.error_count,
        error_counts=counts.error_counts,
        truncated_count=counts.truncated_count,
        truncation_known_count=counts.truncation_known_count,
        oversized_count=counts.oversized_count,
        retry_count=counts.retry_count,
        avg_duration_ms=counts.total_duration_ms / calls if calls else None,
        max_duration_ms=counts.max_duration_ms if calls else None,
        avg_response_bytes=counts.total_response_bytes / calls if calls else None,
        max_response_bytes=counts.max_response_bytes if calls else None,
    )


def _item(group: McpUsageGroup) -> McpUsageItem:
    return McpUsageItem(
        **_totals(group.counts).model_dump(),
        tool=group.tool,
        source=group.source,
        mcp_version=group.mcp_version,
        client_names=group.client_names[:MAX_CLIENT_NAMES],
    )


class McpUsageService:
    """Count MCP tool calls, and summarize the counts."""

    def __init__(self, repository: MongoMcpUsageRepository | None = None) -> None:
        """Keep the counts in *repository*, by default MongoDB."""
        self._repository = repository or MongoMcpUsageRepository()

    def record(
        self, project_id: str, request: McpUsageEventsCreate, *, secrets: Sequence[str] = ()
    ) -> None:
        """Count the reported calls in the current hour; *secrets* are values never to store."""
        bucket_start = _hour(now())
        client_name = safe_client_name(request.client_name, secrets)
        mcp_version = safe_version(request.mcp_version, secrets)
        buckets: dict[McpUsageKey, McpUsageCounts] = {}
        for event in request.events:
            key = McpUsageKey(
                bucket_start=bucket_start,
                tool=safe_tool_name(event.tool, secrets),
                source=event.source,
                mcp_version=mcp_version,
                client_name=client_name,
            )
            buckets.setdefault(key, McpUsageCounts()).add(_counts(event))
        self._repository.add(project_id, buckets.items())

    def summary(self, project_id: str, params: McpUsageSummaryParams) -> McpUsageSummaryResponse:
        """The project's calls in the window, in total and by tool, source, and server version."""
        current = now()
        since, until = _window(params, current)
        groups = (
            self._repository.summarize(
                project_id,
                since=since,
                until=until,
                source=None if params.source == "all" else params.source,
                mcp_version=params.mcp_version,
                tool=params.tool,
            )
            if since < current
            else []
        )
        totals = McpUsageCounts()
        for group in groups:
            totals.add(group.counts)
        sort_field = _SORT_FIELDS[params.sort_by]
        groups.sort(
            key=lambda group: (
                -getattr(group.counts, sort_field),
                -group.counts.call_count,
                group.tool,
                group.source,
                group.mcp_version,
            )
        )
        return McpUsageSummaryResponse(
            window_start=since,
            window_end=until,
            oversized_threshold_bytes=OVERSIZED_RESPONSE_BYTES,
            totals=_totals(totals),
            items=[_item(group) for group in groups[: params.limit]],
            total_items=len(groups),
            has_more=len(groups) > params.limit,
        )
