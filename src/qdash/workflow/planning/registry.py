"""Registry of the target planners that select the targets of a scheduled workflow step.

A target planner implements ``TargetPlanner`` from ``qdash.plugin_sdk``: a str ``name``, a
frozenset of str ``supported_kinds`` and a ``plan(request)`` method. Planners come from these
sources in increasing precedence:

1. The built-in ``identity`` planner, which selects every candidate as it is.
2. The ``TargetPlannerSpec`` entries of installed ``qdash.plugins`` plugins (see
   ``qdash.common.plugins``). None may claim a built-in name, and no two may claim the
   same name.
3. An in-process :func:`register_target_planner` call, which replaces a plugin's planner of
   the same name.

A ``TargetPlannerSpec`` target names a planner instance, a class that builds one without
arguments, or such a factory. A class or factory that takes a ``config`` parameter by keyword
receives the plugin's ``plugins.yaml`` ``config``, validated into its ``config_schema`` (see
``qdash.common.plugins.targets``). Listing the planners imports no target module; a module is
imported only when its planner is requested. :func:`resolve_target_planner` picks the planner
of a step: the one it names, else its backend's ``default_target_planner``, else
``identity``.
"""

from __future__ import annotations

import re
import threading
import typing
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, cast

from qdash.common.plugins import PluginConfigError, iter_target_planner_specs, plugin_origin
from qdash.common.plugins.targets import call_with_config
from qdash.plugin_sdk import IdentityTargetPlanner, TargetPlanner
from qdash.workflow.backends.registry import (
    AdapterSpec,
    BackendRegistrationError,
    backend_class,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from qdash.plugin_sdk import BaseBackend, PluginSpec, TargetPlanKind

_NAME_PATTERN: Final = re.compile(r"^[a-z][a-z0-9]*(?:[-_][a-z0-9]+)*$")

# Guards the registrations so registration and discovery may run on different threads.
_registry_lock = threading.Lock()


class TargetPlannerRegistrationError(ValueError):
    """A target planner name or target violates the target planner contract."""


@dataclass(frozen=True)
class _PluginSource:
    """Where a target planner name's target comes from."""

    name: str
    origin: str
    load: Callable[[], object]
    plugin: PluginSpec | None = None
    """The ``qdash.plugins`` plugin that contributes the planner, whose config it gets."""


def validate_target_planner_name(name: str) -> str:
    """Return ``name`` if it is a valid planner name.

    Raises ``TargetPlannerRegistrationError`` otherwise.

    A name is lowercase letters and digits in words joined by ``-`` or ``_``, starting with
    a letter, such as ``my-lab-cr``.
    """
    if not isinstance(name, str) or _NAME_PATTERN.fullmatch(name) is None:
        msg = (
            f"Invalid target planner name {name!r}: use lowercase words joined by '-' "
            "or '_', such as 'my-lab-cr'"
        )
        raise TargetPlannerRegistrationError(msg)
    return name


def _spec_sources() -> dict[str, _PluginSource]:
    """Return a source for each planner a ``qdash.plugins`` plugin contributes.

    No target is imported. A name two plugins claim is rejected.
    """
    sources: dict[str, _PluginSource] = {}
    for plugin, planner in iter_target_planner_specs():
        name = planner.name
        origin = f"{plugin_origin(plugin)} target planner spec"
        claimed = sources.get(name)
        if claimed is not None:
            msg = f"Target planner {name!r} is claimed by the {claimed.origin} and the {origin}"
            raise TargetPlannerRegistrationError(msg)
        module, _, attribute = planner.target.partition(":")
        target = AdapterSpec(module=module, attribute=attribute)
        sources[name] = _PluginSource(name=name, origin=origin, load=target.load, plugin=plugin)
    return sources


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
    factory (with ``plugin_spec``'s validated ``plugins.yaml`` config).

    Raises:
        TargetPlannerRegistrationError: ``target`` is not a target planner and builds none, or
            the plugin's config is rejected by its ``config_schema``.
    """
    planner = target
    if not _is_target_planner(planner) and callable(planner):
        try:
            planner = planner() if plugin_spec is None else call_with_config(plugin_spec, planner)
        except PluginConfigError as e:
            msg = f"Target planner {name!r} cannot be built: {e}"
            raise TargetPlannerRegistrationError(msg) from None
        except TypeError as e:
            msg = f"Target planner {name!r} target {target!r} cannot be built without arguments"
            raise TargetPlannerRegistrationError(msg) from e
    if not _is_target_planner(planner):
        msg = (
            f"Target planner {name!r} target {target!r} is not a target planner: it needs a "
            "str 'name', a frozenset of str 'supported_kinds' and a 'plan(request)' method"
        )
        raise TargetPlannerRegistrationError(msg)
    return cast("TargetPlanner", planner)


def register_target_planner(
    name: str, target: TargetPlannerTarget, *, overwrite: bool = False
) -> None:
    """Register a target planner under ``name`` for this process.

    Deployments add a planner by installing a ``qdash.plugins`` plugin that contributes it;
    this is for tests and code that embeds QDash. It replaces a plugin's planner of the same
    name, never a built-in one, and an existing registration only with ``overwrite=True``.
    """
    validate_target_planner_name(name)
    if name in _BUILTIN_TARGET_PLANNERS:
        msg = f"Target planner {name!r} is built in and cannot be replaced"
        raise TargetPlannerRegistrationError(msg)
    if _is_target_planner(target) or not callable(target):
        validate_target_planner(name, target)
    with _registry_lock:
        if name in _registered_planners and not overwrite:
            msg = (
                f"Target planner {name!r} is already registered; pass overwrite=True to replace it"
            )
            raise TargetPlannerRegistrationError(msg)
        _registered_planners[name] = target


def _target_planner_sources() -> dict[str, _PluginSource]:
    sources = {
        name: _PluginSource(name=name, origin="built-in target planner", load=lambda f=factory: f)
        for name, factory in _BUILTIN_TARGET_PLANNERS.items()
    }
    for name, source in _spec_sources().items():
        if name in _BUILTIN_TARGET_PLANNERS:
            msg = f"Target planner {name!r} is built in; the {source.origin} cannot claim it"
            raise TargetPlannerRegistrationError(msg)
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
    except (TargetPlannerRegistrationError, BackendRegistrationError) as e:
        msg = f"{e} (from {source.origin})"
        raise TargetPlannerRegistrationError(msg) from e


def get_target_planner(name: str) -> TargetPlanner:
    """Build the target planner registered as ``name``.

    Raises:
        ValueError: No planner has that name.
        TargetPlannerRegistrationError: The name's target is not a target planner.
        ImportError: The planner's module cannot be imported.
    """
    sources = _target_planner_sources()
    source = sources.get(name)
    if source is None:
        known = ", ".join(repr(n) for n in _ordered_planner_names(sources))
        msg = f"Unknown target planner {name!r}. Known target planners: {known}."
        raise ValueError(msg)
    return _load_target_planner(source)


def _ordered_planner_names(sources: Mapping[str, _PluginSource]) -> list[str]:
    return [*_BUILTIN_TARGET_PLANNERS, *sorted(sources.keys() - _BUILTIN_TARGET_PLANNERS.keys())]


def list_target_planners() -> list[str]:
    """The built-in planner names, then every other planner name, sorted.

    Planner targets are listed without importing their modules.
    """
    return _ordered_planner_names(_target_planner_sources())


def resolve_target_planner(
    kind: TargetPlanKind,
    planner_name: str | None = None,
    *,
    backend: type[BaseBackend] | BaseBackend | str | None = None,
) -> TargetPlanner:
    """The target planner of a scheduled workflow step of ``kind``.

    An explicit ``planner_name`` wins, looked up as :func:`get_target_planner` does (a
    registration, then a plugin's ``TargetPlannerSpec``, then a built-in planner). Without
    one, ``backend`` (a backend class, an instance, or a backend name) is asked for its
    ``default_target_planner(kind)``; without a backend, or when it has none, the step
    gets the ``identity`` planner.

    Raises:
        ValueError: No planner has ``planner_name``.
        TargetPlannerRegistrationError: The planner named, or the backend's default, is not a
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
        raise TargetPlannerRegistrationError(msg)
    return planner
