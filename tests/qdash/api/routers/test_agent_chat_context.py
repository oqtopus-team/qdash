"""Router tests for a chat's model context: read it, compact it, and hand it off."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from qdash.agent.config import AgentConfig, ModelConfig
from qdash.api.app.error_handlers import register_error_handlers
from qdash.api.lib import auth
from qdash.api.routers import agent
from qdash.api.schemas.auth import UserInDB
from qdash.api.services.agent import pi_chat
from qdash.api.services.agent.chat.runtime_target import ChatUnavailableError, RuntimeTarget
from qdash.api.services.agent.pi_chat import context as context_service

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

CONTEXT = {
    "estimated_tokens": 84_000,
    "context_window": 200_000,
    "utilization": 0.42,
    "active_message_count": 12,
    "compaction_count": 1,
    "latest_compaction": {
        "entry_id": "17",
        "first_kept_entry_id": "12",
        "summary": "## Goal\n- T1",
        "created_at": 1_700,
    },
    "model": {"provider": "anthropic", "name": "claude-test"},
}
MODEL = ModelConfig(provider="anthropic", name="claude-test")


class Runtime:
    """The agent runtime's HTTP answers, and the requests it received."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.answer: Callable[[httpx.Request], httpx.Response] = lambda _r: httpx.Response(
            200, json=CONTEXT
        )

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.answer(request)

    def body(self, index: int = -1) -> dict[str, object]:
        loaded = json.loads(self.requests[index].content)
        return {str(key): value for key, value in loaded.items()}


@pytest.fixture
def runtime(monkeypatch: pytest.MonkeyPatch) -> Runtime:
    fake = Runtime()
    original = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: original(transport=httpx.MockTransport(fake.handle), **kwargs),
    )
    monkeypatch.setenv("AGENT_RUNTIME_TOKEN", "internal-token")
    return fake


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    user = UserInDB(
        user_id="alice-id",
        username="alice",
        access_token="alice-token",
        hashed_password="unused",
        default_project_id="default-project",
    )
    monkeypatch.setattr(
        auth, "get_user_by_token", lambda token: user if token == user.access_token else None
    )

    async def target(username: str, session_id: str) -> RuntimeTarget:
        assert username == "alice"
        if session_id == "deleted":
            raise ChatUnavailableError(404, "Chat session deleted not found")
        if session_id == "b1":
            return RuntimeTarget("s1", "7", "gen-1")
        return RuntimeTarget(session_id, generation="gen-0")

    async def default_model() -> ModelConfig:
        return MODEL

    monkeypatch.setattr(pi_chat, "runtime_target", target)
    monkeypatch.setattr(pi_chat, "default_chat_model", default_model)
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(agent.router)
    with TestClient(app) as test_client:
        yield test_client


HEADERS = {"Authorization": "Bearer alice-token", "X-Project-Id": "p1"}


def test_the_context_is_read_for_the_users_own_chat_where_the_runtime_keeps_it(
    client: TestClient, runtime: Runtime
) -> None:
    response = client.get("/chat/sessions/b1/context", headers=HEADERS)
    assert response.status_code == 200, response.text
    assert response.json() == CONTEXT
    request = runtime.requests[0]
    assert request.url.path == "/chat/context"
    assert request.headers["Authorization"] == "Bearer internal-token"
    assert request.headers["X-QDash-Token"] == "alice-token"
    assert request.headers["X-QDash-Project-Id"] == "p1"
    # The branch's store and conversation come from the stored session, never the request.
    assert runtime.body() == {
        "owner_id": "alice",
        "conversation_id": "b1",
        "store_session_id": "s1",
        "store_conversation_id": "7",
        "store_generation": "gen-1",
        "model": {"provider": "anthropic", "name": "claude-test"},
    }
    # Without a project header, the user's default project is named.
    client.get("/chat/sessions/s2/context", headers={"Authorization": "Bearer alice-token"})
    assert runtime.requests[-1].headers["X-QDash-Project-Id"] == "default-project"


def test_unauthenticated_and_deleted_chats_reach_no_runtime(
    client: TestClient, runtime: Runtime
) -> None:
    assert client.get("/chat/sessions/s1/context").status_code in (401, 403)
    response = client.get("/chat/sessions/deleted/context", headers=HEADERS)
    assert response.status_code == 404
    assert runtime.requests == []


def test_a_compaction_sends_the_trimmed_focus_and_returns_the_new_context(
    client: TestClient, runtime: Runtime
) -> None:
    runtime.answer = lambda _r: httpx.Response(
        200, json={"compacted": True, "summary": "## Goal\n- T1", "context": CONTEXT}
    )
    response = client.post(
        "/chat/sessions/s1/compact", json={"instructions": "  keep chip IDs  "}, headers=HEADERS
    )
    assert response.status_code == 200, response.text
    assert response.json() == {"compacted": True, "summary": "## Goal\n- T1", "context": CONTEXT}
    assert runtime.requests[-1].url.path == "/chat/compact"
    assert runtime.body()["instructions"] == "keep chip IDs"

    # A blank focus sends none.
    client.post("/chat/sessions/s1/compact", json={"instructions": "   "}, headers=HEADERS)
    assert "instructions" not in runtime.body()
    client.post("/chat/sessions/s1/compact", json={}, headers=HEADERS)
    assert "instructions" not in runtime.body()

    # A focus longer than the runtime accepts is refused before it is sent.
    sent = len(runtime.requests)
    response = client.post(
        "/chat/sessions/s1/compact", json={"instructions": "x" * 2001}, headers=HEADERS
    )
    assert response.status_code == 422
    assert len(runtime.requests) == sent


@pytest.mark.parametrize(
    ("status", "reason", "expected_status", "expected_detail"),
    [
        (409, "busy", 409, "The chat is answering. Try again when it has finished."),
        (409, "awaiting_user", 409, "waiting for your answer or approval"),
        (409, "stale_store", 409, "Reload it"),
        (502, "compaction_failed", 502, "Summarizing the chat failed"),
        (500, None, 502, "The Agent runtime failed the request"),
    ],
)
def test_a_refused_compaction_is_reported_with_a_public_message(
    client: TestClient,
    runtime: Runtime,
    status: int,
    reason: str | None,
    expected_status: int,
    expected_detail: str,
) -> None:
    runtime.answer = lambda _r: httpx.Response(
        status, json={"error": "internal /state/path detail", "reason": reason}
    )
    response = client.post("/chat/sessions/s1/compact", json={}, headers=HEADERS)
    assert response.status_code == expected_status
    detail = response.json()["detail"]
    assert expected_detail in detail
    assert "/state/path" not in detail


def test_a_handoff_sends_the_goal_and_returns_the_brief(
    client: TestClient, runtime: Runtime
) -> None:
    runtime.answer = lambda _r: httpx.Response(
        200, json={"prompt": "## Goal\n- Plot T1", "title": "T1 follow-up"}
    )
    response = client.post(
        "/chat/sessions/s1/handoff", json={"goal": " plot the trend "}, headers=HEADERS
    )
    assert response.status_code == 200, response.text
    assert response.json() == {"prompt": "## Goal\n- Plot T1", "title": "T1 follow-up"}
    assert runtime.requests[-1].url.path == "/chat/handoff"
    assert runtime.body()["goal"] == "plot the trend"

    runtime.answer = lambda _r: httpx.Response(422, json={"reason": "no_model"})
    response = client.post("/chat/sessions/s1/handoff", json={}, headers=HEADERS)
    assert response.status_code == 422
    assert "model is not available" in response.json()["detail"]

    runtime.answer = lambda _r: httpx.Response(409, json={"reason": "empty_conversation"})
    response = client.post("/chat/sessions/s1/handoff", json={}, headers=HEADERS)
    assert response.status_code == 409
    assert response.json()["detail"] == "The chat has nothing to hand off yet."


def test_an_unreachable_or_confused_runtime_is_reported(
    client: TestClient, runtime: Runtime
) -> None:
    def unreachable(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    runtime.answer = unreachable
    response = client.get("/chat/sessions/s1/context", headers=HEADERS)
    assert response.status_code == 503
    assert response.json()["detail"] == "The Agent runtime is not reachable"

    runtime.answer = lambda _r: httpx.Response(200, json={"estimated_tokens": "many"})
    response = client.get("/chat/sessions/s1/context", headers=HEADERS)
    assert response.status_code == 502


@pytest.mark.asyncio
async def test_the_default_model_is_the_first_available_chat_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = ModelConfig(provider="openai", name="gpt-a")
    second = ModelConfig(provider="anthropic", name="claude-b")
    config = AgentConfig(enabled=True, chat_models=[first, second])
    monkeypatch.setattr(context_service, "load_agent_config", lambda: config)

    async def available() -> set[tuple[str, str]]:
        return {("anthropic", "claude-b")}

    monkeypatch.setattr(context_service, "available_chat_models", available)
    assert await context_service.default_chat_model() == second

    async def none_available() -> set[tuple[str, str]]:
        return set()

    monkeypatch.setattr(context_service, "available_chat_models", none_available)
    assert await context_service.default_chat_model() is None
