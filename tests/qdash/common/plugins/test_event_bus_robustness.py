"""Malformed before-hook decisions fail open, and a close never leaks a hook being built."""

from __future__ import annotations

import importlib
import threading
from typing import TYPE_CHECKING, Any

import pytest

from qdash.common.plugins import EventBus, register_plugin
from qdash.plugin_sdk import (
    PLUGIN_SDK_API_VERSION,
    BeforeExecutionEvent,
    BeforeHookSpec,
    HookSpec,
    InterceptDecision,
    PluginSpec,
    TaskCompletedEvent,
)

if TYPE_CHECKING:
    from tests.qdash.common.plugins.conftest import PluginEnv

HOOKS = """
import threading

BUILDING = threading.Event()
RELEASE = threading.Event()
RECEIVED = []
CLOSED = []


class SlowHook:
    def __init__(self):
        BUILDING.set()
        RELEASE.wait(5)

    def on_event(self, event):
        RECEIVED.append((id(self), event.event_type))

    def close(self, timeout=None):
        CLOSED.append((id(self), timeout))
"""


def _malformed(field: str, value: object) -> InterceptDecision:
    decision = InterceptDecision(allow=True, overrides={"shots": 1})
    # Bypasses the SDK's own validation, as a careless subclass or copy could.
    object.__setattr__(decision, field, value)
    return decision


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("allow", "no"),
        ("reason", 42),
        ("overrides", ["shots"]),
        ("overrides", {1: "one"}),
    ],
)
def test_a_malformed_decision_fails_open_and_merges_nothing(
    field: str, value: object, caplog: pytest.LogCaptureFixture
) -> None:
    bus = EventBus()
    bus.register_before_hook("first", lambda _: InterceptDecision(overrides={"repeat": 2}))
    bus.register_before_hook("malformed", lambda _: _malformed(field, value))

    decision = bus.run_before_hooks(BeforeExecutionEvent())

    assert decision == InterceptDecision(allow=True, overrides={"repeat": 2})
    assert "malformed InterceptDecision" in caplog.text


def test_a_plugin_decision_that_fails_to_construct_fails_open(
    plugin_env: PluginEnv,
) -> None:
    module = plugin_env.module(
        "gates",
        """
        from qdash.plugin_sdk import InterceptDecision


        def bad_gate(event):
            return InterceptDecision(allow="no")
        """,
    )
    register_plugin(
        PluginSpec(
            id="my-lab",
            name="my-lab",
            version="1.0.0",
            sdk_api_version=PLUGIN_SDK_API_VERSION,
            before_hooks=(BeforeHookSpec(name="gate", target=f"{module}:bad_gate"),),
        )
    )

    assert EventBus().run_before_hooks(BeforeExecutionEvent()) == InterceptDecision()


def test_a_hook_built_while_the_bus_closes_is_closed_after_its_event(
    plugin_env: PluginEnv,
) -> None:
    hooks: Any = importlib.import_module(plugin_env.module("slow", HOOKS))
    register_plugin(
        PluginSpec(
            id="my-lab",
            name="my-lab",
            version="1.0.0",
            sdk_api_version=PLUGIN_SDK_API_VERSION,
            hooks=(HookSpec(name="slow", target=f"{hooks.__name__}:SlowHook"),),
        )
    )
    bus = EventBus()
    emitter = threading.Thread(target=bus.emit, args=(TaskCompletedEvent(),))

    emitter.start()
    assert hooks.BUILDING.wait(5)
    bus.close(timeout=0.5)
    hooks.RELEASE.set()
    emitter.join(5)

    [(built, event_type)] = hooks.RECEIVED
    assert event_type == "task.completed"
    assert [(built, 0.5)] == hooks.CLOSED
    # It was never cached, so the next event builds a fresh hook that a later close reaches.
    bus.emit(TaskCompletedEvent())
    bus.close(timeout=1.0)
    assert len(hooks.RECEIVED) == 2
    assert [timeout for _, timeout in hooks.CLOSED] == [0.5, 1.0]
