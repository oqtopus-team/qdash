"""Deliver lifecycle events to plugin hooks, fail-open.

QDash emits a :class:`~qdash.plugin_sdk.PluginEvent` after the action it describes has
happened. The bus delivers it to two kinds of hook, in this order:

1. The ``HookContribution`` entries of ``qdash.plugins`` plugins, sorted by plugin id and
   hook name. A hook's ``"<module>:<attribute>"`` target is imported the first time an event
   it subscribes to is emitted, so a hook that never matches is never imported. A target that
   is a class is instantiated without arguments, once even when events are emitted from
   several threads. Loaded targets are cached per plugin, hook, and target until
   :meth:`EventBus.clear`.
2. Hooks registered in-process with :meth:`EventBus.register_hook`, in registration order.

A hook subscribes to the event types in its ``events`` filter; an empty filter or ``"*"``
subscribes to every event. A target is either a callable taking the event or an object with
an ``on_event(event)`` method.

Delivery is fail-open: an exception from loading a plugin, importing a target, or calling a
hook is logged and recorded in the returned :class:`EventDispatchReport`, and the remaining
hooks still run. A plugin whose entry point fails to load is recorded as a hook named
``<plugin ID>``; the hooks of every other plugin still run. :meth:`EventBus.emit` never raises ``Exception``, so emitting an
event cannot fail the calibration task or API request that emits it. Hooks run synchronously
in the emitting thread; a slow hook should hand its work off.

This module is imported by the API and the worker, so it depends on nothing but the plugin
SDK and the plugin registry.
"""

from __future__ import annotations

import importlib
import logging
import threading
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from qdash.common.plugins.registry import discover_plugins_with_errors, plugin_origin

if TYPE_CHECKING:
    from qdash.plugin_sdk import EventHookHandler, HookContribution, PluginEvent, PluginSpec

__all__ = [
    "ALL_EVENTS",
    "EventBus",
    "EventDispatchReport",
    "HookError",
    "clear_event_bus",
    "emit_event",
    "get_event_bus",
]

logger = logging.getLogger(__name__)

ALL_EVENTS: Final = "*"
"""An ``events`` filter entry that subscribes a hook to every event."""

_DISCOVERY_HOOK: Final = "<discovery>"
_HookKey = tuple[str, str, str]
_HANDLER_METHOD: Final = "on_event"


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
        invoked: Number of subscribed hooks the bus tried to run, failed ones included.
        errors: The hooks that failed, in the order they ran.
    """

    event_type: str
    invoked: int
    errors: tuple[HookError, ...] = ()


@dataclass(frozen=True)
class _InProcessHook:
    name: str
    handler: EventHookHandler
    events: tuple[str, ...]


def _subscribes(events: tuple[str, ...], event_type: str) -> bool:
    return not events or ALL_EVENTS in events or event_type in events


def _is_handler(target: object) -> bool:
    return callable(getattr(target, _HANDLER_METHOD, None)) or callable(target)


def _import_target(reference: str) -> object:
    """Import ``"<module>:<attribute.path>"`` and return the attribute."""
    module, _, attribute = reference.partition(":")
    target: object = importlib.import_module(module)
    for part in attribute.split("."):
        target = getattr(target, part)
    return target


def _call(handler: object, event: PluginEvent) -> None:
    method = getattr(handler, _HANDLER_METHOD, None)
    if callable(method):
        method(event)
    elif callable(handler):
        handler(event)
    else:
        msg = f"Hook target {handler!r} is neither callable nor has an on_event method"
        raise TypeError(msg)


class EventBus:
    """Deliver events to plugin and in-process hooks; see the module docstring."""

    def __init__(self) -> None:
        """Start with no in-process hooks and no loaded plugin hook targets."""
        self._lock = threading.Lock()
        self._registered: dict[str, _InProcessHook] = {}
        self._loaded: dict[_HookKey, object] = {}
        # Single-flight loads: the event a load in progress sets when it finishes.
        self._loading: dict[_HookKey, threading.Event] = {}
        # Bumped by clear(), so a load that started before it does not refill the cache.
        self._generation = 0

    def register_hook(
        self, name: str, handler: EventHookHandler, *, events: tuple[str, ...] = ()
    ) -> None:
        """Register ``handler`` under ``name`` for the event types in ``events``.

        Raises:
            TypeError: ``handler`` is neither callable nor has an ``on_event`` method, or
                ``events`` is not a tuple of strings.
            ValueError: ``name`` is empty or already registered.
        """
        if not isinstance(name, str) or not name:
            msg = f"Hook name {name!r} must be a non-empty string"
            raise ValueError(msg)
        if not _is_handler(handler):
            msg = f"Hook {name!r} handler is neither callable nor has an on_event method"
            raise TypeError(msg)
        if not isinstance(events, tuple) or not all(isinstance(e, str) for e in events):
            msg = f"Hook {name!r} events must be a tuple of event type names"
            raise TypeError(msg)
        with self._lock:
            if name in self._registered:
                msg = f"Hook {name!r} is already registered; unregister it first"
                raise ValueError(msg)
            self._registered[name] = _InProcessHook(name=name, handler=handler, events=events)

    def unregister_hook(self, name: str) -> None:
        """Remove the in-process hook ``name``, if registered."""
        with self._lock:
            self._registered.pop(name, None)

    def clear(self) -> None:
        """Remove every in-process hook and forget the loaded plugin hook targets."""
        with self._lock:
            self._registered.clear()
            self._loaded.clear()
            self._loading.clear()
            self._generation += 1

    def emit(self, event: PluginEvent) -> EventDispatchReport:
        """Deliver ``event`` to every subscribed hook and report what failed. Never raises."""
        event_type = type(event).event_type
        errors: list[HookError] = []
        invoked = 0
        for spec, hook in self._plugin_hooks(event_type, errors):
            invoked += 1
            origin = f"{plugin_origin(spec)} hook {hook.name!r}"
            try:
                _call(self._load(spec, hook), event)
            except Exception as error:
                self._record(errors, hook.name, origin, error, event_type)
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

    def _plugin_hooks(
        self, event_type: str, errors: list[HookError]
    ) -> list[tuple[PluginSpec, HookContribution]]:
        """Return the subscribed hooks of every plugin that loads; record the others."""
        try:
            specs, load_errors = discover_plugins_with_errors()
        except Exception as error:
            self._record(errors, _DISCOVERY_HOOK, "qdash.plugins discovery", error, event_type)
            return []
        for failure in load_errors:
            name = f"<plugin {failure.plugin_id}>"
            self._record(errors, name, failure.origin, failure.error, event_type)
        subscribed = [
            (spec, hook)
            for spec in specs
            for hook in spec.hooks
            if _subscribes(hook.events, event_type)
        ]
        return sorted(subscribed, key=lambda item: (item[0].id, item[1].name))

    def _load(self, spec: PluginSpec, hook: HookContribution) -> object:
        """Return the hook's handler, importing and building it at most once per generation.

        Concurrent callers for one hook wait for the first one's load instead of building the
        target again. A load that :meth:`clear` overtook returns its handler without caching
        it, so the next emit loads afresh.
        """
        key: _HookKey = (spec.id, hook.name, hook.target)
        while True:
            with self._lock:
                if key in self._loaded:
                    return self._loaded[key]
                pending = self._loading.get(key)
                if pending is None:
                    pending = threading.Event()
                    self._loading[key] = pending
                    generation = self._generation
                    break
            # Another caller is loading this hook; retry once it finishes, and load it
            # ourselves if that load failed or clear() discarded it.
            pending.wait()
        try:
            target = _import_target(hook.target)
            if isinstance(target, type):
                target = target()
            if not _is_handler(target):
                msg = f"Hook target {hook.target!r} is neither callable nor has an on_event method"
                raise TypeError(msg)
            with self._lock:
                if self._generation == generation:
                    self._loaded[key] = target
            return target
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
            "Hook %s (%s) failed on event %s: %s",
            name,
            origin,
            event_type,
            error,
            exc_info=error,
        )


_bus = EventBus()


def get_event_bus() -> EventBus:
    """Return the process-wide event bus."""
    return _bus


def emit_event(event: PluginEvent) -> EventDispatchReport:
    """Deliver ``event`` through the process-wide bus. Never raises ``Exception``."""
    return _bus.emit(event)


def clear_event_bus() -> None:
    """Remove the process-wide bus's in-process hooks and loaded plugin hook targets."""
    _bus.clear()
