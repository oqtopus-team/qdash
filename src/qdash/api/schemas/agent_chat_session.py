"""Schemas for persisted agent chat sessions."""

from collections.abc import Mapping
from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class AgentChatSteerSchema(BaseModel):
    """Where a user message sent while an answer was written landed in the conversation."""

    request_id: str = Field(..., min_length=1, max_length=200)
    entry_id: str | None = Field(default=None, max_length=64)
    placement: Literal["exact", "approximate"] = Field(
        default="exact",
        description=(
            "exact: the chat saw where it landed. approximate: it was confirmed after the "
            "answer it interrupted was saved as one message, and follows that message."
        ),
    )


class AgentChatMessageSchema(BaseModel):
    """One message inside an agent chat session."""

    role: str = Field(..., description='"user" or "assistant"')
    content: str = Field(..., description="Message content")
    attached_image: str | None = Field(default=None)
    steer: AgentChatSteerSchema | None = Field(
        default=None, description="Set on a user message sent while an answer was written"
    )
    entry_id: str | None = Field(
        default=None,
        pattern=r"^[0-9]{1,15}$",
        description=(
            "An assistant answer's entry in the runtime's transcript, from the chat stream's "
            "result; the chat can be branched from that answer"
        ),
    )
    turn_request_id: str | None = Field(
        default=None,
        max_length=200,
        description=(
            "The chat turn this message belongs to. The server records the latest turn's "
            "messages itself; a save cannot replace them."
        ),
    )
    created_at: datetime | None = Field(default=None)


class AgentChatBranchSchema(BaseModel):
    """Where a branched chat came from."""

    source_session_id: str = Field(..., description="The chat session it was branched from")
    source_entry_id: str = Field(..., description="The answer it was branched at")


class AgentChatTurnSchema(BaseModel):
    """The latest turn the server records for a chat, as a reloaded page needs it.

    A page that reattaches to a turn, or follows one another window started, finds
    the turn's messages by ``request_id`` (each carries it as ``turn_request_id``)
    and uses ``status`` to tell a running turn from one whose end is saved.
    """

    request_id: str = Field(..., description="The turn's request ID")
    project_id: str | None = Field(default=None, description="The project it was sent from")
    status: Literal["running", "completed", "failed", "stopped", "noop"] = Field(
        ..., description="Whether the turn still runs, or how it ended"
    )
    start_index: int = Field(..., description="How many messages precede the turn")
    continuing: bool = Field(default=False, description="A continue: no user message")
    started_at: datetime | None = Field(default=None)


def _context_field(alias: str, description: str) -> Any:
    """An optional camelCase context field that is left out of responses when unset."""
    return Field(
        default=None,
        alias=alias,
        exclude_if=lambda value: value is None,
        description=description,
    )


class AgentChatInvestigationContext(BaseModel):
    """The failed execution, or one task of it, that a chat investigates."""

    # Stored as the UI wrote it, so keys this model does not name are kept.
    model_config = ConfigDict(extra="allow", validate_by_name=True, validate_by_alias=True)

    execution_id: str | None = _context_field("executionId", "Execution that failed")
    task_id: str | None = _context_field("taskId", "Failed task, when one is named")
    task_name: str | None = _context_field("taskName", "Name of that task")
    qid: str | None = _context_field("qid", "Qubit or coupling of that task")
    chip_id: str | None = _context_field("chipId", "Chip of the execution")


class AgentChatContext(BaseModel):
    """What a chat is about: one calibration result, or an investigated failure.

    A task chat sets ``taskName``, ``chipId``, ``qid``, ``executionId`` and ``taskId``; an
    investigation chat sets only ``investigation``. Unset fields are left out of responses,
    so a task chat context never carries an ``investigation`` key.
    """

    # Stored as the UI wrote it, so keys this model does not name are kept.
    model_config = ConfigDict(extra="allow", validate_by_name=True, validate_by_alias=True)

    task_name: str | None = _context_field("taskName", "Task of the calibration result")
    chip_id: str | None = _context_field("chipId", "Chip of the calibration result")
    qid: str | None = _context_field("qid", "Qubit or coupling of the calibration result")
    execution_id: str | None = _context_field("executionId", "Execution of the result")
    task_id: str | None = _context_field("taskId", "Task result ID")
    investigation: AgentChatInvestigationContext | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description="Set instead of the task fields when the chat investigates a failure",
    )

    @classmethod
    def from_stored(cls, raw: Mapping[str, Any] | None) -> "AgentChatContext | None":
        """The context as saved on a session document, or None when it has none."""
        return None if raw is None else cls.model_validate(raw)

    def to_stored(self) -> dict[str, Any]:
        """The context to save: the keys the client sent under their wire names, minus nulls."""
        return self.model_dump(by_alias=True, exclude_unset=True)


class AgentChatSessionResponse(BaseModel):
    """Full session payload returned to the client."""

    session_id: str
    title: str
    context: AgentChatContext | None = None
    messages: list[AgentChatMessageSchema] = Field(default_factory=list)
    branch: AgentChatBranchSchema | None = None
    turn: AgentChatTurnSchema | None = Field(
        default=None, description="The latest turn the server records for the chat"
    )
    created_at: datetime
    updated_at: datetime


class AgentChatSessionSummary(BaseModel):
    """Lightweight session entry used in the session list."""

    session_id: str
    title: str
    context: AgentChatContext | None = None
    message_count: int = 0
    branch: AgentChatBranchSchema | None = None
    created_at: datetime
    updated_at: datetime


class ListAgentChatSessionsResponse(BaseModel):
    """Response for GET /agent/chat/sessions."""

    sessions: list[AgentChatSessionSummary]


class CreateAgentChatSessionRequest(BaseModel):
    """Body for POST /agent/chat/sessions."""

    session_id: str = Field(..., description="Client-generated session identifier")
    title: str = Field(default="New Chat")
    context: AgentChatContext | None = None
    messages: list[AgentChatMessageSchema] = Field(default_factory=list)


class UpdateAgentChatSessionRequest(BaseModel):
    """Body for PATCH /agent/chat/sessions/{session_id}."""

    title: str | None = None
    context: AgentChatContext | None = None
    messages: list[AgentChatMessageSchema] | None = None


class CreateAgentChatBranchRequest(BaseModel):
    """Body for POST /agent/chat/sessions/{session_id}/branches."""

    entry_id: str = Field(
        ...,
        pattern=r"^[0-9]{1,15}$",
        description="The saved answer to branch at: its runtime entry ID",
    )
    target_session_id: str = Field(
        ...,
        min_length=1,
        max_length=200,
        description=(
            "Client-generated ID of the new chat session; sending the same request again "
            "returns the same branch"
        ),
    )


# ---------------------------------------------------------------------------
# Read-only snapshots shared with a project
# ---------------------------------------------------------------------------


class AgentChatShareBlockType(StrEnum):
    """The kind of one piece of a shared answer.

    A named enum, so generated clients give it its own name instead of a generic
    ``Type`` that would take that name from another schema's enum.
    """

    TEXT = "text"
    CHART = "chart"
    UI = "ui"


class AgentChatShareBlockSchema(BaseModel):
    """One user-facing piece of a shared answer."""

    type: AgentChatShareBlockType
    content: str | None = Field(
        default=None, description="Markdown for text; the plain-text fallback for ui"
    )
    chart: dict[str, Any] | None = Field(default=None, description="Plotly data and layout")
    ui: dict[str, Any] | None = Field(default=None, description="A read-only composed UI spec")


class AgentChatShareMessageSchema(BaseModel):
    """One message of a shared snapshot, without tool steps or runtime identifiers."""

    role: Literal["user", "assistant"]
    blocks: list[AgentChatShareBlockSchema] = Field(default_factory=list)
    is_error: bool = Field(default=False, description="The answer ended with an error")
    figures_attached: bool = Field(
        default=False,
        description="The user message went out with figures; the snapshot does not keep them",
    )
    incomplete: Literal["stopped", "interrupted"] | None = Field(
        default=None, description="The answer did not end normally"
    )
    omitted_content: bool = Field(
        default=False,
        description="Tool steps, figures or interactive cards of the answer were left out",
    )
    created_at: datetime | None = None


class AgentChatShareSummary(BaseModel):
    """A chat's snapshot shared with the current project, as its owner manages it."""

    share_id: str
    project_id: str
    title: str
    message_count: int
    created_at: datetime = Field(..., description="When the chat was first shared")
    snapshot_at: datetime = Field(..., description="When the snapshot was last copied")


class AgentChatShareStatusResponse(BaseModel):
    """Whether one of the caller's chats is shared with the current project."""

    share: AgentChatShareSummary | None = None


class AgentChatShareResponse(BaseModel):
    """A shared snapshot as a project member reads it."""

    share_id: str
    project_id: str
    title: str
    owner_username: str
    messages: list[AgentChatShareMessageSchema]
    created_at: datetime = Field(..., description="When the chat was first shared")
    snapshot_at: datetime = Field(..., description="When the snapshot was last copied")
    is_owner: bool = Field(..., description="The caller owns the chat and may update the snapshot")
    can_revoke: bool = Field(
        ..., description="The caller may stop sharing: the chat's owner or a project owner"
    )


class DeleteAgentChatSessionResponse(BaseModel):
    """Confirms that a chat session was deleted."""

    deleted: bool
