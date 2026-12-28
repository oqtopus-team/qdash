"""Vocabulary and limits of the usage aggregates of MCP tool calls."""

from typing import Literal, TypeAlias

# How long an hourly bucket is kept, and the longest window a summary covers by default.
MCP_USAGE_RETENTION_DAYS = 90
# A call whose result has at least this many bytes counts as oversized: 64 KiB.
OVERSIZED_RESPONSE_BYTES = 65_536

# What a summary ranks its groups by, most first.
McpUsageSort: TypeAlias = Literal[
    "errors", "truncation", "oversized", "calls", "max_response_bytes"
]
