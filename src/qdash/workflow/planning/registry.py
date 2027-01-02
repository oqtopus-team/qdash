"""Registry of what a scheduled workflow step names: target planners and scheduling policies.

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
of a step: the one it names, else the one its backend's ``BackendManifest`` names in
``default_target_planners``, else ``identity``.

A scheduling policy implements ``SchedulingPolicy`` from ``qdash.plugin_sdk``: a str ``name`` and a
``select(ready, context)`` method. The built-in ones (``qdash.common.scheduling_policies``), a
plugin's ``SchedulingPolicySpec`` entries and :func:`register_scheduling_policy` calls come in
the same order, under the same rules. :func:`resolve_scheduling_policy` gives the
``qdash.workflow.core`` policy the scheduler runs, whichever of them it is.
"""

from __future__ import annotations

import re
import threading
import typing
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, cast

from qdash.common.plugins import (
    PluginConfigError,
    iter_scheduling_policy_specs,
    iter_target_planner_specs,
    plugin_origin,
)
from qdash.common.plugins.manifests import get_backend_manifest
from qdash.common.plugins.targets import call_with_config
from qdash.common.scheduling_policies import (
    BUILTIN_SCHEDULING_POLICIES,
    MUX_FIRST,
    ROUND,
    SERIAL,
    WAVEFRONT,
)
from qdash.plugin_sdk import IdentityTargetPlanner, SchedulingPolicy, TargetPlanner
from qdash.workflow.backends.registry import AdapterSpec, BackendRegistrationError
from qdash.workflow.core.policy import (
    BatchPolicy,
    MuxFirstPolicy,
    PluginPolicy,
    RoundPolicy,
    SerialPolicy,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from qdash.plugin_sdk import BaseBackend, PluginSpec, TargetPlanKind
    from qdash.workflow.core.policy import Policy

_NAME_PATTERN: Final = re.compile(r"^[a-z][a-z0-9]*(?:[-_][a-z0-9]+)*$")

# Guards the registrations so registration and discovery may run on different threads.
_registry_lock = threading.Lock()


class TargetPlannerRegistrationError(ValueError):
    """A target planner name or target violates the target planner contract."""


class SchedulingPolicyRegistrationError(ValueError):
    """A scheduling policy name or target violates the scheduling policy contract."""


@dataclass(frozen=True)
class _PluginSource:
    """Where the target of a target planner's or scheduling policy's name comes from."""

    name: str
    origin: str
    load: Callable[[], object]
    plugin: PluginSpec | None = None
    """The ``qdash.plugins`` plugin that contributes it, whose config it gets."""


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
        TargetPlannerRegistrationError: ``target`` is not a target planner and builds none, the
            planner has another ``name``, or the plugin's config is rejected by its
            ``config_schema``.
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
    found = cast("TargetPlanner", planner)
    if found.name != name:
        # The API knows a planner by its registered name only. Under another name, such as an
        # alias of ``identity``, its preview would split a run where the worker does not.
        msg = (
            f"Target planner {name!r} target {target!r} builds a planner named {found.name!r}; "
            "register a planner under its own name"
        )
        raise TargetPlannerRegistrationError(msg)
    return found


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
        TargetPlannerRegistrationError: The name's target is not a target planner of that name.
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

    An explicit ``planner_name`` wins. Without one, the manifest of ``backend`` (a backend
    class, an instance, or a backend name) names it in ``default_target_planners``; without a
    backend, a manifest or an entry for ``kind``, the step gets the ``identity`` planner. The
    manifest is the one the API previews from (``qdash.common.plugins.manifests``). Either name
    is looked up as :func:`get_target_planner` does.

    Raises:
        ValueError: No planner has the name, or two plugins publish the backend's manifest.
        PluginCompatibilityError: The backend's manifest needs an incompatible SDK.
        TargetPlannerRegistrationError: The planner is not a target planner or does not plan
            steps of ``kind``.
        ImportError: The planner's module cannot be imported.
    """
    if planner_name is None and backend is not None:
        manifest = get_backend_manifest(backend if isinstance(backend, str) else backend.name)
        planner_name = manifest.default_target_planners.get(kind)
    name = DEFAULT_TARGET_PLANNER if planner_name is None else planner_name
    planner = get_target_planner(name)
    if kind not in planner.supported_kinds:
        msg = f"Target planner {name!r} does not plan {kind!r} steps"
        raise TargetPlannerRegistrationError(msg)
    return planner


SchedulingPolicyTarget = SchedulingPolicy | typing.Callable[[], SchedulingPolicy]
"""A scheduling policy instance, or a class or factory that builds one without arguments."""

_BUILTIN_SCHEDULING_POLICIES: Final[Mapping[str, Callable[[], Policy]]] = {
    WAVEFRONT: BatchPolicy,
    SERIAL: SerialPolicy,
    MUX_FIRST: MuxFirstPolicy,
    ROUND: RoundPolicy,
}

_registered_policies: dict[str, SchedulingPolicyTarget] = {}


def _is_scheduling_policy(target: object) -> bool:
    return (
        not isinstance(target, type)
        and isinstance(getattr(target, "name", None), str)
        and callable(getattr(target, "select", None))
    )


def validate_scheduling_policy(
    name: str, target: object, *, plugin_spec: PluginSpec | None = None
) -> SchedulingPolicy:
    """Return the scheduling policy ``target`` stands for, building it when it is a class or
    factory (with ``plugin_spec``'s validated ``plugins.yaml`` config).

    Raises:
        SchedulingPolicyRegistrationError: ``target`` is not a scheduling policy and builds
            none, or the plugin's config is rejected by its ``config_schema``.
    """
    policy = target
    if not _is_scheduling_policy(policy) and callable(policy):
        try:
            policy = policy() if plugin_spec is None else call_with_config(plugin_spec, policy)
        except PluginConfigError as e:
            msg = f"Scheduling policy {name!r} cannot be built: {e}"
            raise SchedulingPolicyRegistrationError(msg) from None
        except TypeError as e:
            msg = f"Scheduling policy {name!r} target {target!r} cannot be built without arguments"
            raise SchedulingPolicyRegistrationError(msg) from e
    if not _is_scheduling_policy(policy):
        msg = (
            f"Scheduling policy {name!r} target {target!r} is not a scheduling policy: it needs "
            "a str 'name' and a 'select(ready, context)' method"
        )
        raise SchedulingPolicyRegistrationError(msg)
    return cast("SchedulingPolicy", policy)


def register_scheduling_policy(
    name: str, target: SchedulingPolicyTarget, *, overwrite: bool = False
) -> None:
    """Register a scheduling policy under ``name`` for this process, for tests and code that
    embeds QDash; a deployment installs a plugin that contributes it.

    It replaces a plugin's policy of the same name, never a built-in one, and an existing
    registration only with ``overwrite=True``.
    """
    if not isinstance(name, str) or _NAME_PATTERN.fullmatch(name) is None:
        msg = (
            f"Invalid scheduling policy name {name!r}: use lowercase words joined by '-' "
            "or '_', such as 'my-lab-order'"
        )
        raise SchedulingPolicyRegistrationError(msg)
    if name in BUILTIN_SCHEDULING_POLICIES:
        msg = f"Scheduling policy {name!r} is built in and cannot be replaced"
        raise SchedulingPolicyRegistrationError(msg)
    if _is_scheduling_policy(target) or not callable(target):
        validate_scheduling_policy(name, target)
    with _registry_lock:
        if name in _registered_policies and not overwrite:
            msg = (
                f"Scheduling policy {name!r} is already registered; pass overwrite=True to "
                "replace it"
            )
            raise SchedulingPolicyRegistrationError(msg)
        _registered_policies[name] = target


def _scheduling_policy_sources() -> dict[str, _PluginSource]:
    """A source for each policy that is not built in; no target is imported."""
    sources: dict[str, _PluginSource] = {}
    for plugin, spec in iter_scheduling_policy_specs():
        name, origin = spec.name, f"{plugin_origin(plugin)} scheduling policy spec"
        if name in BUILTIN_SCHEDULING_POLICIES:
            msg = f"Scheduling policy {name!r} is built in; the {origin} cannot claim it"
            raise SchedulingPolicyRegistrationError(msg)
        if name in sources:
            msg = (
                f"Scheduling policy {name!r} is claimed by the {sources[name].origin} and the "
                f"{origin}"
            )
            raise SchedulingPolicyRegistrationError(msg)
        module, _, attribute = spec.target.partition(":")
        target = AdapterSpec(module=module, attribute=attribute)
        sources[name] = _PluginSource(name=name, origin=origin, load=target.load, plugin=plugin)
    with _registry_lock:
        registered = dict(_registered_policies)
    for name, target in registered.items():
        sources[name] = _PluginSource(
            name=name, origin="register_scheduling_policy()", load=lambda t=target: t
        )
    return sources


def list_scheduling_policies() -> list[str]:
    """The built-in policy names, the default first, then every other one, sorted. No target
    is imported."""
    return [*BUILTIN_SCHEDULING_POLICIES, *sorted(_scheduling_policy_sources())]


def resolve_scheduling_policy(name: str) -> Policy:
    """A scheduler policy of the scheduling policy ``name``, built for one run.

    Raises:
        ValueError: No policy has that name.
        SchedulingPolicyRegistrationError: The name's target is not a scheduling policy.
        ImportError: The policy's module cannot be imported.
    """
    builtin = _BUILTIN_SCHEDULING_POLICIES.get(name)
    if builtin is not None:
        return builtin()
    source = _scheduling_policy_sources().get(name)
    if source is None:
        known = ", ".join(repr(n) for n in list_scheduling_policies())
        msg = f"Unknown scheduling policy {name!r}. Known scheduling policies: {known}."
        raise ValueError(msg)
    try:
        policy = validate_scheduling_policy(name, source.load(), plugin_spec=source.plugin)
    except ImportError as e:
        msg = f"Scheduling policy {name!r} could not be imported from {source.origin}"
        raise ImportError(msg) from e
    except (SchedulingPolicyRegistrationError, BackendRegistrationError) as e:
        msg = f"{e} (from {source.origin})"
        raise SchedulingPolicyRegistrationError(msg) from e
    return PluginPolicy(policy)
