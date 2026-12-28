"""Posting events through the webhook, the bot API, or an injected sender."""

import json
import logging
import sys
import threading
import types
from collections.abc import Iterator
from datetime import UTC, datetime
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

WEBHOOK = "https://hooks.slack.com:8443/services/T000/B000/secret?x=1"
FAILED = TaskFailedEvent(task_name="CheckT1", qid="3", error="boom")


class FakeResponse:
    def __init__(self, status: int, headers: dict[str, str] | None = None) -> None:
        self.status = status
        self.headers = headers or {}

    def getheader(self, name: str) -> str | None:
        return self.headers.get(name)

    def read(self) -> bytes:
        return b"ok"


class FakeConnection:
    instances: ClassVar[list["FakeConnection"]] = []
    status = 200
    headers: ClassVar[dict[str, str]] = {}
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
        return FakeResponse(FakeConnection.status, FakeConnection.headers)

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def connection(monkeypatch: pytest.MonkeyPatch) -> type[FakeConnection]:
    monkeypatch.setattr(FakeConnection, "instances", [])
    monkeypatch.setattr(FakeConnection, "status", 200)
    monkeypatch.setattr(FakeConnection, "error", None)
    monkeypatch.setattr(FakeConnection, "headers", {})
    monkeypatch.setattr(hook_module, "HTTPSConnection", FakeConnection)
    return FakeConnection


class FakeSlackResponse(dict[str, str]):
    """The body, status, and headers of a Slack API response, like ``SlackResponse``."""

    def __init__(
        self, body: dict[str, str], status_code: int = 200, headers: dict[str, str] | None = None
    ) -> None:
        super().__init__(body)
        self.status_code = status_code
        self.headers = headers or {}


class FakeApiError(Exception):
    def __init__(self, response: FakeSlackResponse) -> None:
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
            raise FakeApiError(FakeSlackResponse({"error": "channel_not_found"}, 404))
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
    created: list[hook_module.SlackEventHook] = []
    original = hook_module.SlackEventHook.__init__

    def init(self: hook_module.SlackEventHook, *args: Any, **kwargs: Any) -> None:
        original(self, *args, **kwargs)
        created.append(self)

    monkeypatch.setattr(hook_module.SlackEventHook, "__init__", init)
    yield
    for hook in created:
        hook.close(timeout=5)


def test_unconfigured_hook_does_nothing(connection: type[FakeConnection]) -> None:
    sent: list[dict[str, Any]] = []
    hook = hook_module.SlackEventHook(sender=sent.append)

    hook.on_event(FAILED)

    assert hook.config == SlackPluginConfig()
    assert sent == []
    assert connection.instances == []


def test_hook_built_without_arguments_reads_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("QDASH_SLACK_WEBHOOK_URL", WEBHOOK)
    monkeypatch.setenv("QDASH_SLACK_EVENTS", "task.completed")

    hook = hook_module.SlackEventHook()

    assert hook.config.webhook_url == WEBHOOK
    assert hook.config.enabled_events == {"task.completed"}


def test_hook_built_from_a_malformed_environment_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QDASH_SLACK_WEBHOOK_URL", "http://hooks.slack.com/x")

    with pytest.raises(ValueError, match="https://"):
        hook_module.SlackEventHook()


def test_events_filter_selects_what_is_sent() -> None:
    sent: list[dict[str, Any]] = []
    config = SlackPluginConfig(webhook_url=WEBHOOK)
    hook = hook_module.SlackEventHook(config, sender=sent.append, background=False)

    hook.on_event(TaskCompletedEvent(task_name="CheckRabi", qid="1"))
    hook.on_event(FAILED)
    hook.on_event(ParametersUpdatedEvent(qid="1", parameter_names=("t1",)))

    assert [payload["text"] for payload in sent] == [
        "Task failed: CheckT1: CheckT1 on 3",
        "Parameters updated: 1: t1",
    ]


def test_the_hook_posts_task_errors_only_when_configured() -> None:
    secret = TaskFailedEvent(
        task_name="CheckT1", qid="3", error="https://lab:hunter2-pw@instrument.example token=xoxb-9"
    )
    default: list[dict[str, Any]] = []
    opted_in: list[dict[str, Any]] = []
    hook_module.SlackEventHook(
        SlackPluginConfig(webhook_url=WEBHOOK), sender=default.append, background=False
    ).on_event(secret)
    hook_module.SlackEventHook(
        SlackPluginConfig(webhook_url=WEBHOOK, include_error_details=True),
        sender=opted_in.append,
        background=False,
    ).on_event(secret)

    assert "hunter2-pw" not in json.dumps(default)
    assert "xoxb-9" not in json.dumps(default)
    assert "hunter2-pw" in json.dumps(opted_in)


def test_an_explicit_empty_event_list_posts_nothing() -> None:
    sent: list[dict[str, Any]] = []
    config = SlackPluginConfig.from_plugin_config(
        {"events": []}, {"QDASH_SLACK_WEBHOOK_URL": WEBHOOK, "QDASH_SLACK_EVENTS": "*"}
    )
    hook = hook_module.SlackEventHook(config, sender=sent.append, background=False)

    hook.on_event(FAILED)
    hook.on_event(ParametersUpdatedEvent(qid="1", parameter_names=("t1",)))
    hook.on_event(AgentInterventionEvent(session_id="s1", action="opened"))

    assert config.enabled_events == frozenset()
    assert sent == []


def test_webhook_posts_json_over_https(connection: type[FakeConnection]) -> None:
    config = SlackPluginConfig(webhook_url=WEBHOOK, timeout_seconds=2.0)
    hook_module.SlackEventHook(config, background=False).on_event(FAILED)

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

    with pytest.raises(hook_module.SlackDeliveryError, match="HTTP 404") as raised:
        hook_module.SlackEventHook(
            SlackPluginConfig(webhook_url=WEBHOOK), background=False
        ).on_event(FAILED)

    assert "secret" not in str(raised.value)
    assert connection.instances[0].closed


def test_webhook_network_error_raises_without_the_url(connection: type[FakeConnection]) -> None:
    connection.error = TimeoutError(f"timed out reaching {WEBHOOK}")

    with pytest.raises(hook_module.SlackDeliveryError, match="TimeoutError") as raised:
        hook_module.SlackEventHook(
            SlackPluginConfig(webhook_url=WEBHOOK), background=False
        ).on_event(FAILED)

    assert "secret" not in str(raised.value)
    assert raised.value.__cause__ is None
    assert raised.value.__suppress_context__


@pytest.mark.parametrize("url", ["http://hooks.slack.com/x", "file:///etc/passwd"])
def test_webhook_sender_refuses_other_schemes(url: str, connection: type[FakeConnection]) -> None:
    with pytest.raises(hook_module.SlackDeliveryError, match="https://"):
        hook_module.post_to_webhook(url, {"text": "x", "blocks": []}, timeout=1.0)

    assert connection.instances == []


def test_bot_posts_with_chat_post_message(
    slack_sdk: type[FakeWebClient], connection: type[FakeConnection]
) -> None:
    config = SlackPluginConfig(bot_token="xoxb-1", channel_id="C1", timeout_seconds=2.6)

    hook_module.SlackEventHook(config, background=False).on_event(FAILED)

    (client,) = slack_sdk.instances
    assert (client.token, client.timeout) == ("xoxb-1", 3)
    payload = format_event_payload(FAILED)
    assert client.posts == [{"channel": "C1", "text": payload["text"], "blocks": payload["blocks"]}]
    assert connection.instances == []


def test_bot_posts_agent_events_to_the_agent_channel(slack_sdk: type[FakeWebClient]) -> None:
    config = SlackPluginConfig(bot_token="xoxb-1", channel_id="C1", agent_channel_id="C-agent")
    hook = hook_module.SlackEventHook(config, background=False)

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

    hook_module.SlackEventHook(config, background=False).on_event(FAILED)

    assert len(connection.instances) == 1
    assert slack_sdk.instances == []


def test_bot_api_error_raises_delivery_error(slack_sdk: type[FakeWebClient]) -> None:
    slack_sdk.fail = True
    config = SlackPluginConfig(bot_token="xoxb-secret", channel_id="C1")

    with pytest.raises(hook_module.SlackDeliveryError, match="channel_not_found") as raised:
        hook_module.SlackEventHook(config, background=False).on_event(FAILED)

    assert "xoxb-secret" not in str(raised.value)


def test_bot_without_slack_sdk_explains_the_extra(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "slack_sdk", None)
    config = SlackPluginConfig(bot_token="xoxb-1", channel_id="C1")

    with pytest.raises(hook_module.SlackDeliveryError, match=r"qdash-slack\[bot\]"):
        hook_module.SlackEventHook(config, background=False).on_event(FAILED)


def test_background_hook_posts_in_order_from_a_daemon_thread() -> None:
    sent: list[tuple[str, str, bool]] = []
    config = SlackPluginConfig(webhook_url=WEBHOOK, enabled_events=frozenset({"task.failed"}))

    def record(payload: dict[str, Any]) -> None:
        thread = threading.current_thread()
        sent.append((payload["text"], thread.name, thread.daemon))

    hook = hook_module.SlackEventHook(config, sender=record)

    for qid in ("0", "1", "2"):
        hook.on_event(TaskFailedEvent(task_name="CheckT1", qid=qid))

    assert hook.flush(timeout=5)
    assert sent == [
        (f"Task failed: CheckT1: CheckT1 on {qid}", hook_module.SENDER_THREAD_NAME, True)
        for qid in "012"
    ]
    closed = hook.close(timeout=5)
    assert closed


def test_close_posts_queued_messages_then_stops_the_sender() -> None:
    sent: list[dict[str, Any]] = []
    hook = hook_module.SlackEventHook(SlackPluginConfig(webhook_url=WEBHOOK), sender=sent.append)
    hook.on_event(FAILED)
    hook.on_event(FAILED)

    closed = hook.close(timeout=5)
    assert closed
    assert len(sent) == 2
    assert hook._worker is not None
    assert not hook._worker.is_alive()

    hook.on_event(FAILED)

    assert hook.flush(timeout=0)
    assert len(sent) == 2
    closed = hook.close(timeout=0)
    assert closed


def test_unconfigured_background_hook_starts_no_thread() -> None:
    hook = hook_module.SlackEventHook()

    hook.on_event(FAILED)

    assert hook.flush(timeout=0)
    closed = hook.close(timeout=0)
    assert closed


def test_close_times_out_while_a_post_is_stuck() -> None:
    release = threading.Event()

    def stuck(payload: dict[str, Any]) -> None:
        release.wait(5)

    hook = hook_module.SlackEventHook(SlackPluginConfig(webhook_url=WEBHOOK), sender=stuck)
    hook.on_event(FAILED)

    assert not hook.flush(timeout=0.05)
    closed_while_stuck = hook.close(timeout=0.05)
    assert not closed_while_stuck
    release.set()
    assert hook.flush(timeout=5)
    closed = hook.close(timeout=5)
    assert closed


def test_background_failure_is_logged_not_raised(caplog: pytest.LogCaptureFixture) -> None:
    def fail(payload: dict[str, Any]) -> None:
        raise hook_module.SlackDeliveryError("Slack webhook answered HTTP 500")

    hook = hook_module.SlackEventHook(SlackPluginConfig(webhook_url=WEBHOOK), sender=fail)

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

    hook = hook_module.SlackEventHook(SlackPluginConfig(webhook_url=WEBHOOK), sender=fail)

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

    hook = hook_module.SlackEventHook(SlackPluginConfig(webhook_url=WEBHOOK), sender=blocked)

    with caplog.at_level(logging.WARNING, logger="qdash_slack.hook"):
        hook.on_event(FAILED)
        assert started.wait(5)
        for _ in range(hook_module.MAX_PENDING_MESSAGES + 1):
            hook.on_event(FAILED)
        release.set()
        assert hook.flush(timeout=5)

    assert len(sent) == hook_module.MAX_PENDING_MESSAGES + 1
    assert [record.getMessage() for record in caplog.records] == [
        (
            f"Dropping the Slack message for task.failed: {hook_module.MAX_PENDING_MESSAGES} messages are "
            "already waiting"
        )
    ]
    closed = hook.close(timeout=5)
    assert closed


@pytest.mark.parametrize(
    "url",
    [
        "https://hooks.slack.com\uff0fservices\uff0fT\uff0fB\uff0fFAKE_SECRET",
        "https://hooks.slack.com:FAKE_SECRET/services/T/B/X",
    ],
)
def test_webhook_sender_hides_a_malformed_url(url: str, connection: type[FakeConnection]) -> None:
    with pytest.raises(hook_module.SlackDeliveryError) as raised:
        hook_module.post_to_webhook(url, {"text": "x", "blocks": []}, timeout=1.0)

    assert "FAKE_SECRET" not in str(raised.value)
    assert raised.value.__cause__ is None
    assert raised.value.__suppress_context__
    assert connection.instances == []


def test_close_is_idempotent() -> None:
    sent: list[dict[str, Any]] = []
    hook = hook_module.SlackEventHook(SlackPluginConfig(webhook_url=WEBHOOK), sender=sent.append)

    hook.on_event(FAILED)

    assert hook.flush(1)
    first_close = hook.close(1)
    second_close = hook.close(1)
    assert first_close
    assert second_close
    assert hook.flush(0.05)
    assert len(sent) == 1


def test_concurrent_close_calls_all_return() -> None:
    hook = hook_module.SlackEventHook(
        SlackPluginConfig(webhook_url=WEBHOOK), sender=lambda payload: None
    )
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

    hook = hook_module.SlackEventHook(SlackPluginConfig(webhook_url=WEBHOOK), sender=blocked)
    hook.on_event(FAILED)
    assert started.wait(5)
    for _ in range(hook_module.MAX_PENDING_MESSAGES):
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
    assert len(sent) == hook_module.MAX_PENDING_MESSAGES + 1
    closed = hook.close(0)
    assert closed


def test_foreground_hook_ignores_events_after_close() -> None:
    sent: list[dict[str, Any]] = []
    hook = hook_module.SlackEventHook(
        SlackPluginConfig(webhook_url=WEBHOOK), sender=sent.append, background=False
    )
    hook.on_event(FAILED)

    closed = hook.close()
    assert closed
    hook.on_event(FAILED)

    assert len(sent) == 1


def test_a_sender_thread_that_fails_to_start_is_not_kept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[dict[str, Any]] = []
    hook = hook_module.SlackEventHook(SlackPluginConfig(webhook_url=WEBHOOK), sender=sent.append)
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
    closed = hook.close(timeout=5)
    assert closed
    assert len(sent) == 1


def _retrying_hook(
    sender: Any, *, max_retries: int = 2, retry_base_delay: float = 0.0
) -> hook_module.SlackEventHook:
    return hook_module.SlackEventHook(
        SlackPluginConfig(webhook_url=WEBHOOK),
        sender=sender,
        max_retries=max_retries,
        retry_base_delay=retry_base_delay,
    )


def test_a_transient_failure_is_retried_until_it_posts() -> None:
    attempts: list[int] = []

    def flaky(payload: dict[str, Any]) -> None:
        attempts.append(1)
        if len(attempts) < 3:
            raise hook_module.SlackDeliveryError("Slack webhook answered HTTP 503", retryable=True)

    hook = _retrying_hook(flaky)
    hook.on_event(FAILED)

    assert hook.flush(timeout=5)
    assert len(attempts) == 3


def test_retries_are_bounded(caplog: pytest.LogCaptureFixture) -> None:
    attempts: list[int] = []

    def down(payload: dict[str, Any]) -> None:
        attempts.append(1)
        raise hook_module.SlackDeliveryError("Slack webhook answered HTTP 500", retryable=True)

    hook = _retrying_hook(down, max_retries=2)
    with caplog.at_level(logging.WARNING, logger="qdash_slack.hook"):
        hook.on_event(FAILED)
        assert hook.flush(timeout=5)

    assert len(attempts) == 3
    assert "could not post task.failed" in caplog.text


def test_a_permanent_failure_is_not_retried() -> None:
    attempts: list[int] = []

    def rejected(payload: dict[str, Any]) -> None:
        attempts.append(1)
        raise hook_module.SlackDeliveryError("Slack webhook answered HTTP 403")

    hook = _retrying_hook(rejected)
    hook.on_event(FAILED)

    assert hook.flush(timeout=5)
    assert attempts == [1]


def test_backoff_doubles_and_honors_retry_after(monkeypatch: pytest.MonkeyPatch) -> None:
    waits: list[float | None] = []
    errors = iter(
        [
            hook_module.SlackDeliveryError("HTTP 500", retryable=True),
            hook_module.SlackDeliveryError("HTTP 429", retryable=True, retry_after=7.0),
            hook_module.SlackDeliveryError("HTTP 429", retryable=True, retry_after=999.0),
        ]
    )

    def failing(payload: dict[str, Any]) -> None:
        error = next(errors, None)
        if error is not None:
            raise error

    hook = hook_module.SlackEventHook(
        SlackPluginConfig(webhook_url=WEBHOOK),
        sender=failing,
        background=True,
        max_retries=3,
        retry_base_delay=1.0,
    )

    def no_sleep(delay: float) -> bool:
        waits.append(delay)
        return False

    monkeypatch.setattr(hook, "_wait_before_retry", no_sleep)
    hook.on_event(FAILED)

    assert hook.flush(timeout=5)
    # 1s, then max(2s, Retry-After 7s), then 4s raised to the full Retry-After Slack sent.
    assert waits == [1.0, 7.0, 999.0]


def test_generated_backoff_is_capped(monkeypatch: pytest.MonkeyPatch) -> None:
    waits: list[float] = []

    def down(payload: dict[str, Any]) -> None:
        raise hook_module.SlackDeliveryError("HTTP 503", retryable=True)

    hook = hook_module.SlackEventHook(
        SlackPluginConfig(webhook_url=WEBHOOK),
        sender=down,
        background=True,
        max_retries=2,
        retry_base_delay=20.0,
    )

    def no_sleep(delay: float) -> bool:
        waits.append(delay)
        return False

    monkeypatch.setattr(hook, "_wait_before_retry", no_sleep)
    hook.on_event(FAILED)

    assert hook.flush(timeout=5)
    assert waits == [20.0, hook_module.MAX_RETRY_DELAY_SECONDS]


def test_closing_cuts_a_long_retry_after_short() -> None:
    attempts: list[int] = []

    def rate_limited(payload: dict[str, Any]) -> None:
        attempts.append(1)
        raise hook_module.SlackDeliveryError("HTTP 429", retryable=True, retry_after=120.0)

    hook = _retrying_hook(rate_limited, retry_base_delay=0.01)
    hook.on_event(FAILED)
    assert not hook.flush(timeout=0.1)

    closed = hook.close(timeout=2)
    assert closed
    assert attempts == [1]


def test_closing_interrupts_a_backoff_and_gives_up_the_message() -> None:
    attempts: list[int] = []

    def down(payload: dict[str, Any]) -> None:
        attempts.append(1)
        raise hook_module.SlackDeliveryError("HTTP 503", retryable=True)

    hook = _retrying_hook(down, retry_base_delay=60.0)
    hook.on_event(FAILED)
    assert not hook.flush(timeout=0.1)

    closed = hook.close(timeout=2)
    assert closed
    assert attempts == [1]


def test_webhook_marks_rate_limits_and_server_errors_retryable(
    connection: type[FakeConnection],
) -> None:
    connection.status = 429
    connection.headers = {"Retry-After": "12"}
    with pytest.raises(hook_module.SlackDeliveryError) as rate_limited:
        hook_module.post_to_webhook(WEBHOOK, {"text": "x"}, timeout=1)
    assert rate_limited.value.retryable
    assert rate_limited.value.retry_after == 12.0

    connection.status = 404
    connection.headers = {}
    with pytest.raises(hook_module.SlackDeliveryError) as missing:
        hook_module.post_to_webhook(WEBHOOK, {"text": "x"}, timeout=1)
    assert not missing.value.retryable

    connection.error = OSError("network down")
    with pytest.raises(hook_module.SlackDeliveryError) as offline:
        hook_module.post_to_webhook(WEBHOOK, {"text": "x"}, timeout=1)
    assert offline.value.retryable


def test_bot_rate_limit_is_retryable(
    slack_sdk: type[FakeWebClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    def rate_limited(self: FakeWebClient, **kwargs: Any) -> None:
        raise FakeApiError(FakeSlackResponse({"error": "ratelimited"}, 429, {"Retry-After": "3"}))

    monkeypatch.setattr(FakeWebClient, "_post", rate_limited)
    config = SlackPluginConfig(bot_token="xoxb-secret", channel_id="C1")

    with pytest.raises(hook_module.SlackDeliveryError) as raised:
        hook_module.SlackEventHook(config, background=False).on_event(FAILED)

    assert raised.value.retryable
    assert raised.value.retry_after == 3.0


def test_bot_server_error_reads_a_lowercase_retry_after(
    slack_sdk: type[FakeWebClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    def unavailable(self: FakeWebClient, **kwargs: Any) -> None:
        raise FakeApiError(FakeSlackResponse({"error": "unavailable"}, 503, {"retry-after": "4"}))

    monkeypatch.setattr(FakeWebClient, "_post", unavailable)
    config = SlackPluginConfig(bot_token="xoxb-secret", channel_id="C1")

    with pytest.raises(hook_module.SlackDeliveryError) as raised:
        hook_module.SlackEventHook(config, background=False).on_event(FAILED)

    assert raised.value.retryable
    assert raised.value.retry_after == 4.0


def _blocked_hook() -> tuple[hook_module.SlackEventHook, list[str], threading.Event]:
    """A hook whose sender is stuck on its first message, so later ones stay queued."""
    release = threading.Event()
    sent: list[str] = []

    def stuck(payload: dict[str, Any]) -> None:
        release.wait(5)
        sent.append(payload["text"])

    hook = hook_module.SlackEventHook(SlackPluginConfig(webhook_url=WEBHOOK), sender=stuck)
    hook.on_event(FAILED)
    for _ in range(100):
        with hook._cond:
            if hook._in_flight:
                break
        release.wait(0.01)
    return hook, sent, release


INTERVENTION = AgentInterventionEvent(
    project_id="p", session_id="s", intervention_id="i", action="pause"
)


def test_a_full_queue_makes_room_for_an_intervention_alert(
    caplog: pytest.LogCaptureFixture,
) -> None:
    hook, _sent, release = _blocked_hook()
    for _ in range(hook_module.MAX_PENDING_MESSAGES):
        hook.on_event(FAILED)

    with caplog.at_level(logging.WARNING, logger="qdash_slack.hook"):
        hook.on_event(INTERVENTION)
        hook.on_event(FAILED)

    queued = [event_type for event_type, _payload in hook._queue]
    assert len(queued) == hook_module.MAX_PENDING_MESSAGES
    assert queued[-1] == "agent.intervention"
    assert queued.count("task.failed") == hook_module.MAX_PENDING_MESSAGES - 1
    assert "to make room for agent.intervention" in caplog.text
    assert "Dropping the Slack message for task.failed" in caplog.text
    release.set()


def test_an_intervention_alert_is_dropped_only_when_all_queued_are_alerts() -> None:
    hook, _sent, release = _blocked_hook()
    for _ in range(hook_module.MAX_PENDING_MESSAGES):
        hook.on_event(INTERVENTION)

    hook.on_event(INTERVENTION)

    assert len(hook._queue) == hook_module.MAX_PENDING_MESSAGES
    release.set()


def test_close_timeout_warns_about_unsent_messages(caplog: pytest.LogCaptureFixture) -> None:
    hook, _sent, release = _blocked_hook()
    hook.on_event(FAILED)
    hook.on_event(FAILED)

    with caplog.at_level(logging.WARNING, logger="qdash_slack.hook"):
        closed = hook.close(timeout=0.05)
        assert not closed

    assert "closed with 3 message(s) not yet posted" in caplog.text
    release.set()


_NOW = datetime(2026, 12, 11, 12, 0, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("Fri, 11 Dec 2026 12:00:12 GMT", 12.0),
        ("Fri, 11 Dec 2026 13:00:00 GMT", 3600.0),
        ("Fri, 11 Dec 2026 11:59:00 GMT", 0.0),
        ("Fri, 11 Dec 2026 12:00:05 -0000", 5.0),
        ("12", 12.0),
        ("120", 120.0),
        ("-1", None),
        ("nan", None),
        ("inf", None),
        ("soon", None),
        (None, None),
    ],
)
def test_retry_after_accepts_seconds_or_an_http_date(
    header: str | None, expected: float | None
) -> None:
    assert hook_module._parse_retry_after(header, now=lambda: _NOW) == expected
