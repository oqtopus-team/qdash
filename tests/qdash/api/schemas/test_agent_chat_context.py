"""Tests for the typed agent chat context and its stored round trip."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from qdash.api.schemas.agent_chat_session import (
    AgentChatContext,
    AgentChatSessionSummary,
    CreateAgentChatSessionRequest,
)

TASK_CONTEXT: dict[str, Any] = {
    "taskName": "CheckRabi",
    "chipId": "64Qv3",
    "qid": "0",
    "executionId": "20260101-001",
    "taskId": "task-1",
}


def _response_context(stored: dict[str, Any] | None) -> Any:
    summary = AgentChatSessionSummary(
        session_id="s",
        title="t",
        context=AgentChatContext.from_stored(stored),
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
        updated_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    return summary.model_dump(mode="json", by_alias=True)["context"]


@pytest.mark.parametrize(
    "raw",
    [
        pytest.param(TASK_CONTEXT, id="task"),
        pytest.param({"investigation": {"executionId": "e1", "taskId": "t1"}}, id="investigation"),
        pytest.param({**TASK_CONTEXT, "legacyKey": 1}, id="extra-key"),
    ],
)
def test_context_round_trips_under_wire_names(raw: dict[str, Any]) -> None:
    request = CreateAgentChatSessionRequest.model_validate({"session_id": "s", "context": raw})
    assert request.context is not None

    stored = request.context.to_stored()

    assert stored == raw
    assert _response_context(stored) == raw


def test_task_context_response_has_no_investigation_key() -> None:
    # The UI treats any context with an "investigation" key as an investigation chat.
    assert "investigation" not in _response_context(TASK_CONTEXT)


def test_investigation_nulls_are_left_out() -> None:
    raw = {"investigation": {"executionId": "e1", "taskId": None, "qid": None}}
    request = CreateAgentChatSessionRequest.model_validate({"session_id": "s", "context": raw})
    assert request.context is not None

    assert request.context.to_stored() == {"investigation": {"executionId": "e1"}}


def test_missing_context_stays_none() -> None:
    assert AgentChatContext.from_stored(None) is None
    assert _response_context(None) is None
