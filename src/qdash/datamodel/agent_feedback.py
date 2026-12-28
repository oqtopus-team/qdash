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
