"""Deliver lifecycle events to plugin hooks, fail-open, and ask before-hooks for decisions.

QDash emits a :class:`~qdash.plugin_sdk.PluginEvent` after the action it describes has
happened. :meth:`EventBus.emit` delivers it, in this order, to:

1. The ``HookSpec`` entries of the enabled ``qdash.plugins`` plugins, sorted by plugin id and
   hook name.
2. Their ``ExporterSpec`` entries, in the same order.
3. Hooks registered in-process with :meth:`EventBus.register_hook`, in registration order.

Before QDash starts an execution or a task it asks :meth:`EventBus.run_before_hooks` with a
:class:`~qdash.plugin_sdk.BeforeEvent`. The plugins' ``BeforeHookSpec`` entries run first,
sorted the same way, then hooks registered with :meth:`EventBus.register_before_hook`. The
first decision with ``allow=False`` stops the action and the remaining hooks are skipped; the
``overrides`` of the hooks that allowed it are merged, later hooks winning on a shared key.

A plugin target is imported the first time an event it subscribes to arrives, so a target that
never matches is never imported. A target that is a class is built once, even when events
arrive from several threads, and receives the plugin's ``plugins.yaml`` config when its
constructor takes ``config`` (see :mod:`qdash.common.plugins.targets`). Built targets are
cached until :meth:`EventBus.clear` or :meth:`EventBus.close`. :meth:`EventBus.close` also
calls ``close`` on every cached target that defines one, and a target whose build was still in
progress is closed once the event it was built for has been delivered; :func:`shutdown_event_bus`
does it for the process-wide bus and runs at interpreter exit and when the API shuts down.

A hook or exporter subscribes to the event types in its ``events`` filter; an empty filter or
``"*"`` subscribes to every event. Its target is a callable taking the event or an object with
an ``on_event(event)`` method. A before-hook's target is a callable or an object with an
``on_before(event)`` method that returns an ``InterceptDecision`` or ``None``.

A process may install one :class:`HookDeliveryFilter` with :meth:`EventBus.set_hook_filter`.
:meth:`EventBus.emit` asks it before it loads or calls a plugin's ``HookSpec`` target, and
skips the target when it answers ``False``. Exporters, before-hooks, and in-process hooks are
never filtered, and a filter that raises allows the delivery.

Everything is fail-open: an exception from loading a plugin, importing or building a target,
or calling it is logged, :meth:`EventBus.emit` records it in the returned
:class:`EventDispatchReport`, and the remaining hooks still run. A before-hook that fails, or
returns anything but a well-formed ``InterceptDecision`` or ``None``, counts as allowing the
action, unless its ``BeforeHookSpec`` sets ``fail_closed`` (or it was registered in process
with ``fail_closed=True``): then the failure stops the action
with a reason that describes the error without quoting it. A target whose ``close`` returns
``False`` (it did not finish within its timeout) is logged as a warning. Logs describe a failure with :func:`~qdash.common.plugins.errors.describe_error`, never
with its message or traceback, which may quote a secret from the plugin's config. A plugin whose entry point fails to load is recorded as a hook
named ``<plugin ID>``. Neither :meth:`EventBus.emit` nor :meth:`EventBus.run_before_hooks`
raises ``Exception``, so a hook cannot fail the calibration task or API request it observes.
Hooks run synchronously in the calling thread; a slow hook should hand its work off.

This module is imported by the API and the worker, so it depends on nothing but the plugin
SDK, the plugin registry, and the deployment configuration.
"""

from __future__ import annotations

import atexit
import inspect
import logging
import os
import threading
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Literal, Protocol

from qdash.common.plugins.errors import PluginTargetError, describe_error
from qdash.common.plugins.registry import discover_plugins_with_errors, plugin_origin
from qdash.common.plugins.targets import build_target
from qdash.plugin_sdk import InterceptDecision

if TYPE_CHECKING:
    from collections.abc import Generator

    from qdash.plugin_sdk import (
        BeforeEvent,
        BeforeHookHandler,
        EventHookHandler,
        PluginEvent,
        PluginSpec,
    )

__all__ = [
    "ALL_EVENTS",
    "EventBus",
    "EventDispatchReport",
    "HookDeliveryFilter",
    "HookError",
    "PluginInterceptionError",
    "clear_event_bus",
    "emit_event",
    "get_event_bus",
    "require_allowed",
    "run_before_hooks",
    "shutdown_event_bus",
    "thaw_override",
]

logger = logging.getLogger(__name__)

ALL_EVENTS: Final = "*"
"""An ``events`` filter entry that subscribes a hook to every event."""

DEFAULT_CLOSE_TIMEOUT: Final = 5.0
"""Seconds each hook's ``close`` may wait when the process shuts down."""

_DISCOVERY_HOOK: Final = "<discovery>"
_EVENT_METHOD: Final = "on_event"
_BEFORE_METHOD: Final = "on_before"
_CLOSE_METHOD: Final = "close"

_TargetKind = Literal["hook", "exporter", "before-hook"]
# (kind, plugin id, name, target reference)
_TargetKey = tuple[str, str, str, str]


class HookDeliveryFilter(Protocol):
    """Decide whether a plugin's after-hook receives an event."""

    def __call__(self, plugin_id: str, hook_name: str, event_type: str, /) -> bool:
        """Return ``False`` to skip the hook for this event."""
        ...


@dataclass(frozen=True)
class HookError:
    """A hook that failed to load or raised while handling an event."""

    hook_name: str
    origin: str
    error: Exception


@dataclass(frozen=True)
class EventDispatchReport:
    """The outcome of delivering one event.

    Attributes:
        event_type: The delivered event's ``event_type``.
        invoked: Number of subscribed hooks and exporters the bus tried to run, failed ones
            included.
        errors: The hooks that failed, in the order they ran.
    """

    event_type: str
    invoked: int
    errors: tuple[HookError, ...] = ()


class PluginInterceptionError(RuntimeError):
    """A plugin before-hook stopped the action its event announced."""

    def __init__(self, event: BeforeEvent, decision: InterceptDecision) -> None:
        """Keep the event and the decision that stopped it."""
        self.event = event
        self.decision = decision
        super().__init__(f"Stopped by a plugin before-hook: {decision.reason}")


@dataclass(frozen=True)
class _PluginTarget:
    """One hook, exporter, or before-hook a plugin names."""

    kind: _TargetKind
    spec: PluginSpec
    name: str
    target: str
    events: tuple[str, ...]
    fail_closed: bool = False

    @property
    def key(self) -> _TargetKey:
        return (self.kind, self.spec.id, self.name, self.target)

    @property
    def origin(self) -> str:
        return f"{plugin_origin(self.spec)} {self.kind} {self.name!r}"


@dataclass(frozen=True)
class _InProcessHook:
    name: str
    handler: object
    events: tuple[str, ...]
    fail_closed: bool = False


def _subscribes(events: tuple[str, ...], event_type: str) -> bool:
    return not events or ALL_EVENTS in events or event_type in events


def _delivers(
    hook_filter: HookDeliveryFilter | None, target: _PluginTarget, event_type: str
) -> bool:
    """Whether the filter lets ``target`` receive the event; a filter that raises allows it."""
    if hook_filter is None:
        return True
    try:
        return hook_filter(target.spec.id, target.name, event_type)
    except Exception as error:
        logger.warning(
            "The hook delivery filter failed for %s on event %s; delivering it: %s",
            target.origin,
            event_type,
            describe_error(error),
        )
        return True


def _has_method(target: object, method: str) -> bool:
    return callable(getattr(target, method, None))


def _is_handler(target: object, method: str) -> bool:
    return _has_method(target, method) or callable(target)


def _call(handler: object, event: PluginEvent) -> None:
    method = getattr(handler, _EVENT_METHOD, None)
    if callable(method):
        method(event)
    elif callable(handler):
        handler(event)
    else:
        msg = f"Hook target {type(handler).__name__} is neither callable nor has an on_event method"
        raise PluginTargetError(msg)


def _decide(handler: object, event: BeforeEvent) -> InterceptDecision | None:
    """Return the before-hook's decision, checked field by field.

    ``InterceptDecision`` validates itself, but a subclass or ``object.__setattr__`` can get
    around that, and a malformed decision must fail open like any other hook error.
    """
    method = getattr(handler, _BEFORE_METHOD, None)
    if callable(method):
        decision = method(event)
    elif callable(handler):
        decision = handler(event)
    else:
        msg = (
            f"Before-hook target {type(handler).__name__} is neither callable nor has an "
            "on_before method"
        )
        raise PluginTargetError(msg)
    if decision is None:
        return None
    if not isinstance(decision, InterceptDecision):
        msg = f"Before-hook returned {type(decision).__name__}, not an InterceptDecision or None"
        raise PluginTargetError(msg)
    if (
        not isinstance(decision.allow, bool)
        or not isinstance(decision.reason, str)
        or not isinstance(decision.overrides, Mapping)
        or not all(isinstance(key, str) for key in decision.overrides)
    ):
        msg = "Before-hook returned a malformed InterceptDecision"
        raise PluginTargetError(msg)
    return decision


def _close_handler(handler: object, timeout: float | None) -> object:
    """Call the handler's ``close`` and return what it returned (``False`` means unfinished)."""
    close = getattr(handler, _CLOSE_METHOD)
    try:
        takes_timeout = "timeout" in inspect.signature(close).parameters
    except (TypeError, ValueError):
        takes_timeout = False
    if takes_timeout:
        return close(timeout=timeout)
    return close()


def _check_registration(name: str, handler: object, events: object, method: str) -> None:
    if not isinstance(name, str) or not name:
        msg = f"Hook name {name!r} must be a non-empty string"
        raise ValueError(msg)
    if not _is_handler(handler, method):
        msg = f"Hook {name!r} handler is neither callable nor has an {method} method"
        raise TypeError(msg)
    if not isinstance(events, tuple) or not all(isinstance(e, str) for e in events):
        msg = f"Hook {name!r} events must be a tuple of event type names"
        raise TypeError(msg)


class EventBus:
    """Deliver events to plugin and in-process hooks; see the module docstring."""

    def __init__(self) -> None:
        """Start with no in-process hooks and no loaded plugin targets."""
        self._lock = threading.Lock()
        self._registered: dict[str, _InProcessHook] = {}
        self._registered_before: dict[str, _InProcessHook] = {}
        self._hook_filter: HookDeliveryFilter | None = None
        self._loaded: dict[_TargetKey, object] = {}
        # Single-flight loads: the event a load in progress sets when it finishes.
        self._loading: dict[_TargetKey, threading.Event] = {}
        # Bumped by clear() and close(), so a load that started before does not refill the cache.
        self._generation = 0
        # The timeout of the last close(), for targets whose build it overtook.
        self._close_timeout: float | None = DEFAULT_CLOSE_TIMEOUT

    def register_hook(
        self, name: str, handler: EventHookHandler, *, events: tuple[str, ...] = ()
    ) -> None:
        """Register ``handler`` under ``name`` for the event types in ``events``.

        Raises:
            TypeError: ``handler`` is neither callable nor has an ``on_event`` method, or
                ``events`` is not a tuple of strings.
            ValueError: ``name`` is empty or already registered.
        """
        _check_registration(name, handler, events, _EVENT_METHOD)
        with self._lock:
            if name in self._registered:
                msg = f"Hook {name!r} is already registered; unregister it first"
                raise ValueError(msg)
            self._registered[name] = _InProcessHook(name=name, handler=handler, events=events)

    def unregister_hook(self, name: str) -> None:
        """Remove the in-process hook ``name``, if registered."""
        with self._lock:
            self._registered.pop(name, None)

    def register_before_hook(
        self,
        name: str,
        handler: BeforeHookHandler,
        *,
        events: tuple[str, ...] = (),
        fail_closed: bool = False,
    ) -> None:
        """Register before-hook ``handler`` under ``name`` for the before-events in ``events``.

        With ``fail_closed``, a handler that raises or returns a malformed decision stops the
        action, as a ``BeforeHookSpec`` with ``fail_closed`` does; otherwise it is skipped.

        Raises:
            TypeError: ``handler`` is neither callable nor has an ``on_before`` method,
                ``events`` is not a tuple of strings, or ``fail_closed`` is not a bool.
            ValueError: ``name`` is empty or already registered.
        """
        _check_registration(name, handler, events, _BEFORE_METHOD)
        if not isinstance(fail_closed, bool):
            msg = f"fail_closed must be a bool, not {type(fail_closed).__name__}"
            raise TypeError(msg)
        with self._lock:
            if name in self._registered_before:
                msg = f"Before-hook {name!r} is already registered; unregister it first"
                raise ValueError(msg)
            self._registered_before[name] = _InProcessHook(
                name=name, handler=handler, events=events, fail_closed=fail_closed
            )

    def unregister_before_hook(self, name: str) -> None:
        """Remove the in-process before-hook ``name``, if registered."""
        with self._lock:
            self._registered_before.pop(name, None)

    def set_hook_filter(self, hook_filter: HookDeliveryFilter) -> None:
        """Ask ``hook_filter`` before each plugin hook delivery, replacing any earlier filter."""
        with self._lock:
            self._hook_filter = hook_filter

    def clear_hook_filter(self) -> None:
        """Deliver to every subscribed plugin hook again."""
        with self._lock:
            self._hook_filter = None

    def clear(self) -> None:
        """Remove every in-process hook and the hook filter; forget the loaded plugin targets."""
        with self._lock:
            self._hook_filter = None
            self._registered.clear()
            self._registered_before.clear()
            self._forget_loaded()

    def close(self, timeout: float | None = DEFAULT_CLOSE_TIMEOUT) -> None:
        """Close every loaded plugin target that has a ``close`` method, then forget them.

        Each target's ``close`` is called with ``timeout`` when it takes one. A target that
        raises is logged and the others are still closed. A target still being built when
        this runs is closed, with the same ``timeout``, after the event it was built for.
        In-process hooks and the hook filter stay registered, and the next event loads the plugin targets afresh.
        Never raises ``Exception``.
        """
        with self._lock:
            loaded = list(self._loaded.items())
            self._close_timeout = timeout
            self._forget_loaded()
        closed: set[int] = set()
        for key, handler in loaded:
            if id(handler) in closed:
                continue
            closed.add(id(handler))
            self._close_target(key, handler, timeout)

    @staticmethod
    def _close_target(key: _TargetKey, handler: object, timeout: float | None) -> None:
        """Call the target's ``close`` if it has one; log a failure. Never raises."""
        if not _has_method(handler, _CLOSE_METHOD):
            return
        kind, plugin_id, name, target = key
        try:
            closed = _close_handler(handler, timeout)
        except Exception as error:
            logger.warning(
                "Closing plugin %s %s %s failed: %s", plugin_id, kind, name, describe_error(error)
            )
            return
        if closed is False:
            logger.warning(
                "Plugin %s %s %s (%s) did not finish closing within %s seconds; work it had "
                "not finished, such as queued notifications, may be lost",
                plugin_id,
                kind,
                name,
                target,
                timeout,
            )

    def reset_after_fork(self) -> None:
        """Make the bus usable in a forked child, where only the forking thread survives.

        Another parent thread may have held the lock or been loading a target, which nothing in
        the child would ever finish. The loaded targets are dropped without closing them: their
        background threads did not survive either, and their queued work is still the parent's.
        In-process hooks and the hook filter stay.
        """
        self._lock = threading.Lock()
        with self._lock:
            self._forget_loaded()

    def _forget_loaded(self) -> None:
        """Drop the loaded targets; call with ``self._lock`` held."""
        self._loaded.clear()
        self._loading.clear()
        self._generation += 1

    def emit(self, event: PluginEvent) -> EventDispatchReport:
        """Deliver ``event`` to every subscribed hook and report what failed. Never raises."""
        event_type = type(event).event_type
        errors: list[HookError] = []
        invoked = 0
        with self._lock:
            hook_filter = self._hook_filter
        for target in self._plugin_targets(("hook", "exporter"), event_type, errors):
            if target.kind == "hook" and not _delivers(hook_filter, target, event_type):
                continue
            invoked += 1
            try:
                with self._handler(target, _EVENT_METHOD) as handler:
                    _call(handler, event)
            except Exception as error:
                self._record(errors, target.name, target.origin, error, event_type)
        with self._lock:
            in_process = list(self._registered.values())
        for registered in in_process:
            if not _subscribes(registered.events, event_type):
                continue
            invoked += 1
            try:
                _call(registered.handler, event)
            except Exception as error:
                self._record(errors, registered.name, "in-process hook", error, event_type)
        return EventDispatchReport(event_type=event_type, invoked=invoked, errors=tuple(errors))

    def run_before_hooks(self, event: BeforeEvent) -> InterceptDecision:
        """Ask every subscribed before-hook about ``event``; see the module docstring.

        Returns the first denial, or an allowing decision with the merged overrides. Never
        raises ``Exception``.
        """
        event_type = type(event).event_type
        errors: list[HookError] = []
        overrides: dict[str, object] = {}
        for target in self._plugin_targets(("before-hook",), event_type, errors):
            try:
                with self._handler(target, _BEFORE_METHOD) as handler:
                    denial = _ask(handler, target.origin, event, overrides)
            except Exception as error:
                self._record(errors, target.name, target.origin, error, event_type)
                if target.fail_closed:
                    return _fail_closed_denial(target.origin, error, event_type, overrides)
                continue
            if denial is not None:
                return denial
        with self._lock:
            in_process = list(self._registered_before.values())
        for registered in in_process:
            if not _subscribes(registered.events, event_type):
                continue
            origin = "in-process before-hook"
            try:
                denial = _ask(registered.handler, origin, event, overrides)
            except Exception as error:
                self._record(errors, registered.name, origin, error, event_type)
                if registered.fail_closed:
                    origin = f"{origin} {registered.name!r}"
                    return _fail_closed_denial(origin, error, event_type, overrides)
                continue
            if denial is not None:
                return denial
        return InterceptDecision(allow=True, overrides=overrides)

    def _plugin_targets(
        self, kinds: tuple[_TargetKind, ...], event_type: str, errors: list[HookError]
    ) -> list[_PluginTarget]:
        """Return the subscribed targets of every enabled plugin that loads, in order.

        Targets are ordered by kind in ``kinds`` order, then by plugin id and name. Plugins that
        fail to load are recorded in ``errors``.
        """
        try:
            specs, load_errors = discover_plugins_with_errors()
        except Exception as error:
            self._record(errors, _DISCOVERY_HOOK, "qdash.plugins discovery", error, event_type)
            return []
        for failure in load_errors:
            name = f"<plugin {failure.plugin_id}>"
            self._record(errors, name, failure.origin, failure.error, event_type)
        targets = [
            target
            for spec in specs
            for target in _targets_of(spec)
            if target.kind in kinds and _subscribes(target.events, event_type)
        ]
        return sorted(targets, key=lambda t: (kinds.index(t.kind), t.spec.id, t.name))

    @contextmanager
    def _handler(self, target: _PluginTarget, method: str) -> Generator[object]:
        """Yield the target's handler; close it afterwards when :meth:`close` overtook its build.

        Such a handler was never cached, so no later :meth:`close` would reach it.
        """
        handler, retired = self._load(target, method)
        try:
            yield handler
        finally:
            if retired:
                with self._lock:
                    timeout = self._close_timeout
                self._close_target(target.key, handler, timeout)

    def _load(self, target: _PluginTarget, method: str) -> tuple[object, bool]:
        """Return the target's handler, imported and built at most once per generation.

        Concurrent callers for one target wait for the first one's load instead of building it
        again. A load that :meth:`clear` or :meth:`close` overtook returns its handler without
        caching it, so the next event loads afresh, and reports it as retired: the caller
        closes it once it has used it.
        """
        key = target.key
        while True:
            with self._lock:
                if key in self._loaded:
                    return self._loaded[key], False
                pending = self._loading.get(key)
                if pending is None:
                    pending = threading.Event()
                    self._loading[key] = pending
                    generation = self._generation
                    break
            # Another caller is loading this target; retry once it finishes, and load it
            # ourselves if that load failed or clear() discarded it.
            pending.wait()
        try:
            handler = build_target(target.spec, target.target)
            if not _is_handler(handler, method):
                msg = (
                    f"{target.kind.capitalize()} target {target.target!r} is neither callable "
                    f"nor has an {method} method"
                )
                raise PluginTargetError(msg)
            with self._lock:
                retired = self._generation != generation
                if not retired:
                    self._loaded[key] = handler
            return handler, retired
        finally:
            with self._lock:
                if self._loading.get(key) is pending:
                    del self._loading[key]
            pending.set()

    @staticmethod
    def _record(
        errors: list[HookError], name: str, origin: str, error: Exception, event_type: str
    ) -> None:
        errors.append(HookError(hook_name=name, origin=origin, error=error))
        logger.warning(
            "Hook %s (%s) failed on event %s: %s", name, origin, event_type, describe_error(error)
        )


def _ask(
    handler: object, origin: str, event: BeforeEvent, overrides: dict[str, object]
) -> InterceptDecision | None:
    """Ask one before-hook; return its denial, or merge the overrides of its approval.

    ``overrides`` is changed only when the hook's decision is well formed and allows the
    action, so a hook that fails leaves the merged overrides as they were.

    Raises:
        Exception: The hook raised or returned a malformed decision.
    """
    decision = _decide(handler, event)
    if decision is None:
        return None
    event_type = type(event).event_type
    if not decision.allow:
        reason = decision.reason or f"{origin} did not allow {event_type}"
        logger.info("%s stopped %s: %s", origin, event_type, reason)
        return InterceptDecision(allow=False, reason=reason, overrides=dict(overrides))
    overrides.update(dict(decision.overrides))
    return None


def _fail_closed_denial(
    origin: str, error: Exception, event_type: str, overrides: dict[str, object]
) -> InterceptDecision:
    """The denial of a fail-closed before-hook that could not decide.

    The reason describes the error with :func:`describe_error`, so it never quotes the
    hook's message, which may carry a secret from its config.
    """
    reason = f"{origin} could not decide {event_type} and is fail-closed: {describe_error(error)}"
    logger.warning("%s stopped %s: %s", origin, event_type, reason)
    return InterceptDecision(allow=False, reason=reason, overrides=dict(overrides))


def _targets_of(spec: PluginSpec) -> list[_PluginTarget]:
    return [
        *(_PluginTarget("hook", spec, h.name, h.target, h.events) for h in spec.hooks),
        *(_PluginTarget("exporter", spec, e.name, e.target, e.events) for e in spec.exporters),
        *(
            _PluginTarget("before-hook", spec, b.name, b.target, b.events, b.fail_closed)
            for b in spec.before_hooks
        ),
    ]


_bus = EventBus()

if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_bus.reset_after_fork)


def get_event_bus() -> EventBus:
    """Return the process-wide event bus."""
    return _bus


def emit_event(event: PluginEvent) -> EventDispatchReport:
    """Deliver ``event`` through the process-wide bus. Never raises ``Exception``."""
    return _bus.emit(event)


def run_before_hooks(event: BeforeEvent) -> InterceptDecision:
    """Ask the process-wide bus's before-hooks about ``event``. Never raises ``Exception``."""
    return _bus.run_before_hooks(event)


def thaw_override(value: object) -> object:
    """Return a plain copy of a before-hook override value, ready to store or mutate.

    ``InterceptDecision`` keeps its ``overrides`` deeply read-only, as ``MappingProxyType``
    mappings and tuples; this turns them back into ``dict`` and ``list``, recursively, so a
    value written to MongoDB or a task's overrides never shares or exposes the decision.
    """
    if isinstance(value, Mapping):
        return {key: thaw_override(item) for key, item in value.items()}
    if isinstance(value, tuple | list):
        return [thaw_override(item) for item in value]
    return value


def require_allowed(event: BeforeEvent) -> InterceptDecision:
    """Ask the before-hooks about ``event`` and return the decision when it allows the action.

    Raises:
        PluginInterceptionError: A before-hook stopped the action.
    """
    decision = run_before_hooks(event)
    if not decision.allow:
        raise PluginInterceptionError(event, decision)
    return decision


def clear_event_bus() -> None:
    """Remove the process-wide bus's in-process hooks, hook filter, and loaded plugin targets."""
    _bus.clear()


def shutdown_event_bus(timeout: float | None = DEFAULT_CLOSE_TIMEOUT) -> None:
    """Close the process-wide bus's loaded plugin targets. Never raises ``Exception``."""
    _bus.close(timeout)


# Workers have no lifespan hook, so every process closes its hooks when the interpreter exits.
atexit.register(shutdown_event_bus)
