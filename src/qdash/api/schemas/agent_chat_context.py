"""Schemas for an agent chat's model context: its size, a manual compaction, and a handoff."""

from pydantic import BaseModel, Field

MAX_FOCUS_LENGTH = 2000
"""Longest compaction focus or handoff goal, as the agent runtime accepts it."""


class AgentChatCompactionSchema(BaseModel):
    """The latest compaction of a chat: earlier history the model now sees only summarized."""

    entry_id: str = Field(..., description="The compaction's entry in the runtime's transcript")
    first_kept_entry_id: str | None = Field(
        default=None,
        description="The oldest entry the model still sees verbatim after the summary",
    )
    summary: str = Field(..., description="The summary that replaced the earlier history")
    created_at: int | None = Field(
        default=None, description="When the summary was written, in Unix milliseconds"
    )


class AgentChatContextModelSchema(BaseModel):
    """The model whose context window a chat's context is measured against."""

    provider: str
    name: str


class AgentChatContextResponse(BaseModel):
    """How full a chat's model context is."""

    estimated_tokens: int = Field(
        ..., ge=0, description="Estimated tokens of the model's next request over the context"
    )
    context_window: int | None = Field(
        default=None, description="The model's context window in tokens; null when unknown"
    )
    utilization: float | None = Field(
        default=None,
        ge=0,
        description="estimated_tokens / context_window; null when the window is unknown",
    )
    active_message_count: int = Field(
        ..., ge=0, description="Messages the model sees, a compaction summary included"
    )
    compaction_count: int = Field(..., ge=0, description="Compactions of the chat so far")
    latest_compaction: AgentChatCompactionSchema | None = None
    model: AgentChatContextModelSchema | None = Field(
        default=None, description="The chat's model; null when none is configured"
    )


class AgentChatCompactRequest(BaseModel):
    """A manual compaction of a chat's context."""

    instructions: str | None = Field(
        default=None,
        max_length=MAX_FOCUS_LENGTH,
        description="What the summary should focus on, as typed after /compact",
    )


class AgentChatCompactResponse(BaseModel):
    """The outcome of a manual compaction."""

    compacted: bool = Field(
        ..., description="False when the context had nothing old enough to summarize"
    )
    summary: str | None = Field(default=None, description="The new summary, when compacted")
    context: AgentChatContextResponse


class AgentChatHandoffRequest(BaseModel):
    """A handoff brief that continues a chat in a new one."""

    goal: str | None = Field(
        default=None,
        max_length=MAX_FOCUS_LENGTH,
        description="What the new chat should focus on",
    )


class AgentChatHandoffResponse(BaseModel):
    """A brief for the first message of a new chat, for the user to review before sending."""

    prompt: str = Field(..., description="The brief: goal, constraints, progress, and next steps")
    title: str = Field(..., description="A title for the new chat")
