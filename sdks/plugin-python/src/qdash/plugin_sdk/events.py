"""Lifecycle events QDash emits to plugin hooks, and the before-hook contract.

A plugin subscribes with a ``HookSpec`` on its ``PluginSpec``: the hook's target is a
callable that takes one :class:`PluginEvent`, or an object with an ``on_event(event)``
method, and its ``events`` filter lists the ``event_type`` values it receives. QDash calls
these hooks after the action they describe has happened, and a hook that raises is logged
and skipped, so an after-hook can observe QDash but never change or stop what it does.

A ``BeforeHookSpec`` subscribes to a :class:`BeforeEvent` instead, which QDash emits before
it starts an execution or a task. The hook returns an :class:`InterceptDecision`; the first
decision with ``allow=False`` stops the action. A before-hook that raises is logged and
treated as allowing the action.

A hook object may also define ``close(timeout=None)`` (:class:`ClosableHook`); QDash calls
it when the API or a worker shuts down, so the hook can flush queued work.

Events are immutable and keyword-only. Fields that do not apply to an event are left at
their empty defaults.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, ClassVar, Protocol, TypeAlias, runtime_checkable

__all__ = [
    "AgentInterventionEvent",
    "BeforeEvent",
    "BeforeExecutionEvent",
    "BeforeHookHandler",
    "BeforeHookListener",
    "BeforeTaskEvent",
    "ClosableHook",
    "EventHookHandler",
    "EventListener",
    "ExecutionCompletedEvent",
    "ExecutionStartedEvent",
    "ForumPostCreatedEvent",
    "ForumReplyCreatedEvent",
    "ForumStatusChangedEvent",
    "InterceptDecision",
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
    """A Forum thread was created.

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


@dataclass(frozen=True, kw_only=True)
class ForumReplyCreatedEvent(PluginEvent):
    """A reply was posted to the Forum thread ``thread_id``.

    Attributes:
        title: The thread's title.
        category: The thread's category.
        target: The qubit or coupling the reply links to, when it links to one.
    """

    event_type: ClassVar[str] = "forum.reply.created"

    post_id: str = ""
    thread_id: str = ""
    title: str = ""
    content: str = ""
    author: str = ""
    category: str = ""
    target: str | None = None


@dataclass(frozen=True, kw_only=True)
class ForumStatusChangedEvent(PluginEvent):
    """The status of the Forum thread ``post_id`` changed to ``status``."""

    event_type: ClassVar[str] = "forum.status.changed"

    post_id: str = ""
    title: str = ""
    status: str = ""
    username: str = ""


@dataclass(frozen=True, kw_only=True)
class AgentInterventionEvent(PluginEvent):
    """An agent session asked a human to intervene, or a human answered.

    Attributes:
        action: ``"opened"`` for a new intervention, or the human's decision, such as
            ``"resume"`` or ``"stop"``.
        status: The intervention's status after ``action``.
        reason: Why the agent asked, such as ``"agent_request"``.
        actor: The user who opened or answered the intervention.
    """

    event_type: ClassVar[str] = "agent.intervention"

    intervention_id: str = ""
    session_id: str = ""
    action: str = ""
    status: str = ""
    reason: str = ""
    summary: str = ""
    task_name: str | None = None
    qids: tuple[str, ...] = ()
    actor: str = ""


@dataclass(frozen=True, kw_only=True)
class BeforeEvent(PluginEvent):
    """Base of the events before-hooks receive before QDash starts an action."""


@dataclass(frozen=True, kw_only=True)
class BeforeExecutionEvent(BeforeEvent):
    """A calibration execution is about to start.

    Attributes:
        name: The execution's name, such as the flow name.
        qids: The qubits and couplings the execution calibrates, when known.
    """

    event_type: ClassVar[str] = "execution.before_start"

    execution_id: str = ""
    username: str = ""
    backend: str = ""
    name: str = ""
    qids: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True)
class BeforeTaskEvent(BeforeEvent):
    """A calibration task is about to run for one qubit or coupling."""

    event_type: ClassVar[str] = "task.before_run"

    execution_id: str = ""
    task_name: str = ""
    qid: str = ""
    backend: str = ""


@dataclass(frozen=True)
class InterceptDecision:
    """What a before-hook decides about the action its event announces.

    Attributes:
        allow: Whether the action may proceed.
        reason: Why the action was stopped; shown to users and recorded on the execution.
        overrides: Values the hook asks the action to use, keyed by name. QDash merges the
            overrides of every hook that allowed the action, later hooks winning on a shared
            key, and the emitter decides which keys it honors. Any mapping is accepted and
            copied into a ``dict``, so later changes to the caller's mapping do not reach it.

    Raises:
        TypeError: ``allow`` is not a ``bool``, ``reason`` is not a ``str``, or ``overrides``
            is not a mapping with ``str`` keys.
    """

    allow: bool = True
    reason: str = ""
    overrides: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.allow, bool):
            msg = f"InterceptDecision allow must be a bool, not {type(self.allow).__name__}"
            raise TypeError(msg)
        if not isinstance(self.reason, str):
            msg = f"InterceptDecision reason must be a str, not {type(self.reason).__name__}"
            raise TypeError(msg)
        if not isinstance(self.overrides, Mapping):
            msg = (
                "InterceptDecision overrides must be a mapping, not "
                f"{type(self.overrides).__name__}"
            )
            raise TypeError(msg)
        if not all(isinstance(key, str) for key in self.overrides):
            msg = "InterceptDecision overrides must have str keys"
            raise TypeError(msg)
        # Frozen, so a copy keeps a caller's later changes to its mapping out of the decision.
        object.__setattr__(self, "overrides", dict(self.overrides))


@runtime_checkable
class EventListener(Protocol):
    """An object hook: QDash calls its ``on_event`` with each event it subscribes to."""

    def on_event(self, event: PluginEvent) -> None:
        """Handle ``event``."""
        ...


EventHookHandler: TypeAlias = Callable[[PluginEvent], None] | EventListener
"""A hook target: a callable taking one event, or an :class:`EventListener`."""


@runtime_checkable
class BeforeHookListener(Protocol):
    """An object before-hook: QDash calls its ``on_before`` with each before-event."""

    def on_before(self, event: BeforeEvent) -> InterceptDecision | None:
        """Decide about ``event``; ``None`` allows the action unchanged."""
        ...


BeforeHookHandler: TypeAlias = (
    Callable[[BeforeEvent], InterceptDecision | None] | BeforeHookListener
)
"""A before-hook target: a callable taking one before-event, or a
:class:`BeforeHookListener`."""


@runtime_checkable
class ClosableHook(Protocol):
    """A hook object QDash closes when the process shuts down."""

    def close(self, timeout: float | None = None) -> object:
        """Release the hook's resources, waiting at most ``timeout`` seconds."""
        ...
