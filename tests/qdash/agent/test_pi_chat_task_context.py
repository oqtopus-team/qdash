"""Tests for a chat about one task result on the Pi backend."""

from __future__ import annotations

import base64
import json
from typing import Any

import pytest

from qdash.agent.config import AgentConfig, ModelConfig
from qdash.agent.contracts import ChatRequest, TaskChatTarget, TaskContext, TaskContextBundle
from qdash.agent.prompts.task_chat import build_language_instruction
from qdash.api.services.agent import pi_chat
from qdash.api.services.agent.chat.task_opening import collect_task_figures, task_opening_message
from qdash.api.services.agent.runtime_presentation import relay

_IMAGES_SENT = {
    "experiment_figure": True,
    "experiment_figure_paths": ["fig.png"],
    "expected_images": [{"alt_text": "expected image", "index": 0}],
    "task_name": "CheckQubitSpectroscopy",
}


@pytest.fixture(autouse=True)
def no_stored_user_instructions(monkeypatch: pytest.MonkeyPatch) -> None:
    """Task-context tests run without the user-settings database."""
    monkeypatch.setattr(pi_chat.payload, "user_instructions", lambda _username: None)


def _config() -> AgentConfig:
    return AgentConfig(
        enabled=True,
        model=ModelConfig(provider="ollama", name="gemma4:31b", reasoning_effort="none"),
    )


def _bundle() -> TaskContextBundle:
    return TaskContextBundle(
        context=TaskContext(
            task_knowledge_prompt="knowledge-v1",
            chip_id="chip-1",
            qid="4",
            output_parameters={"coarse_qubit_frequency": {"value": 4.21}},
        ),
        image_base64="experiment-b64",
        expected_images=[("expected-b64", "expected image")],
        figure_paths=["fig.png"],
    )


def _request(message: str = "Is this result trustworthy?") -> ChatRequest:
    return ChatRequest(
        task=TaskChatTarget(
            task_name="CheckQubitSpectroscopy",
            chip_id="chip-1",
            qid="4",
            execution_id="exec-1",
            task_id="task-1",
        ),
        message=message,
        session_id="session-1",
        request_id="request-1",
    )


def test_auto_language_follows_the_latest_user_message() -> None:
    config = _config().model_copy(update={"response_language": "auto"})

    instruction = build_language_instruction(config)

    assert "same language as the user's latest message" in instruction


async def _collect(
    monkeypatch: pytest.MonkeyPatch,
    *,
    stored: list[dict[str, Any]],
    envelopes: list[dict[str, Any]] | None = None,
    request: ChatRequest | None = None,
) -> tuple[dict[str, Any], list[tuple[str, dict[str, Any]]], list[list[dict[str, Any]]]]:
    """Run one turn against a stubbed runtime, returning payload, events and writes."""
    captured: dict[str, Any] = {}
    saved: list[list[dict[str, Any]]] = []
    lines = envelopes or [
        {
            "v": 1,
            "event": "result",
            "data": {
                "blocks": [{"type": "text", "content": "Looks good", "chart": None}],
                "assessment": None,
            },
            "internal": {"answer": "Looks good"},
        }
    ]

    async def ensure_agent_session(_username: str, _session_id: str) -> None:
        return None

    monkeypatch.setattr(pi_chat.streaming, "ensure_agent_session", ensure_agent_session)

    async def fake_stream_payload(payload, *, step, auth, extra_result=None, recorder=None):
        captured["auth"] = auth
        captured["payload"] = payload
        captured["step"] = step

        async def _lines():
            for line in lines:
                yield json.dumps(line)

        async for event in relay(_lines(), extra_result=extra_result):
            yield event

    monkeypatch.setattr(pi_chat.streaming, "stream_payload", fake_stream_payload)

    events = [
        _parse(sse)
        async for sse in pi_chat.stream(
            request or _request(),
            _config(),
            username="alice",
            auth=pi_chat.QDashAuth("alice-token", "alice-project"),
            task=_bundle(),
            images_sent=_IMAGES_SENT,
        )
    ]
    return captured, events, saved


def _parse(sse: str) -> tuple[str, dict[str, Any]]:
    name, data = sse.strip().split("\n", 1)
    return name.removeprefix("event: "), json.loads(data.removeprefix("data: "))


class TestTaskOpeningMessage:
    def test_carries_context_task_and_figure_counts(self) -> None:
        prompt = task_opening_message(
            bundle=_bundle(),
            config=_config(),
            user_message="Is this trustworthy?",
            language_instruction="Always respond in English.",
        )

        assert "knowledge-v1" in prompt
        assert "1 expected reference figure(s) first, then 1 figure(s)" in prompt
        assert prompt.endswith("## Your task\n\nIs this trustworthy?")

    def test_tells_the_model_to_answer_from_the_provided_context(self) -> None:
        prompt = task_opening_message(
            bundle=_bundle(),
            config=_config(),
            user_message="hi",
            language_instruction="",
        )

        guidance = prompt.index("## How to answer")
        assert guidance < prompt.index("## Your task")
        assert "Do not re-fetch this result" in prompt

    def test_does_not_request_the_blocks_json_schema(self) -> None:
        prompt = task_opening_message(
            bundle=_bundle(),
            config=_config(),
            user_message="hi",
            language_instruction="",
        )

        assert "valid JSON object" not in prompt

    def test_no_longer_demands_a_review_block(self) -> None:
        prompt = task_opening_message(
            bundle=_bundle(),
            config=_config(),
            user_message="hi",
            language_instruction="",
        )

        assert "**AI review**" not in prompt
        assert "knowledge" in prompt


def test_task_figures_carry_the_media_type_of_their_bytes() -> None:
    def b64(data: bytes) -> str:
        return base64.b64encode(data).decode("ascii")

    bundle = TaskContextBundle(
        context=TaskContext(task_knowledge_prompt="k", chip_id="chip-1", qid="4"),
        image_base64=None,
        expected_images=[(b64(b"\xff\xd8\xff\xe0JFIF"), "expected")],
        experiment_images=[
            (b64(b"\x89PNG\r\n\x1a\nIHDR"), "png"),
            (b64(b"RIFF\x24\x00\x00\x00WEBPVP8 "), "webp"),
            ("not-base64!", "unknown"),
        ],
    )

    assert [figure["mimeType"] for figure in collect_task_figures(bundle)] == [
        "image/jpeg",
        "image/png",
        "image/webp",
        "image/png",
    ]


class TestStream:
    @pytest.mark.asyncio
    async def test_session_creation_failure_blocks_runtime_request(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def fail(_username: str, _session_id: str) -> None:
            raise RuntimeError("database unavailable")

        runtime = pytest.fail
        monkeypatch.setattr(pi_chat.streaming, "ensure_agent_session", fail)
        monkeypatch.setattr(pi_chat.streaming, "stream_payload", runtime)

        events = [
            _parse(sse)
            async for sse in pi_chat.stream(
                _request(),
                _config(),
                username="alice",
                auth=pi_chat.QDashAuth("alice-token", "alice-project"),
                task=_bundle(),
                images_sent=_IMAGES_SENT,
            )
        ]

        assert events == [
            (
                "error",
                {"step": "init", "detail": "Could not persist the chat session"},
            )
        ]

    @pytest.mark.asyncio
    async def test_first_turn_sends_context_and_figures(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        captured, _, _ = await _collect(monkeypatch, stored=[])

        payload = captured["payload"]
        assert payload["owner_id"] == "alice"
        assert payload["request_id"] == "request-1"
        assert payload["message"] == "Is this result trustworthy?"
        # The context goes ahead of the message; the runtime appends the message
        # after expanding a skill command, so it is not folded in here.
        assert "knowledge-v1" in payload["initial_context"]
        assert payload["initial_context"].endswith("## Your task\n\n")
        assert "Is this result trustworthy?" not in payload["initial_context"]
        assert "initial_message" not in payload
        assert [image["data"] for image in payload["initial_images"]] == [
            "expected-b64",
            "experiment-b64",
        ]
        assert payload["thinking_level"] == "off"
        assert captured["step"] == "run_chat"
        assert captured["auth"] == pi_chat.QDashAuth("alice-token", "alice-project")
        assert "alice-token" not in json.dumps(payload)

    @pytest.mark.asyncio
    async def test_runtime_decides_whether_to_use_opening_context(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        captured, _, _ = await _collect(monkeypatch, stored=[{"role": "user"}])

        payload = captured["payload"]
        assert payload["message"] == "Is this result trustworthy?"
        assert "knowledge-v1" in payload["initial_context"]
        assert payload["initial_images"]

    @pytest.mark.asyncio
    async def test_skill_command_is_sent_raw_for_the_runtime_to_expand(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        captured, _, _ = await _collect(
            monkeypatch,
            stored=[],
            request=_request(message="/skill:qdash-characterization remeasure T1"),
        )

        payload = captured["payload"]
        assert payload["message"] == "/skill:qdash-characterization remeasure T1"
        assert "/skill:" not in payload["initial_context"]
        assert "initial_message" not in payload

    @pytest.mark.asyncio
    async def test_images_sent_rides_on_the_result_event(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _, events, saved = await _collect(monkeypatch, stored=[])

        name, result = events[-1]
        assert name == "result"
        assert result["images_sent"] == _IMAGES_SENT
        assert result["blocks"] == [{"type": "text", "content": "Looks good", "chart": None}]
        assert saved == []

    @pytest.mark.asyncio
    async def test_missing_session_id_is_rejected(self) -> None:
        request = _request().model_copy(update={"session_id": None})

        events = [
            _parse(sse)
            async for sse in pi_chat.stream(
                request,
                _config(),
                username="alice",
                auth=pi_chat.QDashAuth("alice-token", "alice-project"),
                task=_bundle(),
                images_sent=_IMAGES_SENT,
            )
        ]

        assert events == [
            (
                "error",
                {
                    "step": "init",
                    "detail": "session_id is required by the Pi chat backend",
                },
            )
        ]


@pytest.mark.asyncio
async def test_task_chat_forwards_turn_attachments_separately(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """User attachments reach the runtime on follow-up turns as well as the opening turn."""
    request = ChatRequest.model_validate(
        {
            **_request().model_dump(by_alias=True),
            "images": [{"data": "iVBORw0KGgo=", "mimeType": "image/png"}],
        }
    )
    captured, _, _ = await _collect(monkeypatch, stored=[{"role": "user"}], request=request)
    assert captured["payload"]["images"] == [{"data": "iVBORw0KGgo=", "mimeType": "image/png"}]
    assert len(captured["payload"]["initial_images"]) == 2


@pytest.mark.asyncio
async def test_investigation_opening_replaces_only_the_first_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An investigation's logs open a new conversation; the typed message stays the turn."""
    captured: dict[str, Any] = {}
    ensured: list[str] = []

    async def ensure_agent_session(_username: str, session_id: str) -> None:
        ensured.append(session_id)

    async def fake_stream_payload(payload, *, step, auth, extra_result=None, recorder=None):
        captured["payload"] = payload
        captured["extra_result"] = extra_result
        yield "event: result\ndata: {}\n\n"

    monkeypatch.setattr(pi_chat.streaming, "ensure_agent_session", ensure_agent_session)
    monkeypatch.setattr(pi_chat.streaming, "stream_payload", fake_stream_payload)
    request = ChatRequest(
        message="Investigate why execution e1 failed.",
        session_id="session-1",
        request_id="request-1",
    )
    _ = [
        event
        async for event in pi_chat.stream(
            request,
            _config(),
            username="alice",
            auth=pi_chat.QDashAuth("alice-token", "alice-project"),
            opening_message="# Investigate a failure\n...",
        )
    ]
    payload = captured["payload"]
    assert ensured == ["session-1"]
    assert payload["initial_message"] == "# Investigate a failure\n..."
    assert payload["message"] == "Investigate why execution e1 failed."
    assert "initial_images" not in payload
    assert captured["extra_result"] is None
