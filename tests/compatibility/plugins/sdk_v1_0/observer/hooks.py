"""Hook, before-hook, and exporter targets of the frozen observer plugin.

FROZEN FIXTURE for ``qdash-plugin-sdk`` API 1.0.0; never rewrite it to fit a core change.
Every target records what it receives in :data:`RECEIVED` so tests can inspect delivery.
"""

from __future__ import annotations

from typing import Final

from qdash.plugin_sdk import BeforeEvent, BeforeTaskEvent, InterceptDecision, PluginEvent

RECEIVED: Final[list[tuple[str, str]]] = []
"""``(target, event_type)`` for every event delivered, and ``(target, "close")`` on close."""

BLOCKED_TASK: Final = "ForbiddenFrozenTask"


class FrozenRecorder:
    """An ``EventListener`` that also implements ``ClosableHook``."""

    def on_event(self, event: PluginEvent) -> None:
        RECEIVED.append(("recorder", event.event_type))

    def close(self) -> None:
        RECEIVED.append(("recorder", "close"))


class FrozenExporter:
    """An exporter that receives every event, including types newer than SDK 1.0.0."""

    def on_event(self, event: PluginEvent) -> None:
        RECEIVED.append(("exporter", event.event_type))

    def close(self) -> None:
        RECEIVED.append(("exporter", "close"))


def gate(event: BeforeEvent) -> InterceptDecision:
    """Stop :data:`BLOCKED_TASK` and ask every other task to run with fewer shots."""
    RECEIVED.append(("gate", event.event_type))
    if isinstance(event, BeforeTaskEvent) and event.task_name == BLOCKED_TASK:
        return InterceptDecision(allow=False, reason=f"{BLOCKED_TASK} is frozen")
    return InterceptDecision(allow=True, overrides={"run": {"shots": 64}})
