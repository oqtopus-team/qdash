"""Lifecycle events QDash emits to plugin hooks.

A plugin subscribes with a ``HookContribution`` on its ``PluginSpec``: the hook's target is a
callable that takes one :class:`PluginEvent`, or an object with an ``on_event(event)``
method, and its ``events`` filter lists the ``event_type`` values it receives. QDash calls
hooks after the action they describe has happened, and a hook that raises is logged and
skipped, so a hook can observe QDash but never change or stop what it does.

Events are immutable and keyword-only. Fields that do not apply to an event are left at
their empty defaults.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import ClassVar, Protocol, TypeAlias, runtime_checkable

__all__ = [
    "EventHookHandler",
    "EventListener",
    "ExecutionCompletedEvent",
    "ExecutionStartedEvent",
    "ForumPostCreatedEvent",
    "ParametersUpdatedEvent",
    "PluginEvent",
    "TaskCompletedEvent",
    "TaskFailedEvent",
]


@dataclass(frozen=True, kw_only=True)
class PluginEvent:
    """Base of every lifecycle event.

    Attributes:
        event_type: The name hooks filter on, such as ``"task.completed"``.
        project_id: Project the event belongs to, when known.
        chip_id: Chip the event concerns, when known.
    """

    event_type: ClassVar[str] = ""

    project_id: str | None = None
    chip_id: str | None = None


@dataclass(frozen=True, kw_only=True)
class ExecutionStartedEvent(PluginEvent):
    """A calibration execution started."""

    event_type: ClassVar[str] = "execution.started"

    execution_id: str = ""
    username: str = ""
    backend: str = ""


@dataclass(frozen=True, kw_only=True)
class ExecutionCompletedEvent(PluginEvent):
    """A calibration execution finished with ``status``."""

    event_type: ClassVar[str] = "execution.completed"

    execution_id: str = ""
    username: str = ""
    backend: str = ""
    status: str = ""


@dataclass(frozen=True, kw_only=True)
class TaskCompletedEvent(PluginEvent):
    """A calibration task completed for one qubit or coupling."""

    event_type: ClassVar[str] = "task.completed"

    execution_id: str = ""
    task_name: str = ""
    qid: str = ""
    backend: str = ""
    status: str = ""


@dataclass(frozen=True, kw_only=True)
class TaskFailedEvent(PluginEvent):
    """A calibration task failed for one qubit or coupling with ``error``."""

    event_type: ClassVar[str] = "task.failed"

    execution_id: str = ""
    task_name: str = ""
    qid: str = ""
    backend: str = ""
    error: str = ""


@dataclass(frozen=True, kw_only=True)
class ParametersUpdatedEvent(PluginEvent):
    """Calibration parameters of one qubit or coupling were written outside a task run."""

    event_type: ClassVar[str] = "parameters.updated"

    qid: str = ""
    parameter_names: tuple[str, ...] = ()
    source: str = ""
    username: str = ""


@dataclass(frozen=True, kw_only=True)
class ForumPostCreatedEvent(PluginEvent):
    """A Forum thread or reply was created.

    Attributes:
        target: The qubit or coupling the post links to, when it links to one.
    """

    event_type: ClassVar[str] = "forum.post.created"

    post_id: str = ""
    title: str = ""
    content: str = ""
    author: str = ""
    category: str = ""
    target: str | None = None


@runtime_checkable
class EventListener(Protocol):
    """An object hook: QDash calls its ``on_event`` with each event it subscribes to."""

    def on_event(self, event: PluginEvent) -> None:
        """Handle ``event``."""
        ...


EventHookHandler: TypeAlias = Callable[[PluginEvent], None] | EventListener
"""A hook target: a callable taking one event, or an :class:`EventListener`."""
