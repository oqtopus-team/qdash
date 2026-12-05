"""Document model for per-user agent chat sessions."""

from datetime import datetime
from typing import Annotated, Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field
from pymongo import ASCENDING, DESCENDING, IndexModel

from qdash.common.utils.datetime import now
from qdash.dbmodel.odm import Document


class AgentChatSteer(BaseModel):
    """Where a user message sent while an answer was written landed in the conversation."""

    request_id: Annotated[str, Field(description="The steer's request ID, so it is shown once")]
    entry_id: Annotated[
        str | None, Field(default=None, description="Its entry in the runtime's transcript")
    ]
    placement: Annotated[
        Literal["exact", "approximate"],
        Field(
            default="exact",
            description=(
                "exact: the chat saw where it landed. approximate: it was confirmed after the "
                "answer it interrupted was saved as one message, and follows that message."
            ),
        ),
    ]


class AgentChatMessage(BaseModel):
    """Single message inside a chat session."""

    role: Annotated[str, Field(description='"user" or "assistant"')]
    content: Annotated[
        str, Field(description="Message content (markdown or serialized blocks JSON)")
    ]
    attached_image: Annotated[
        str | None,
        Field(default=None, description="Optional base64 image attached on the user side"),
    ]
    steer: Annotated[
        AgentChatSteer | None,
        Field(default=None, description="Set on a user message sent while an answer was written"),
    ]
    entry_id: Annotated[
        str | None,
        Field(
            default=None,
            description=(
                "An assistant answer's entry in the runtime's transcript, as the chat stream "
                "reported it; a chat can be branched from such an answer only"
            ),
        ),
    ]
    turn_request_id: Annotated[
        str | None,
        Field(
            default=None,
            description=(
                "The chat turn this message belongs to (the turn's request ID): its user message "
                "and everything the server recorded for it"
            ),
        ),
    ]
    created_at: Annotated[datetime, Field(default_factory=now)]


TurnStatus = Literal["running", "completed", "failed", "stopped", "noop"]


class AgentChatServerTurn(BaseModel):
    """The latest chat turn the server records, whoever watches it. Server only.

    The API writes the turn's messages (the user's message, progress, and its end)
    into ``messages`` as the runtime streams them, each tagged with its
    ``turn_request_id``; a client save cannot replace those of this or any earlier
    recorded turn (see ``merge_saved_messages``).
    """

    request_id: Annotated[str, Field(description="The turn's request ID")]
    project_id: Annotated[
        str | None, Field(default=None, description="The project it was sent from")
    ]
    status: Annotated[TurnStatus, Field(default="running")]
    start_index: Annotated[int, Field(default=0, description="How many messages precede the turn")]
    continuing: Annotated[bool, Field(default=False, description="A continue: no user message")]
    stop_requested: Annotated[bool, Field(default=False, description="The user asked to stop it")]
    error: Annotated[str | None, Field(default=None, description="Why it failed")]
    started_at: Annotated[datetime, Field(default_factory=now)]
    updated_at: Annotated[datetime, Field(default_factory=now)]
    ended_at: Annotated[datetime | None, Field(default=None)]


class AgentChatBranchOrigin(BaseModel):
    """Where a branched chat came from. Set by the server only; a client never writes it."""

    source_session_id: Annotated[str, Field(description="The chat session it was branched from")]
    source_entry_id: Annotated[str, Field(description="The answer it was branched at")]
    source_conversation_id: Annotated[
        str | None,
        Field(default=None, description="The source's conversation in the store; None is the root"),
    ]
    project_id: Annotated[
        str | None, Field(default=None, description="The project it was branched in")
    ]
    status: Annotated[
        Literal["pending", "ready"],
        Field(
            default="ready",
            description=(
                "pending: recorded before the runtime forked it, hidden from the chat list, and "
                "counted as a user of the store until it is ready or removed"
            ),
        ),
    ]
    operation_id: Annotated[
        str | None,
        Field(
            default=None,
            description=(
                "The branch request that holds a pending branch; only it may finish or remove it"
            ),
        ),
    ]
    lease_expires_at: Annotated[
        datetime | None,
        Field(
            default=None,
            description=(
                "Until when that request holds the pending branch; after it, a retry or the "
                "cleanup may take it over. None: no request holds it."
            ),
        ),
    ]
    created_at: Annotated[datetime, Field(default_factory=now)]


class AgentChatSessionDocument(Document):
    """Persisted AgentChatPage session owned by a single user."""

    username: Annotated[str, Field(description="Owner username")]
    session_id: Annotated[str, Field(description="Client-generated session identifier")]
    title: Annotated[str, Field(default="New Chat", description="Display title")]
    context: Annotated[
        dict[str, Any] | None,
        Field(default=None, description="Optional chat context (e.g. chip_id/qid scope)"),
    ]
    messages: Annotated[list[AgentChatMessage], Field(default_factory=list)]
    store_session_id: Annotated[
        str | None,
        Field(
            default=None,
            description=(
                "The session whose runtime store (transcript and workspace) this chat uses; "
                "None is its own session_id. Set by the server only."
            ),
        ),
    ]
    conversation_id: Annotated[
        str | None,
        Field(
            default=None,
            description="The chat's conversation in that store; None is the root. Server only.",
        ),
    ]
    branch: Annotated[
        AgentChatBranchOrigin | None,
        Field(default=None, description="Set on a chat branched from an answer of another one"),
    ]
    deleted_at: Annotated[
        datetime | None,
        Field(
            default=None,
            description=(
                "Set when the user deleted the chat: hidden everywhere, kept only while it is the "
                "last user of its store and the runtime has not yet confirmed removing that store, "
                "or while stopping its turn is unconfirmed"
            ),
        ),
    ]
    turn: Annotated[
        AgentChatServerTurn | None,
        Field(default=None, description="The latest turn the server records. Server only."),
    ]
    revision: Annotated[
        int,
        Field(
            default=0,
            description=(
                "Bumped by every write of messages, so a write based on an older copy is "
                "detected and merged again"
            ),
        ),
    ]
    stop_pending: Annotated[
        bool,
        Field(
            default=False,
            description=(
                "Set on a deleted chat whose turn the runtime could not be told to stop: the "
                "deleted chat is kept, even while a branch still uses its store, until a retry "
                "confirms that nothing of it runs"
            ),
        ),
    ]
    created_at: Annotated[datetime, Field(default_factory=now)]
    updated_at: Annotated[datetime, Field(default_factory=now)]

    model_config = ConfigDict(from_attributes=True)

    class Settings:
        """Mongo metadata."""

        # Legacy physical name kept from the Copilot era so existing chats stay readable.
        name = "copilot_chat_session"
        indexes: ClassVar = [
            IndexModel(
                [("username", ASCENDING), ("session_id", ASCENDING)],
                unique=True,
                name="username_session_unique_idx",
            ),
            IndexModel(
                [("username", ASCENDING), ("updated_at", DESCENDING)],
                name="username_updated_idx",
            ),
            IndexModel(
                [("username", ASCENDING), ("store_session_id", ASCENDING)],
                name="username_store_session_idx",
            ),
        ]
