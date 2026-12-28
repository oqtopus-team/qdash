"""Vocabulary of the product feedback an agent sends about QDash, and of the user's policy."""

from typing import Literal, TypeAlias

AgentFeedbackCategory: TypeAlias = Literal[
    "bug",
    "missing_capability",
    "confusing_description",
    "ambiguous_response",
    "inefficient_workflow",
    "documentation",
    "feature_request",
]

# Whether a user's agents may post feedback in a project: never, after the user approved the
# report, or without asking.
AgentFeedbackMode: TypeAlias = Literal["off", "ask", "auto"]
DEFAULT_AGENT_FEEDBACK_MODE: AgentFeedbackMode = "ask"

# How a tool call of the reporting MCP session was made: by the client, or by a Code Mode script.
AgentToolCallSource: TypeAlias = Literal["mcp", "code_mode"]
AgentToolCallOutcome: TypeAlias = Literal["ok", "error"]
# Why a call failed, as a category: the error's own text may hold data and is never reported.
# packages/qdash-mcp/src/telemetry.ts assigns them.
AgentToolCallErrorCode: TypeAlias = Literal[
    "unknown_tool",
    "validation_error",
    "unauthorized",
    "forbidden",
    "not_found",
    "rate_limited",
    "timeout",
    "cancelled",
    "not_approved",
    "code_mode_limit",
    "script_error",
    "upstream_error",
    "internal_error",
]
