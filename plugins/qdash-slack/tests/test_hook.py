"""Posting events through the webhook, the bot API, or an injected sender."""

import json
import logging
import sys
import threading
import types
from collections.abc import Iterator
from typing import Any, ClassVar

import pytest

import qdash_slack.hook as hook_module
from qdash.plugin_sdk import (
    AgentInterventionEvent,
    ParametersUpdatedEvent,
    TaskCompletedEvent,
    TaskFailedEvent,
)
from qdash_slack.config import SlackPluginConfig
from qdash_slack.formatter import format_event_payload
from qdash_slack.hook import (
    MAX_PENDING_MESSAGES,
    SENDER_THREAD_NAME,
    SlackDeliveryError,
    SlackEventHook,
    post_to_webhook,
)

WEBHOOK = "https://hooks.slack.com:8443/services/T000/B000/secret?x=1"
FAILED = TaskFailedEvent(task_name="CheckT1", qid="3", error="boom")


class FakeResponse:
    def __init__(self, status: int) -> None:
        self.status = status

    def read(self) -> bytes:
        return b"ok"


class FakeConnection:
    instances: ClassVar[list["FakeConnection"]] = []
    status = 200
    error: Exception | None = None

    def __init__(self, host: str, port: int | None, *, timeout: float) -> None:
        self.host, self.port, self.timeout = host, port, timeout
        self.requests: list[tuple[str, str, bytes, dict[str, str]]] = []
        self.closed = False
        FakeConnection.instances.append(self)

    def request(self, method: str, path: str, *, body: bytes, headers: dict[str, str]) -> None:
        if FakeConnection.error is not None:
            raise FakeConnection.error
        self.requests.append((method, path, body, headers))

    def getresponse(self) -> FakeResponse:
        return FakeResponse(FakeConnection.status)

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def connection(monkeypatch: pytest.MonkeyPatch) -> type[FakeConnection]:
    monkeypatch.setattr(FakeConnection, "instances", [])
    monkeypatch.setattr(FakeConnection, "status", 200)
    monkeypatch.setattr(FakeConnection, "error", None)
    monkeypatch.setattr(hook_module, "HTTPSConnection", FakeConnection)
    return FakeConnection


class FakeApiError(Exception):
    def __init__(self, response: dict[str, str]) -> None:
        super().__init__("api error")
        self.response = response


class FakeWebClient:
    """Records the clients built and the messages posted; Slack's method name is camelCase."""

    instances: ClassVar[list["FakeWebClient"]] = []
    fail = False

    def __init__(self, *, token: str, timeout: int) -> None:
        self.token, self.timeout = token, timeout
        self.posts: list[dict[str, Any]] = []
        self.__dict__["chat_postMessage"] = self._post
        FakeWebClient.instances.append(self)

    def _post(self, **kwargs: Any) -> None:
        if FakeWebClient.fail:
            raise FakeApiError({"error": "channel_not_found"})
        self.posts.append(kwargs)


@pytest.fixture
def slack_sdk(monkeypatch: pytest.MonkeyPatch) -> type[FakeWebClient]:
    package = types.ModuleType("slack_sdk")
    monkeypatch.setattr(package, "WebClient", FakeWebClient, raising=False)
    errors = types.ModuleType("slack_sdk.errors")
    monkeypatch.setattr(errors, "SlackApiError", FakeApiError, raising=False)
    monkeypatch.setitem(sys.modules, "slack_sdk", package)
    monkeypatch.setitem(sys.modules, "slack_sdk.errors", errors)
    monkeypatch.setattr(FakeWebClient, "instances", [])
    monkeypatch.setattr(FakeWebClient, "fail", False)
    return FakeWebClient


@pytest.fixture(autouse=True)
def close_created_hooks(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Close every hook a test creates, so no sender thread outlives its test."""
    created: list[SlackEventHook] = []
    original = SlackEventHook.__init__

    def init(self: SlackEventHook, *args: Any, **kwargs: Any) -> None:
        original(self, *args, **kwargs)
        created.append(self)

    monkeypatch.setattr(SlackEventHook, "__init__", init)
    yield
    for hook in created:
        hook.close(timeout=5)


def test_unconfigured_hook_does_nothing(connection: type[FakeConnection]) -> None:
    sent: list[dict[str, Any]] = []
    hook = SlackEventHook(sender=sent.append)

    hook.on_event(FAILED)

    assert hook.config == SlackPluginConfig()
    assert sent == []
    assert connection.instances == []


def test_hook_built_without_arguments_reads_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("QDASH_SLACK_WEBHOOK_URL", WEBHOOK)
    monkeypatch.setenv("QDASH_SLACK_EVENTS", "task.completed")

    hook = SlackEventHook()

    assert hook.config.webhook_url == WEBHOOK
    assert hook.config.enabled_events == {"task.completed"}


def test_hook_built_from_a_malformed_environment_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QDASH_SLACK_WEBHOOK_URL", "http://hooks.slack.com/x")

    with pytest.raises(ValueError, match="https://"):
        SlackEventHook()


def test_events_filter_selects_what_is_sent() -> None:
    sent: list[dict[str, Any]] = []
    config = SlackPluginConfig(webhook_url=WEBHOOK)
    hook = SlackEventHook(config, sender=sent.append, background=False)

    hook.on_event(TaskCompletedEvent(task_name="CheckRabi", qid="1"))
    hook.on_event(FAILED)
    hook.on_event(ParametersUpdatedEvent(qid="1", parameter_names=("t1",)))

    assert [payload["text"] for payload in sent] == [
        "Task failed: CheckT1: CheckT1 on 3",
        "Parameters updated: 1: t1",
    ]


def test_webhook_posts_json_over_https(connection: type[FakeConnection]) -> None:
    config = SlackPluginConfig(webhook_url=WEBHOOK, timeout_seconds=2.0)
    SlackEventHook(config, background=False).on_event(FAILED)

    (sent,) = connection.instances
    assert (sent.host, sent.port, sent.timeout) == ("hooks.slack.com", 8443, 2.0)
    (request,) = sent.requests
    method, path, body, headers = request
    assert (method, path) == ("POST", "/services/T000/B000/secret?x=1")
    assert headers == {"Content-Type": "application/json; charset=utf-8"}
    assert json.loads(body) == format_event_payload(FAILED)
    assert sent.closed


def test_webhook_error_status_raises_without_the_url(connection: type[FakeConnection]) -> None:
    connection.status = 404

    with pytest.raises(SlackDeliveryError, match="HTTP 404") as raised:
        SlackEventHook(SlackPluginConfig(webhook_url=WEBHOOK), background=False).on_event(FAILED)

    assert "secret" not in str(raised.value)
    assert connection.instances[0].closed


def test_webhook_network_error_raises_without_the_url(connection: type[FakeConnection]) -> None:
    connection.error = TimeoutError(f"timed out reaching {WEBHOOK}")

    with pytest.raises(SlackDeliveryError, match="TimeoutError") as raised:
        SlackEventHook(SlackPluginConfig(webhook_url=WEBHOOK), background=False).on_event(FAILED)

    assert "secret" not in str(raised.value)
    assert raised.value.__cause__ is None
    assert raised.value.__suppress_context__


@pytest.mark.parametrize("url", ["http://hooks.slack.com/x", "file:///etc/passwd"])
def test_webhook_sender_refuses_other_schemes(url: str, connection: type[FakeConnection]) -> None:
    with pytest.raises(SlackDeliveryError, match="https://"):
        post_to_webhook(url, {"text": "x", "blocks": []}, timeout=1.0)

    assert connection.instances == []


def test_bot_posts_with_chat_post_message(
    slack_sdk: type[FakeWebClient], connection: type[FakeConnection]
) -> None:
    config = SlackPluginConfig(bot_token="xoxb-1", channel_id="C1", timeout_seconds=2.6)

    SlackEventHook(config, background=False).on_event(FAILED)

    (client,) = slack_sdk.instances
    assert (client.token, client.timeout) == ("xoxb-1", 3)
    payload = format_event_payload(FAILED)
    assert client.posts == [{"channel": "C1", "text": payload["text"], "blocks": payload["blocks"]}]
    assert connection.instances == []


def test_bot_posts_agent_events_to_the_agent_channel(slack_sdk: type[FakeWebClient]) -> None:
    config = SlackPluginConfig(bot_token="xoxb-1", channel_id="C1", agent_channel_id="C-agent")
    hook = SlackEventHook(config, background=False)

    hook.on_event(AgentInterventionEvent(intervention_id="i-1", action="opened", status="open"))
    hook.on_event(FAILED)

    assert [post["channel"] for client in slack_sdk.instances for post in client.posts] == [
        "C-agent",
        "C1",
    ]


def test_webhook_takes_precedence_over_the_bot(
    slack_sdk: type[FakeWebClient], connection: type[FakeConnection]
) -> None:
    config = SlackPluginConfig(webhook_url=WEBHOOK, bot_token="xoxb-1", channel_id="C1")

    SlackEventHook(config, background=False).on_event(FAILED)

    assert len(connection.instances) == 1
    assert slack_sdk.instances == []


def test_bot_api_error_raises_delivery_error(slack_sdk: type[FakeWebClient]) -> None:
    slack_sdk.fail = True
    config = SlackPluginConfig(bot_token="xoxb-secret", channel_id="C1")

    with pytest.raises(SlackDeliveryError, match="channel_not_found") as raised:
        SlackEventHook(config, background=False).on_event(FAILED)

    assert "xoxb-secret" not in str(raised.value)


def test_bot_without_slack_sdk_explains_the_extra(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "slack_sdk", None)
    config = SlackPluginConfig(bot_token="xoxb-1", channel_id="C1")

    with pytest.raises(SlackDeliveryError, match=r"qdash-slack\[bot\]"):
        SlackEventHook(config, background=False).on_event(FAILED)


def test_background_hook_posts_in_order_from_a_daemon_thread() -> None:
    sent: list[tuple[str, str, bool]] = []
    config = SlackPluginConfig(webhook_url=WEBHOOK, enabled_events=frozenset({"task.failed"}))

    def record(payload: dict[str, Any]) -> None:
        thread = threading.current_thread()
        sent.append((payload["text"], thread.name, thread.daemon))

    hook = SlackEventHook(config, sender=record)

    for qid in ("0", "1", "2"):
        hook.on_event(TaskFailedEvent(task_name="CheckT1", qid=qid))

    assert hook.flush(timeout=5)
    assert sent == [
        (f"Task failed: CheckT1: CheckT1 on {qid}", SENDER_THREAD_NAME, True) for qid in "012"
    ]
    assert hook.close(timeout=5)


def test_close_posts_queued_messages_then_stops_the_sender() -> None:
    sent: list[dict[str, Any]] = []
    hook = SlackEventHook(SlackPluginConfig(webhook_url=WEBHOOK), sender=sent.append)
    hook.on_event(FAILED)
    hook.on_event(FAILED)

    assert hook.close(timeout=5)
    assert len(sent) == 2
    assert hook._worker is not None
    assert not hook._worker.is_alive()

    hook.on_event(FAILED)

    assert hook.flush(timeout=0)
    assert len(sent) == 2
    assert hook.close(timeout=0)


def test_unconfigured_background_hook_starts_no_thread() -> None:
    hook = SlackEventHook()

    hook.on_event(FAILED)

    assert hook.flush(timeout=0)
    assert hook.close(timeout=0)


def test_close_times_out_while_a_post_is_stuck() -> None:
    release = threading.Event()

    def stuck(payload: dict[str, Any]) -> None:
        release.wait(5)

    hook = SlackEventHook(SlackPluginConfig(webhook_url=WEBHOOK), sender=stuck)
    hook.on_event(FAILED)

    assert not hook.flush(timeout=0.05)
    assert not hook.close(timeout=0.05)
    release.set()
    assert hook.flush(timeout=5)
    assert hook.close(timeout=5)


def test_background_failure_is_logged_not_raised(caplog: pytest.LogCaptureFixture) -> None:
    def fail(payload: dict[str, Any]) -> None:
        raise SlackDeliveryError("Slack webhook answered HTTP 500")

    hook = SlackEventHook(SlackPluginConfig(webhook_url=WEBHOOK), sender=fail)

    with caplog.at_level(logging.WARNING, logger="qdash_slack.hook"):
        hook.on_event(FAILED)
        assert hook.flush(timeout=5)

    assert [record.getMessage() for record in caplog.records] == [
        "Slack plugin could not post task.failed: Slack webhook answered HTTP 500"
    ]


def test_background_failure_log_omits_other_exception_text(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def fail(payload: dict[str, Any]) -> None:
        raise RuntimeError(f"could not reach {WEBHOOK}")

    hook = SlackEventHook(SlackPluginConfig(webhook_url=WEBHOOK), sender=fail)

    with caplog.at_level(logging.WARNING, logger="qdash_slack.hook"):
        hook.on_event(FAILED)
        assert hook.flush(timeout=5)

    assert [record.getMessage() for record in caplog.records] == [
        "Slack plugin could not post task.failed: RuntimeError"
    ]
    assert all(record.exc_info is None for record in caplog.records)
    assert "secret" not in caplog.text


def test_background_queue_drops_messages_beyond_its_bound(
    caplog: pytest.LogCaptureFixture,
) -> None:
    started = threading.Event()
    release = threading.Event()
    sent: list[dict[str, Any]] = []

    def blocked(payload: dict[str, Any]) -> None:
        started.set()
        release.wait(5)
        sent.append(payload)

    hook = SlackEventHook(SlackPluginConfig(webhook_url=WEBHOOK), sender=blocked)

    with caplog.at_level(logging.WARNING, logger="qdash_slack.hook"):
        hook.on_event(FAILED)
        assert started.wait(5)
        for _ in range(MAX_PENDING_MESSAGES + 1):
            hook.on_event(FAILED)
        release.set()
        assert hook.flush(timeout=5)

    assert len(sent) == MAX_PENDING_MESSAGES + 1
    assert [record.getMessage() for record in caplog.records] == [
        f"Dropping the Slack message for task.failed: {MAX_PENDING_MESSAGES} messages are "
        "already waiting"
    ]
    assert hook.close(timeout=5)


@pytest.mark.parametrize(
    "url",
    [
        "https://hooks.slack.com\uff0fservices\uff0fT\uff0fB\uff0fFAKE_SECRET",
        "https://hooks.slack.com:FAKE_SECRET/services/T/B/X",
    ],
)
def test_webhook_sender_hides_a_malformed_url(url: str, connection: type[FakeConnection]) -> None:
    with pytest.raises(SlackDeliveryError) as raised:
        post_to_webhook(url, {"text": "x", "blocks": []}, timeout=1.0)

    assert "FAKE_SECRET" not in str(raised.value)
    assert raised.value.__cause__ is None
    assert raised.value.__suppress_context__
    assert connection.instances == []


def test_close_is_idempotent() -> None:
    sent: list[dict[str, Any]] = []
    hook = SlackEventHook(SlackPluginConfig(webhook_url=WEBHOOK), sender=sent.append)

    hook.on_event(FAILED)

    assert hook.flush(1)
    assert hook.close(1)
    assert hook.close(1)
    assert hook.flush(0.05)
    assert len(sent) == 1


def test_concurrent_close_calls_all_return() -> None:
    hook = SlackEventHook(SlackPluginConfig(webhook_url=WEBHOOK), sender=lambda payload: None)
    hook.on_event(FAILED)
    results: list[bool] = []
    closers = [threading.Thread(target=lambda: results.append(hook.close(5))) for _ in range(4)]

    for closer in closers:
        closer.start()
    for closer in closers:
        closer.join(5)

    assert results == [True] * 4
    assert hook.flush(0.05)


def test_close_on_a_full_queue_never_hangs_a_concurrent_close() -> None:
    started = threading.Event()
    release = threading.Event()
    sent: list[dict[str, Any]] = []

    def blocked(payload: dict[str, Any]) -> None:
        started.set()
        release.wait(10)
        sent.append(payload)

    hook = SlackEventHook(SlackPluginConfig(webhook_url=WEBHOOK), sender=blocked)
    hook.on_event(FAILED)
    assert started.wait(5)
    for _ in range(MAX_PENDING_MESSAGES):
        hook.on_event(FAILED)
    worker = hook._worker
    assert worker is not None

    first: list[bool] = []
    second: list[bool] = []
    closer_a = threading.Thread(target=lambda: first.append(hook.close(0.1)))
    closer_b = threading.Thread(target=lambda: second.append(hook.close()), daemon=True)
    closer_a.start()
    closer_b.start()
    closer_a.join(5)

    assert first == [False]
    assert closer_b.is_alive()
    release.set()
    closer_b.join(10)
    worker.join(10)

    assert not closer_b.is_alive()
    assert second == [True]
    assert not worker.is_alive()
    assert len(sent) == MAX_PENDING_MESSAGES + 1
    assert hook.close(0)


def test_foreground_hook_ignores_events_after_close() -> None:
    sent: list[dict[str, Any]] = []
    hook = SlackEventHook(
        SlackPluginConfig(webhook_url=WEBHOOK), sender=sent.append, background=False
    )
    hook.on_event(FAILED)

    assert hook.close()
    hook.on_event(FAILED)

    assert len(sent) == 1


def test_a_sender_thread_that_fails_to_start_is_not_kept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[dict[str, Any]] = []
    hook = SlackEventHook(SlackPluginConfig(webhook_url=WEBHOOK), sender=sent.append)
    real_start = threading.Thread.start

    def refuse(self: threading.Thread) -> None:
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(threading.Thread, "start", refuse)
    with pytest.raises(RuntimeError, match="can't start new thread"):
        hook.on_event(FAILED)

    assert hook._worker is None
    assert hook.flush(timeout=0)
    monkeypatch.setattr(threading.Thread, "start", real_start)
    hook.on_event(FAILED)
    assert hook.close(timeout=5)
    assert len(sent) == 1
