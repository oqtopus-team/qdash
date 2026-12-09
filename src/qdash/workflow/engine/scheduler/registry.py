"""Registry of the scheduler plugins that plan parallel calibration rounds.

A scheduler plugin implements ``OneQubitSchedulerPlugin`` or ``TwoQubitSchedulerPlugin``
from ``qdash.plugin_sdk``. Plugins come from these sources in increasing precedence:

1. The built-in generic plugins ``resource-conflict-1q`` and ``resource-conflict-2q``,
   which plan from the backend's ``WiringIR``.
2. ``qdash.schedulers`` entry points of installed packages, named after the plugin, such
   as ``my-lab-1q = "my_lab.scheduling:MyLabScheduler"``. An entry point may not claim a
   built-in name, and two entry points may not claim the same name.
3. An in-process :func:`register_scheduler_plugin` call, which replaces an entry point of
   the same name.

An entry point names a plugin instance, a class that builds one without arguments, or
such a factory. Listing the plugins parses the entry points without importing them; a
module is imported only when its plugin is requested.
"""

from __future__ import annotations

import inspect
import re
import threading
import typing
from collections import defaultdict
from dataclasses import dataclass
from importlib.metadata import EntryPoint, entry_points
from types import SimpleNamespace
from typing import TYPE_CHECKING, Final, cast

from qdash.plugin_sdk import (
    OneQubitScheduleInput,
    OneQubitSchedulerPlugin,
    ResourceConflictOneQubitScheduler,
    ResourceConflictTwoQubitScheduler,
    SchedulePlan,
    TwoQubitScheduleInput,
    TwoQubitSchedulerPlugin,
)
from qdash.workflow.backends.registry import (
    AdapterSpec,
    BackendRegistrationError,
    backend_class,
    is_dotted_identifier,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

SchedulerPlugin = OneQubitSchedulerPlugin | TwoQubitSchedulerPlugin
"""A plugin that plans 1-qubit or 2-qubit rounds."""

SchedulerPluginTarget = SchedulerPlugin | typing.Callable[[], SchedulerPlugin]
"""A plugin instance, or a class or factory that builds one without arguments."""

ENTRY_POINT_GROUP: Final = "qdash.schedulers"
"""The entry point group through which an installed package provides scheduler plugins."""

DEFAULT_ONE_QUBIT_SCHEDULER: Final = ResourceConflictOneQubitScheduler.name
DEFAULT_TWO_QUBIT_SCHEDULER: Final = ResourceConflictTwoQubitScheduler.name

_NAME_PATTERN: Final = re.compile(r"^[a-z][a-z0-9]*(?:[-_][a-z0-9]+)*$")

_BUILTIN_PLUGINS: Final[Mapping[str, Callable[[], SchedulerPlugin]]] = {
    DEFAULT_ONE_QUBIT_SCHEDULER: ResourceConflictOneQubitScheduler,
    DEFAULT_TWO_QUBIT_SCHEDULER: ResourceConflictTwoQubitScheduler,
}

_registered: dict[str, SchedulerPluginTarget] = {}
# Guards _registered so registration and discovery may run on different threads.
_registry_lock = threading.Lock()


class SchedulerRegistrationError(ValueError):
    """A scheduler plugin name or target violates the scheduler plugin contract."""


@dataclass(frozen=True)
class _PluginSource:
    """Where a scheduler plugin name's target comes from."""

    name: str
    origin: str
    load: Callable[[], object]


def validate_scheduler_plugin_name(name: str) -> str:
    """Return ``name`` if it is a valid plugin name, else raise ``SchedulerRegistrationError``.

    A plugin name is lowercase letters and digits in words joined by ``-`` or ``_``,
    starting with a letter, such as ``my-lab-1q``.
    """
    if not isinstance(name, str) or _NAME_PATTERN.fullmatch(name) is None:
        msg = (
            f"Invalid scheduler plugin name {name!r}: use lowercase words joined by '-' "
            "or '_', such as 'my-lab-1q'"
        )
        raise SchedulerRegistrationError(msg)
    return name


def _is_plugin(target: object) -> bool:
    return (
        not isinstance(target, type)
        and isinstance(getattr(target, "name", None), str)
        and callable(getattr(target, "plan", None))
    )


def validate_scheduler_plugin(name: str, target: object) -> SchedulerPlugin:
    """Return the plugin ``target`` stands for, building it when it is a class or factory.

    Raises:
        SchedulerRegistrationError: ``target`` is not a plugin and builds none.
    """
    plugin = target
    if not _is_plugin(plugin) and callable(plugin):
        try:
            plugin = plugin()
        except TypeError as e:
            msg = f"Scheduler plugin {name!r} target {target!r} cannot be built without arguments"
            raise SchedulerRegistrationError(msg) from e
    if not _is_plugin(plugin):
        msg = (
            f"Scheduler plugin {name!r} target {target!r} is not a scheduler plugin: it "
            "needs a str 'name' and a 'plan(request)' method"
        )
        raise SchedulerRegistrationError(msg)
    return cast("SchedulerPlugin", plugin)


def register_scheduler_plugin(
    name: str, target: SchedulerPluginTarget, *, overwrite: bool = False
) -> None:
    """Register a scheduler plugin under ``name`` for this process.

    Deployments add a plugin by installing a package with a ``qdash.schedulers`` entry
    point; this is for tests and code that embeds QDash. A registration replaces an entry
    point of the same name. Built-in names cannot be replaced, and an existing
    registration is replaced only with ``overwrite=True``.
    """
    validate_scheduler_plugin_name(name)
    if name in _BUILTIN_PLUGINS:
        msg = f"Scheduler plugin {name!r} is built in and cannot be replaced"
        raise SchedulerRegistrationError(msg)
    # A class or factory is built, and so checked, only when the plugin is requested.
    if _is_plugin(target) or not callable(target):
        validate_scheduler_plugin(name, target)
    with _registry_lock:
        if name in _registered and not overwrite:
            msg = (
                f"Scheduler plugin {name!r} is already registered; pass overwrite=True to "
                "replace it"
            )
            raise SchedulerRegistrationError(msg)
        _registered[name] = target


def _entry_point_origin(entry_point: EntryPoint) -> str:
    """Describe ``entry_point`` with the distribution that declares it, for error messages."""
    dist = entry_point.dist
    declared_by = f"distribution {dist.name!r}" if dist is not None else "an unknown distribution"
    return f"{ENTRY_POINT_GROUP} entry point {entry_point.value!r} from {declared_by}"


def _parse_entry_point(name: str, entry_point: EntryPoint) -> AdapterSpec:
    module, sep, attribute = entry_point.value.partition(":")
    if not sep or not is_dotted_identifier(module) or not is_dotted_identifier(attribute):
        msg = (
            f"Scheduler plugin {name!r} entry point {entry_point.value!r} is malformed: "
            "expected '<module.path>:<AttributeName>' (declared by the "
            f"{_entry_point_origin(entry_point)})"
        )
        raise SchedulerRegistrationError(msg)
    return AdapterSpec(module=module, attribute=attribute)


def _entry_point_sources() -> dict[str, _PluginSource]:
    """Return a source for each ``qdash.schedulers`` entry point, without importing it."""
    claims: defaultdict[str, list[EntryPoint]] = defaultdict(list)
    for entry_point in entry_points(group=ENTRY_POINT_GROUP):
        try:
            name = validate_scheduler_plugin_name(entry_point.name)
        except SchedulerRegistrationError as e:
            msg = f"{e} (declared by the {_entry_point_origin(entry_point)})"
            raise SchedulerRegistrationError(msg) from e
        claims[name].append(entry_point)
    sources: dict[str, _PluginSource] = {}
    for name, claimants in claims.items():
        if name in _BUILTIN_PLUGINS:
            origin = _entry_point_origin(claimants[0])
            msg = f"Scheduler plugin {name!r} is built in; the {origin} cannot claim it"
            raise SchedulerRegistrationError(msg)
        if len(claimants) > 1:
            listed = "; ".join(_entry_point_origin(entry_point) for entry_point in claimants)
            msg = f"Scheduler plugin {name!r} is claimed by several entry points: {listed}"
            raise SchedulerRegistrationError(msg)
        spec = _parse_entry_point(name, claimants[0])
        sources[name] = _PluginSource(
            name=name, origin=_entry_point_origin(claimants[0]), load=spec.load
        )
    return sources


def _plugin_sources() -> dict[str, _PluginSource]:
    sources = {
        name: _PluginSource(name=name, origin="built-in plugin", load=lambda f=factory: f)
        for name, factory in _BUILTIN_PLUGINS.items()
    }
    sources.update(_entry_point_sources())
    with _registry_lock:
        registered = dict(_registered)
    for name, target in registered.items():
        sources[name] = _PluginSource(
            name=name, origin="register_scheduler_plugin()", load=lambda t=target: t
        )
    return sources


def _ordered_names(sources: Mapping[str, _PluginSource]) -> tuple[str, ...]:
    return (*_BUILTIN_PLUGINS, *sorted(sources.keys() - _BUILTIN_PLUGINS.keys()))


def available_scheduler_plugins() -> tuple[str, ...]:
    """Return the built-in plugin names followed by the other plugin names in order.

    Entry points are listed without importing their modules.
    """
    return _ordered_names(_plugin_sources())


def _load_plugin(name: str) -> tuple[SchedulerPlugin, str]:
    """Build the plugin registered as ``name`` and describe where it came from."""
    sources = _plugin_sources()
    source = sources.get(name)
    if source is None:
        available = ", ".join(repr(n) for n in _ordered_names(sources))
        msg = f"Unknown scheduler plugin {name!r}. Available scheduler plugins: {available}."
        raise ValueError(msg)
    try:
        return validate_scheduler_plugin(name, source.load()), source.origin
    except ImportError as e:
        msg = f"Scheduler plugin {name!r} could not be imported from {source.origin}"
        raise ImportError(msg) from e
    except (SchedulerRegistrationError, BackendRegistrationError) as e:
        msg = f"{e} (from {source.origin})"
        raise SchedulerRegistrationError(msg) from e


def get_scheduler_plugin(name: str) -> SchedulerPlugin:
    """Build the scheduler plugin registered as ``name``.

    Raises:
        ValueError: No plugin has that name.
        SchedulerRegistrationError: The plugin's target is not a scheduler plugin.
        ImportError: The plugin's module cannot be imported.
    """
    return _load_plugin(name)[0]


# Names a plan annotation may use without importing them at run time, as a module that
# imports the SDK types only under TYPE_CHECKING does.
_SDK_NAMES: Final[Mapping[str, object]] = {
    "OneQubitScheduleInput": OneQubitScheduleInput,
    "TwoQubitScheduleInput": TwoQubitScheduleInput,
    "SchedulePlan": SchedulePlan,
}


def _resolve_annotation(function: Callable[..., object], annotation: object) -> object:
    """``annotation`` evaluated in ``function``'s module, with the SDK names available.

    An annotation that still cannot be evaluated falls back to the SDK type whose name
    ends it, so ``"sdk.TwoQubitScheduleInput"`` is recognized without its import.
    """
    if not isinstance(annotation, str):
        return annotation
    holder = SimpleNamespace(__annotations__={"request": annotation})
    globalns = getattr(function, "__globals__", {})
    try:
        return typing.get_type_hints(holder, globalns=globalns, localns=_SDK_NAMES)["request"]
    except (NameError, SyntaxError, TypeError, AttributeError):
        return _SDK_NAMES.get(annotation.rsplit(".", 1)[-1].strip("'\" "))


def _request_annotation(function: object, *, bound: bool) -> object:
    """The annotation of the request parameter of ``function``, or None."""
    if not callable(function):
        return None
    try:
        parameters = list(inspect.signature(function).parameters.values())
    except (TypeError, ValueError):
        return None
    if not bound:
        parameters = parameters[1:]
    if not parameters or parameters[0].annotation is inspect.Parameter.empty:
        return None
    return _resolve_annotation(function, parameters[0].annotation)


def _request_type(plugin: SchedulerPlugin) -> object:
    """The request type ``plugin.plan`` is annotated with, or None when none is found.

    The class hierarchy is walked so a subclass that overrides ``plan`` without
    annotations keeps the request type of the ``plan`` it overrides.
    """
    instance_plan = vars(plugin).get("plan") if hasattr(plugin, "__dict__") else None
    if instance_plan is not None:
        found = _request_annotation(instance_plan, bound=True)
        if found is not None:
            return found
    for klass in type(plugin).__mro__:
        function = vars(klass).get("plan")
        if isinstance(function, staticmethod):
            found = _request_annotation(function.__func__, bound=True)
        elif isinstance(function, classmethod):
            found = _request_annotation(function.__func__, bound=False)
        else:
            found = _request_annotation(function, bound=False)
        if found is not None:
            return found
    return None


def _plugin_kind(plugin: SchedulerPlugin) -> type | None:
    """``OneQubitScheduleInput`` or ``TwoQubitScheduleInput``, as far as ``plugin`` declares."""
    request_type = _request_type(plugin)
    if isinstance(request_type, type):
        for kind in (OneQubitScheduleInput, TwoQubitScheduleInput):
            if issubclass(request_type, kind):
                return kind
    if isinstance(plugin, ResourceConflictOneQubitScheduler):
        return OneQubitScheduleInput
    if isinstance(plugin, ResourceConflictTwoQubitScheduler):
        return TwoQubitScheduleInput
    return None


def _check_kind(plugin: SchedulerPlugin, label: str, other: type, wanted: str) -> None:
    """Reject a plugin whose ``plan`` takes the other kind of request."""
    if _plugin_kind(plugin) is other:
        msg = f"Scheduler plugin {label} plans {other.__name__} requests, not {wanted} steps"
        raise SchedulerRegistrationError(msg)


def _resolve(
    plugin_name: str | None,
    default: SchedulerPlugin | None,
    fallback: Callable[[], SchedulerPlugin],
    other: type,
    wanted: str,
) -> SchedulerPlugin:
    if plugin_name is not None:
        plugin, origin = _load_plugin(plugin_name)
        label = f"{plugin_name!r} (from {origin})"
    elif default is not None:
        plugin = validate_scheduler_plugin("backend default", default)
        label = f"{plugin.name!r} (the backend default)"
    else:
        return fallback()
    _check_kind(plugin, label, other, wanted)
    return plugin


def resolve_one_qubit_scheduler_plugin(
    backend_name: str | None = None, plugin_name: str | None = None
) -> OneQubitSchedulerPlugin:
    """The 1-qubit scheduler plugin for a run on backend ``backend_name``.

    An explicit ``plugin_name`` wins, then the backend's
    ``default_one_qubit_scheduler_plugin``, then ``resource-conflict-1q``.
    ``backend_name`` defaults to the deployment's default backend.

    Raises:
        SchedulerRegistrationError: The plugin declares that it plans 2-qubit requests.
    """
    default = None
    if plugin_name is None:
        default = backend_class(backend_name).default_one_qubit_scheduler_plugin()
    plugin = _resolve(
        plugin_name,
        default,
        ResourceConflictOneQubitScheduler,
        TwoQubitScheduleInput,
        "1-qubit",
    )
    return cast("OneQubitSchedulerPlugin", plugin)


def resolve_two_qubit_scheduler_plugin(
    backend_name: str | None = None, plugin_name: str | None = None
) -> TwoQubitSchedulerPlugin:
    """The 2-qubit scheduler plugin for a run on backend ``backend_name``.

    An explicit ``plugin_name`` wins, then the backend's
    ``default_two_qubit_scheduler_plugin``, then ``resource-conflict-2q``.
    ``backend_name`` defaults to the deployment's default backend.

    Raises:
        SchedulerRegistrationError: The plugin declares that it plans 1-qubit requests.
    """
    default = None
    if plugin_name is None:
        default = backend_class(backend_name).default_two_qubit_scheduler_plugin()
    plugin = _resolve(
        plugin_name,
        default,
        ResourceConflictTwoQubitScheduler,
        OneQubitScheduleInput,
        "2-qubit",
    )
    return cast("TwoQubitSchedulerPlugin", plugin)
