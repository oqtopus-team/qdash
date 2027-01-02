"""QDash discovers the installed plugin and delivers events to its hook."""

import json
import logging
import subprocess
import sys
from dataclasses import dataclass
from typing import Any, ClassVar

import pytest
from qdash.common.plugins import EventBus, discover_plugins, get_plugin

import qdash_slack.hook as hook_module
from qdash.plugin_sdk import (
    PLUGIN_SDK_API_VERSION,
    PluginEvent,
    TaskCompletedEvent,
    TaskFailedEvent,
)
from qdash.plugin_sdk.compatibility import is_sdk_api_compatible
from qdash_slack.formatter import format_event_payload
from qdash_slack.plugin import PLUGIN, REQUIRED_SDK_API_VERSION

WEBHOOK = "https://hooks.slack.com/services/T000/B000/secret"
FAILED = TaskFailedEvent(task_name="CheckT1", qid="3", error="boom")


@pytest.fixture
def posted(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any], float]]:
    """Capture webhook posts instead of reaching Slack."""
    calls: list[tuple[str, dict[str, Any], float]] = []

    def post(url: str, payload: dict[str, Any], *, timeout: float) -> None:
        calls.append((url, payload, timeout))

    monkeypatch.setattr(hook_module, "post_to_webhook", post)
    return calls


@pytest.fixture
def built_hooks(monkeypatch: pytest.MonkeyPatch) -> list[hook_module.SlackEventHook]:
    """Record each hook the bus builds, so a test can wait for its background posts."""
    hooks: list[hook_module.SlackEventHook] = []

    class RecordedHook(hook_module.SlackEventHook):
        def __init__(self) -> None:
            super().__init__()
            hooks.append(self)

    monkeypatch.setattr(hook_module, "SlackEventHook", RecordedHook)
    return hooks


def _flush(hooks: list[hook_module.SlackEventHook]) -> None:
    assert all(hook.flush(timeout=5) for hook in hooks)


def _slack_hook_errors(bus: EventBus, event: Any) -> tuple[int, list[str]]:
    report = bus.emit(event)
    return report.invoked, [error.hook_name for error in report.errors]


def test_discovery_finds_the_installed_plugin() -> None:
    assert PLUGIN in discover_plugins()
    assert get_plugin("slack") == PLUGIN


def test_unconfigured_plugin_receives_events_and_does_nothing(
    posted: list[Any], built_hooks: list[hook_module.SlackEventHook]
) -> None:
    invoked, errors = _slack_hook_errors(EventBus(), FAILED)

    assert invoked >= 1
    assert errors == []
    assert len(built_hooks) == 1
    assert not built_hooks[0].config.is_enabled
    assert posted == []


def test_configured_plugin_posts_through_the_bus(
    monkeypatch: pytest.MonkeyPatch,
    posted: list[Any],
    built_hooks: list[hook_module.SlackEventHook],
) -> None:
    monkeypatch.setenv("QDASH_SLACK_WEBHOOK_URL", WEBHOOK)
    monkeypatch.setenv("QDASH_SLACK_TIMEOUT_SECONDS", "3")
    bus = EventBus()

    _, errors = _slack_hook_errors(bus, FAILED)
    _slack_hook_errors(bus, TaskCompletedEvent(task_name="CheckRabi", qid="1"))
    _flush(built_hooks)

    assert errors == []
    assert len(built_hooks) == 1
    assert posted == [(WEBHOOK, format_event_payload(FAILED), 3.0)]


def test_events_the_hook_does_not_subscribe_to_never_reach_it(
    monkeypatch: pytest.MonkeyPatch,
    posted: list[Any],
    built_hooks: list[hook_module.SlackEventHook],
) -> None:
    monkeypatch.setenv("QDASH_SLACK_WEBHOOK_URL", WEBHOOK)
    monkeypatch.setenv("QDASH_SLACK_EVENTS", "*")

    @dataclass(frozen=True, kw_only=True)
    class LabEvent(PluginEvent):
        event_type: ClassVar[str] = "lab.fridge_warmed"

    EventBus().emit(LabEvent(chip_id="64Q"))

    assert built_hooks == []
    assert posted == []


def test_a_failed_post_is_logged_and_does_not_fail_the_emitter(
    monkeypatch: pytest.MonkeyPatch,
    built_hooks: list[hook_module.SlackEventHook],
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setenv("QDASH_SLACK_WEBHOOK_URL", WEBHOOK)

    def fail(url: str, payload: dict[str, Any], *, timeout: float) -> None:
        raise hook_module.SlackDeliveryError("Slack webhook answered HTTP 500")

    monkeypatch.setattr(hook_module, "post_to_webhook", fail)

    with caplog.at_level(logging.WARNING, logger="qdash_slack.hook"):
        _, errors = _slack_hook_errors(EventBus(), FAILED)
        _flush(built_hooks)

    assert errors == []
    assert "Slack webhook answered HTTP 500" in caplog.text
    assert "secret" not in caplog.text


def test_a_malformed_setting_is_recorded_not_raised(
    monkeypatch: pytest.MonkeyPatch, posted: list[Any]
) -> None:
    monkeypatch.setenv("QDASH_SLACK_WEBHOOK_URL", "http://hooks.slack.com/x")

    _, errors = _slack_hook_errors(EventBus(), FAILED)

    assert errors == ["slack-events"]
    assert posted == []


def test_doctor_reports_the_plugin_healthy() -> None:
    completed = subprocess.run(
        [sys.executable, "-m", "qdash.common.plugins", "doctor", "--check-modules", "--json"],
        capture_output=True,
        text=True,
        check=False,
    )

    report = json.loads(completed.stdout)
    slack = [plugin for plugin in report["plugins"] if plugin["id"] == "slack"]
    assert slack == [
        {
            "id": "slack",
            "name": "QDash Slack Event Notifications",
            "origin": slack[0]["origin"],
            "version": "0.1.0",
            "required_sdk_api_version": REQUIRED_SDK_API_VERSION,
            "distribution_version": "0.1.0",
            "status": "enabled",
            "compatibility_status": "compatible",
            "backends": [],
            "tasks": [],
            "target_planners": [],
            "scheduling_policies": [],
            "hooks": ["slack-events"],
            "before_hooks": [],
            "routes": [],
            "agent_tools": [],
            "exporters": [],
            "knowledge": [],
            "topologies": [],
            "capabilities": {},
            "missing_dependencies": [],
            "warnings": [],
        }
    ]
    assert "qdash-slack" in slack[0]["origin"]
    assert is_sdk_api_compatible(REQUIRED_SDK_API_VERSION, current=PLUGIN_SDK_API_VERSION)
    assert [issue for issue in report["issues"] if "slack" in json.dumps(issue)] == []
