"""Registry of the scheduler plugins that plan parallel calibration rounds.

A scheduler plugin implements ``OneQubitSchedulerPlugin`` or ``TwoQubitSchedulerPlugin``
from ``qdash.plugin_sdk``. Plugins come from these sources in increasing precedence:

1. The built-in generic plugins ``resource-conflict-1q`` and ``resource-conflict-2q``,
   which plan from the backend's ``WiringIR``.
2. The ``SchedulerSpec`` entries of installed ``qdash.plugins`` plugins (see
   ``qdash.common.plugins``). None may claim a built-in name, and no two may claim the
   same name. A spec of kind ``"target_planner"`` is only a target planner (below).
3. An in-process :func:`register_scheduler_plugin` call, which replaces a plugin's
   scheduler of the same name.

A ``SchedulerSpec`` target names a plugin instance, a class that builds one without
arguments, or such a factory. A class or factory that takes a ``config`` parameter by keyword
receives the plugin's ``plugins.yaml`` ``config``, validated into its ``config_schema`` (see
``qdash.common.plugins.targets``). Listing the plugins imports no target module; a module is
imported only when its plugin is requested.

Workflow Core V2 asks a ``TargetPlanner`` instead (:func:`get_target_planner`): the built-in
``identity`` planner, a ``SchedulerSpec`` whose target is a ``TargetPlanner`` (one with a
str ``name``, a frozenset of str ``supported_kinds`` and a ``plan(request)`` method), and
:func:`register_target_planner` registrations, which replace a plugin's of the same name.
:func:`resolve_target_planner` picks the planner of a step: the one it names, else its
backend's ``default_target_planner``, else ``identity``.
"""

from __future__ import annotations

import inspect
import re
import threading
import typing
from dataclasses import dataclass
from types import SimpleNamespace
from typing import TYPE_CHECKING, Final, cast

from qdash.common.plugins import PluginConfigError, iter_scheduler_specs, plugin_origin
from qdash.common.plugins.targets import call_with_config
from qdash.plugin_sdk import (
    IdentityTargetPlanner,
    OneQubitScheduleInput,
    OneQubitSchedulerPlugin,
    ResourceConflictOneQubitScheduler,
    ResourceConflictTwoQubitScheduler,
    SchedulePlan,
    TargetPlanner,
    TwoQubitScheduleInput,
    TwoQubitSchedulerPlugin,
)
from qdash.workflow.backends.registry import (
    AdapterSpec,
    BackendRegistrationError,
    backend_class,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from qdash.plugin_sdk import BaseBackend, PluginSpec, TargetPlanKind

SchedulerPlugin = OneQubitSchedulerPlugin | TwoQubitSchedulerPlugin
"""A plugin that plans 1-qubit or 2-qubit rounds."""

SchedulerPluginTarget = SchedulerPlugin | typing.Callable[[], SchedulerPlugin]
"""A plugin instance, or a class or factory that builds one without arguments."""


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
    plugin: PluginSpec | None = None
    """The ``qdash.plugins`` plugin that contributes the scheduler, whose config it gets."""
    target_planner: bool = False
    """Whether its ``SchedulerSpec`` declares a target planner, never a V1 scheduler plugin."""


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
    # A target planner (anything declaring supported_kinds, well formed or not) plans V2
    # steps, never V1 rounds, though it has a name and a plan method too.
    return (
        not isinstance(target, type)
        and isinstance(getattr(target, "name", None), str)
        and callable(getattr(target, "plan", None))
        and not hasattr(target, "supported_kinds")
    )


def validate_scheduler_plugin(
    name: str, target: object, *, plugin_spec: PluginSpec | None = None
) -> SchedulerPlugin:
    """Return the plugin ``target`` stands for, building it when it is a class or factory.

    With ``plugin_spec``, a class or factory taking a ``config`` parameter by keyword is
    built with that plugin's validated ``plugins.yaml`` config.

    Raises:
        SchedulerRegistrationError: ``target`` is not a plugin and builds none, or the
            plugin's config is rejected by its ``config_schema``.
    """
    plugin = target
    if not _is_plugin(plugin) and callable(plugin):
        try:
            plugin = plugin() if plugin_spec is None else call_with_config(plugin_spec, plugin)
        except PluginConfigError as e:
            # The config error quotes no config value; drop the chain so nothing else does.
            msg = f"Scheduler plugin {name!r} cannot be built: {e}"
            raise SchedulerRegistrationError(msg) from None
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

    Deployments add a plugin by installing a ``qdash.plugins`` plugin that contributes it;
    this is for tests and code that embeds QDash. A registration replaces a plugin's
    scheduler of the same name. Built-in names cannot be replaced, and an existing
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


def _spec_sources() -> dict[str, _PluginSource]:
    """Return a source for each scheduler a ``qdash.plugins`` plugin contributes.

    No target is imported. A built-in name, or a name two plugins claim, is rejected.
    """
    sources: dict[str, _PluginSource] = {}
    for plugin, scheduler in iter_scheduler_specs():
        name = scheduler.name
        origin = f"{plugin_origin(plugin)} scheduler spec"
        if name in _BUILTIN_PLUGINS:
            msg = f"Scheduler plugin {name!r} is built in; the {origin} cannot claim it"
            raise SchedulerRegistrationError(msg)
        claimed = sources.get(name)
        if claimed is not None:
            msg = f"Scheduler plugin {name!r} is claimed by the {claimed.origin} and the {origin}"
            raise SchedulerRegistrationError(msg)
        module, _, attribute = scheduler.target.partition(":")
        target = AdapterSpec(module=module, attribute=attribute)
        sources[name] = _PluginSource(
            name=name,
            origin=origin,
            load=target.load,
            plugin=plugin,
            target_planner=scheduler.kind == "target_planner",
        )
    return sources


def _plugin_sources() -> dict[str, _PluginSource]:
    sources = {
        name: _PluginSource(name=name, origin="built-in plugin", load=lambda f=factory: f)
        for name, factory in _BUILTIN_PLUGINS.items()
    }
    # A spec declared a target planner plans V2 steps only: it is no V1 scheduler plugin.
    sources.update(
        (name, source) for name, source in _spec_sources().items() if not source.target_planner
    )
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

    Plugin targets are listed without importing their modules.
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
        plugin = validate_scheduler_plugin(name, source.load(), plugin_spec=source.plugin)
    except ImportError as e:
        msg = f"Scheduler plugin {name!r} could not be imported from {source.origin}"
        raise ImportError(msg) from e
    except (SchedulerRegistrationError, BackendRegistrationError) as e:
        msg = f"{e} (from {source.origin})"
        raise SchedulerRegistrationError(msg) from e
    return plugin, source.origin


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


# --- Target planners (Workflow Core V2) --------------------------------------------------

TargetPlannerTarget = TargetPlanner | typing.Callable[[], TargetPlanner]
"""A target planner instance, or a class or factory that builds one without arguments."""

DEFAULT_TARGET_PLANNER: Final = IdentityTargetPlanner.name

_BUILTIN_TARGET_PLANNERS: Final[Mapping[str, Callable[[], TargetPlanner]]] = {
    DEFAULT_TARGET_PLANNER: IdentityTargetPlanner,
}

_registered_planners: dict[str, TargetPlannerTarget] = {}


def _is_target_planner(target: object) -> bool:
    kinds = getattr(target, "supported_kinds", None)
    return (
        not isinstance(target, type)
        and isinstance(getattr(target, "name", None), str)
        and isinstance(kinds, frozenset)
        and all(isinstance(kind, str) for kind in kinds)
        and callable(getattr(target, "plan", None))
    )


def validate_target_planner(
    name: str, target: object, *, plugin_spec: PluginSpec | None = None
) -> TargetPlanner:
    """Return the target planner ``target`` stands for, building it when it is a class or
    factory (with ``plugin_spec``'s validated config, as for a scheduler plugin).

    Raises:
        SchedulerRegistrationError: ``target`` is not a target planner and builds none, or
            the plugin's config is rejected by its ``config_schema``.
    """
    planner = target
    if not _is_target_planner(planner) and callable(planner):
        try:
            planner = planner() if plugin_spec is None else call_with_config(plugin_spec, planner)
        except PluginConfigError as e:
            msg = f"Target planner {name!r} cannot be built: {e}"
            raise SchedulerRegistrationError(msg) from None
        except TypeError as e:
            msg = f"Target planner {name!r} target {target!r} cannot be built without arguments"
            raise SchedulerRegistrationError(msg) from e
    if not _is_target_planner(planner):
        msg = (
            f"Target planner {name!r} target {target!r} is not a target planner: it needs a "
            "str 'name', a frozenset of str 'supported_kinds' and a 'plan(request)' method"
        )
        raise SchedulerRegistrationError(msg)
    return cast("TargetPlanner", planner)


def register_target_planner(
    name: str, target: TargetPlannerTarget, *, overwrite: bool = False
) -> None:
    """Register a target planner under ``name`` for this process.

    As :func:`register_scheduler_plugin`: for tests and code that embeds QDash; it replaces
    a plugin's planner of the same name, never a built-in one, and an existing registration
    only with ``overwrite=True``.
    """
    validate_scheduler_plugin_name(name)
    if name in _BUILTIN_TARGET_PLANNERS:
        msg = f"Target planner {name!r} is built in and cannot be replaced"
        raise SchedulerRegistrationError(msg)
    if _is_target_planner(target) or not callable(target):
        validate_target_planner(name, target)
    with _registry_lock:
        if name in _registered_planners and not overwrite:
            msg = (
                f"Target planner {name!r} is already registered; pass overwrite=True to replace it"
            )
            raise SchedulerRegistrationError(msg)
        _registered_planners[name] = target


def _target_planner_sources() -> dict[str, _PluginSource]:
    sources = {
        name: _PluginSource(name=name, origin="built-in target planner", load=lambda f=factory: f)
        for name, factory in _BUILTIN_TARGET_PLANNERS.items()
    }
    for name, source in _spec_sources().items():
        if name in _BUILTIN_TARGET_PLANNERS:
            msg = f"Target planner {name!r} is built in; the {source.origin} cannot claim it"
            raise SchedulerRegistrationError(msg)
        sources[name] = source
    with _registry_lock:
        registered = dict(_registered_planners)
    for name, target in registered.items():
        sources[name] = _PluginSource(
            name=name, origin="register_target_planner()", load=lambda t=target: t
        )
    return sources


def _load_target_planner(source: _PluginSource) -> TargetPlanner:
    try:
        return validate_target_planner(source.name, source.load(), plugin_spec=source.plugin)
    except ImportError as e:
        msg = f"Target planner {source.name!r} could not be imported from {source.origin}"
        raise ImportError(msg) from e
    except (SchedulerRegistrationError, BackendRegistrationError) as e:
        msg = f"{e} (from {source.origin})"
        raise SchedulerRegistrationError(msg) from e


def get_target_planner(name: str) -> TargetPlanner:
    """Build the target planner registered as ``name``.

    Raises:
        ValueError: No planner, nor any scheduler plugin, has that name.
        SchedulerRegistrationError: The name's target is not a target planner (a 1-qubit or
            2-qubit scheduler plugin, say).
        ImportError: The planner's module cannot be imported.
    """
    sources = _target_planner_sources()
    source = sources.get(name)
    if source is None:
        # Listed without importing them: some may be 1-qubit or 2-qubit scheduler plugins.
        known = ", ".join(repr(n) for n in _ordered_planner_names(sources))
        msg = f"Unknown target planner {name!r}. Known planner and scheduler names: {known}."
        raise ValueError(msg)
    return _load_target_planner(source)


def _ordered_planner_names(sources: Mapping[str, _PluginSource]) -> list[str]:
    return [*_BUILTIN_TARGET_PLANNERS, *sorted(sources.keys() - _BUILTIN_TARGET_PLANNERS.keys())]


def list_target_planners() -> list[str]:
    """The built-in planner names, then every other name whose target is a planner, sorted.

    Unlike :func:`available_scheduler_plugins`, this imports each scheduler spec's module,
    since only a loaded target tells a planner from a 1-qubit or 2-qubit scheduler plugin.

    Raises:
        ImportError: A scheduler spec's module cannot be imported.
        SchedulerRegistrationError: A target is neither a planner nor a scheduler plugin,
            or its config is rejected.
    """
    sources = _target_planner_sources()
    planners = list(_BUILTIN_TARGET_PLANNERS)
    for name in _ordered_planner_names(sources)[len(planners) :]:
        source = sources[name]
        try:
            _load_target_planner(source)
        except SchedulerRegistrationError:
            if _is_scheduler_plugin(source):
                continue
            raise
        planners.append(name)
    return planners


def _is_scheduler_plugin(source: _PluginSource) -> bool:
    """Whether ``source`` builds a 1-qubit or 2-qubit scheduler plugin (not a planner)."""
    try:
        validate_scheduler_plugin(source.name, source.load(), plugin_spec=source.plugin)
    except SchedulerRegistrationError:
        return False
    return True


def resolve_target_planner(
    kind: TargetPlanKind,
    planner_name: str | None = None,
    *,
    backend: type[BaseBackend] | BaseBackend | str | None = None,
) -> TargetPlanner:
    """The target planner of a Workflow Core V2 step of ``kind``.

    An explicit ``planner_name`` wins, looked up as :func:`get_target_planner` does (a
    registration, then a plugin's ``SchedulerSpec``, then a built-in planner). Without
    one, ``backend`` (a backend class, an instance, or a backend name) is asked for its
    ``default_target_planner(kind)``; without a backend, or when it has none, the step
    gets the ``identity`` planner.

    Raises:
        ValueError: No planner has ``planner_name``.
        SchedulerRegistrationError: The planner named, or the backend's default, is not a
            target planner or does not plan steps of ``kind``.
        ImportError: The named planner's module cannot be imported.
    """
    if planner_name is not None:
        planner = get_target_planner(planner_name)
        label = f"{planner_name!r}"
    else:
        default = None
        if backend is not None:
            owner = backend_class(backend) if isinstance(backend, str) else backend
            default = owner.default_target_planner(kind)
        if default is None:
            planner: TargetPlanner = IdentityTargetPlanner()
            label = f"{planner.name!r} (the default)"
        else:
            planner = validate_target_planner("backend default", default)
            label = f"{planner.name!r} (the backend default)"
    if kind not in planner.supported_kinds:
        msg = f"Target planner {label} does not plan {kind!r} steps"
        raise SchedulerRegistrationError(msg)
    return planner
