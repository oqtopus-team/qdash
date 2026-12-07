"""Conversions between stored chat sessions and their API schemas."""

from __future__ import annotations

from qdash.api.schemas.agent_chat_session import (
    AgentChatBranchSchema,
    AgentChatContext,
    AgentChatMessageSchema,
    AgentChatSessionResponse,
    AgentChatSessionSummary,
    AgentChatSteerSchema,
    AgentChatTurnSchema,
)
from qdash.common.utils.datetime import now
from qdash.dbmodel.agent_chat_session import (
    AgentChatMessage,
    AgentChatSessionDocument,
    AgentChatSteer,
)


class _NoTurn:
    """A response that names no recorded turn: its reader's project is not known."""


NO_TURN = _NoTurn()


def to_doc_message(msg: AgentChatMessageSchema) -> AgentChatMessage:
    return AgentChatMessage(
        role=msg.role,
        content=msg.content,
        attached_image=msg.attached_image,
        steer=AgentChatSteer(**msg.steer.model_dump()) if msg.steer else None,
        entry_id=msg.entry_id,
        turn_request_id=msg.turn_request_id,
        created_at=msg.created_at or now(),
    )


def to_schema_message(msg: AgentChatMessage) -> AgentChatMessageSchema:
    return AgentChatMessageSchema(
        role=msg.role,
        content=msg.content,
        attached_image=msg.attached_image,
        steer=AgentChatSteerSchema(**msg.steer.model_dump()) if msg.steer else None,
        entry_id=msg.entry_id,
        turn_request_id=msg.turn_request_id,
        created_at=msg.created_at,
    )


def to_branch_schema(doc: AgentChatSessionDocument) -> AgentChatBranchSchema | None:
    if doc.branch is None:
        return None
    return AgentChatBranchSchema(
        source_session_id=doc.branch.source_session_id,
        source_entry_id=doc.branch.source_entry_id,
    )


def to_turn_schema(
    doc: AgentChatSessionDocument, project_id: str | None
) -> AgentChatTurnSchema | None:
    """The session's recorded turn, named only to a reader in the project it was sent from.

    A reader in no project (``project_id`` None) is named no turn, even one recorded
    without a project.
    """
    turn = doc.turn
    if turn is None or project_id is None or turn.project_id != project_id:
        return None
    return AgentChatTurnSchema(
        request_id=turn.request_id,
        project_id=turn.project_id,
        status=turn.status,
        start_index=turn.start_index,
        continuing=turn.continuing,
        started_at=turn.started_at,
    )


def to_response(
    doc: AgentChatSessionDocument, *, turn_project: str | None | _NoTurn = NO_TURN
) -> AgentChatSessionResponse:
    """The session as returned to its owner; ``turn`` only for a reader in ``turn_project``."""
    return AgentChatSessionResponse(
        session_id=doc.session_id,
        title=doc.title,
        context=AgentChatContext.from_stored(doc.context),
        messages=[to_schema_message(m) for m in doc.messages],
        branch=to_branch_schema(doc),
        turn=None if isinstance(turn_project, _NoTurn) else to_turn_schema(doc, turn_project),
        created_at=doc.created_at,
        updated_at=doc.updated_at,
    )


def to_summary(doc: AgentChatSessionDocument) -> AgentChatSessionSummary:
    return AgentChatSessionSummary(
        session_id=doc.session_id,
        title=doc.title,
        context=AgentChatContext.from_stored(doc.context),
        message_count=len(doc.messages),
        branch=to_branch_schema(doc),
        created_at=doc.created_at,
        updated_at=doc.updated_at,
    )
