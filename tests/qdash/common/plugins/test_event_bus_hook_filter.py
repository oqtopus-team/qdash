"""A process-wide filter decides which plugin hooks receive an event."""

from __future__ import annotations

import importlib
import sys
from typing import TYPE_CHECKING, Any

import pytest

from qdash.common.plugins import EventBus, clear_event_bus, emit_event, get_event_bus
from qdash.common.plugins import register_plugin as register
from qdash.plugin_sdk import (
    PLUGIN_SDK_API_VERSION,
    BeforeHookSpec,
    BeforeTaskEvent,
    ExporterSpec,
    HookSpec,
    PluginSpec,
    TaskCompletedEvent,
    TaskFailedEvent,
)

if TYPE_CHECKING:
    from tests.qdash.common.plugins.conftest import PluginEnv

_SOURCE = """
    from qdash.plugin_sdk import InterceptDecision

    RECEIVED = []

    def first(event):
        RECEIVED.append("first")

    def second(event):
        RECEIVED.append("second")

    def export(event):
        RECEIVED.append("export")

    def deny(event):
        return InterceptDecision(allow=False, reason="closed")
"""


@pytest.fixture
def module_name(plugin_env: PluginEnv) -> str:
    """Register a plugin with two hooks, an exporter, and a before-hook."""
    name = plugin_env.module("filtered", _SOURCE)
    register(
        PluginSpec(
            id="lab",
            name="Lab",
            version="1",
            sdk_api_version=PLUGIN_SDK_API_VERSION,
            hooks=(
                HookSpec(name="first", target=f"{name}:first"),
                HookSpec(name="second", target=f"{name}:second", events=("task.failed",)),
            ),
            exporters=(ExporterSpec(name="first", target=f"{name}:export"),),
            before_hooks=(BeforeHookSpec(name="first", target=f"{name}:deny"),),
        )
    )
    return name


def _received(module_name: str) -> list[str]:
    module: Any = importlib.import_module(module_name)
    return list(module.RECEIVED)


def test_the_filter_is_asked_about_each_subscribed_plugin_hook(module_name: str) -> None:
    asked: list[tuple[str, str, str]] = []

    def allow(plugin_id: str, hook_name: str, event_type: str) -> bool:
        asked.append((plugin_id, hook_name, event_type))
        return True

    get_event_bus().set_hook_filter(allow)

    assert emit_event(TaskCompletedEvent()).invoked == 2
    assert asked == [("lab", "first", "task.completed")]
    assert _received(module_name) == ["first", "export"]


def test_a_denied_hook_is_not_counted_and_the_others_still_run(module_name: str) -> None:
    in_process: list[object] = []
    get_event_bus().register_hook("first", in_process.append)
    get_event_bus().set_hook_filter(lambda _plugin, hook, _event: hook != "first")

    report = emit_event(TaskFailedEvent())

    assert (report.invoked, report.errors) == (3, ())
    assert _received(module_name) == ["second", "export"]
    assert len(in_process) == 1


def test_a_denied_hook_target_is_never_imported(plugin_env: PluginEnv) -> None:
    name = plugin_env.module("unwanted", "raise RuntimeError('imported')")
    register(
        PluginSpec(
            id="lab",
            name="Lab",
            version="1",
            sdk_api_version=PLUGIN_SDK_API_VERSION,
            hooks=(HookSpec(name="only", target=f"{name}:hook"),),
        )
    )
    get_event_bus().set_hook_filter(lambda *_: False)

    report = emit_event(TaskCompletedEvent())

    assert (report.invoked, report.errors) == (0, ())
    assert name not in sys.modules


def test_a_filter_does_not_reach_before_hooks(module_name: str) -> None:
    bus = get_event_bus()
    bus.set_hook_filter(lambda *_: False)

    assert bus.run_before_hooks(BeforeTaskEvent()).allow is False


def test_a_filter_that_raises_allows_the_delivery(
    module_name: str, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(plugin_id: str, hook_name: str, event_type: str) -> bool:
        raise RuntimeError("secret-in-message")

    get_event_bus().set_hook_filter(broken)

    report = emit_event(TaskCompletedEvent())

    assert (report.invoked, report.errors) == (2, ())
    assert _received(module_name) == ["first", "export"]
    assert "hook delivery filter failed" in caplog.text
    assert "RuntimeError" in caplog.text
    assert "secret-in-message" not in caplog.text


def test_clearing_the_filter_or_the_bus_delivers_again(module_name: str) -> None:
    bus = get_event_bus()
    bus.set_hook_filter(lambda *_: False)
    assert emit_event(TaskCompletedEvent()).invoked == 1

    bus.clear_hook_filter()
    assert emit_event(TaskCompletedEvent()).invoked == 2

    bus.set_hook_filter(lambda *_: False)
    clear_event_bus()
    assert emit_event(TaskCompletedEvent()).invoked == 2


def test_closing_the_bus_keeps_the_filter(module_name: str) -> None:
    bus = EventBus()
    bus.set_hook_filter(lambda *_: False)

    bus.close()

    assert bus.emit(TaskCompletedEvent()).invoked == 1
