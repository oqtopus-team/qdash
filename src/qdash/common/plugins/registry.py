"""Registry of the plugins that publish a ``PluginSpec``.

A plugin publishes one :class:`~qdash.plugin_sdk.PluginSpec` through a ``qdash.plugins``
entry point named after the spec's ``id``, such as ``my-lab = "my_lab.plugin:PLUGIN"``. The
entry point names a ``PluginSpec`` instance or a callable that returns one without
arguments. An in-process :func:`register_plugin` call replaces an entry point of the same id.

``qdash.plugins`` is the only entry point group QDash reads. The subsystem registries read the
specs from here: backends (``qdash.workflow.backends.registry``), manifests
(``qdash.common.plugins.manifests``), task modules (``qdash.workflow.calibtasks.loader`` and
``qdash.api.lib.task_catalog.plugins``, through ``qdash.common.plugins.task_sources``),
target planners and scheduling policies (``qdash.workflow.planning.registry``), hooks, before-hooks and exporters
(``qdash.common.plugins.events``), API routes (``qdash.api.app.plugin_routes``), and task
knowledge (``qdash.datamodel.task_knowledge``).

A plugin that ``plugins.yaml`` disables (``plugins: {<id>: {enabled: false}}``) is left out of
every lookup unless the caller passes ``include_disabled=True``; without it, the entry point is
not loaded at all. Diagnostics describe a disabled plugin with :func:`discover_disabled_plugins`,
which never loads its entry point, so disabling a broken plugin stops its module from running.

Loading a spec imports only the module that defines it; the targets it names are imported by
their subsystems when used. Loaded entry points are cached until
:func:`clear_plugin_registry_cache`. This module is imported by the API and the worker, so
it depends on nothing but the plugin SDK and the deployment configuration.
"""

from __future__ import annotations

import logging
import os
import threading
from collections import defaultdict
from dataclasses import dataclass, field
from importlib.metadata import EntryPoint, entry_points
from typing import Final

from qdash.common.config.plugins import is_plugin_enabled
from qdash.common.plugins.errors import (
    PluginError,
    PluginImportError,
    PluginTargetError,
    describe_error,
    missing_module_name,
)
from qdash.plugin_sdk import (
    PLUGIN_SDK_API_VERSION,
    AgentToolSpec,
    ApiRouteSpec,
    BackendSpec,
    BeforeHookSpec,
    ExporterSpec,
    HookSpec,
    KnowledgeSpec,
    PluginCompatibilityError,
    PluginSpec,
    SchedulingPolicySpec,
    TargetPlannerSpec,
    TaskSpec,
)
from qdash.plugin_sdk.compatibility import check_sdk_api_compatibility, parse_semver

__all__ = [
    "PLUGIN_ENTRY_POINT_GROUP",
    "PluginLoadError",
    "PluginRegistrationError",
    "clear_plugin_registry_cache",
    "discover_plugins",
    "discover_plugins_with_errors",
    "get_plugin",
    "installed_plugin_ids",
    "iter_agent_tool_specs",
    "iter_backend_specs",
    "iter_before_hook_specs",
    "iter_exporter_specs",
    "iter_hook_specs",
    "iter_knowledge_specs",
    "iter_route_specs",
    "iter_scheduling_policy_specs",
    "iter_target_planner_specs",
    "iter_task_specs",
    "plugin_distribution_version",
    "plugin_origin",
    "plugin_source",
    "register_plugin",
    "unregister_plugin",
]

PLUGIN_ENTRY_POINT_GROUP: Final[str] = "qdash.plugins"
"""The entry point group through which an installed package publishes its ``PluginSpec``."""

_registered: dict[str, PluginSpec] = {}
# Guards _registered so registration and discovery may run on different threads.
_registry_lock = threading.Lock()


def _renew_lock_after_fork() -> None:
    """Replace a lock that another parent thread may have held during the fork."""
    global _registry_lock
    _registry_lock = threading.Lock()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_renew_lock_after_fork)

logger = logging.getLogger(__name__)

_reported_load_errors: set[tuple[str, str]] = set()
"""The ``(plugin id, error)`` pairs already logged, so a broken plugin warns once."""


@dataclass
class _DiscoveryCache:
    """What discovery found, guarded by ``_registry_lock``: the entry points claiming each
    plugin id, the specs loaded from them, and their origins (claimed ids only).

    A lookup reads ``generation`` with what it needs, computes a miss outside the lock, and
    stores the result only if ``generation`` is unchanged; a clear resets everything and
    bumps it at once, so nothing read before a clear is ever kept after it.
    """

    generation: int = 0
    claims: dict[str, tuple[EntryPoint, ...]] | None = None
    specs: dict[str, PluginSpec] = field(default_factory=dict)
    origins: dict[str, str] = field(default_factory=dict)


_discovery = _DiscoveryCache()


@dataclass(frozen=True)
class _Snapshot:
    """The entry points claiming each plugin id, as discovered in one cache ``generation``.

    An operation that looks up several things takes one snapshot and passes it on, so every
    step sees the same entry points even when the cache is cleared in between.
    """

    claims: dict[str, tuple[EntryPoint, ...]]
    generation: int

    def _is_current(self) -> bool:
        """Whether the cache still holds this generation; the caller holds the lock."""
        return _discovery.generation == self.generation

    def cached_spec(self, plugin_id: str) -> PluginSpec | None:
        with _registry_lock:
            return _discovery.specs.get(plugin_id) if self._is_current() else None

    def cached_origin(self, plugin_id: str) -> str | None:
        with _registry_lock:
            return _discovery.origins.get(plugin_id) if self._is_current() else None

    def keep_spec(self, plugin_id: str, spec: PluginSpec) -> None:
        """Cache ``spec`` for ``plugin_id``, unless the cache was cleared since."""
        with _registry_lock:
            if self._is_current():
                _discovery.specs[plugin_id] = spec

    def keep_origin(self, plugin_id: str, origin: str) -> None:
        """Cache ``origin`` for ``plugin_id``, unless the cache was cleared since."""
        with _registry_lock:
            if self._is_current():
                _discovery.origins[plugin_id] = origin


RESERVED_PLUGIN_IDS: Final = frozenset({"agent-tools"})
"""Plugin ids that would shadow core API paths under ``/plugins``, such as
``/plugins/agent-tools``. The API mounts no routes for them and diagnostics report them."""


class PluginRegistrationError(PluginError, ValueError):
    """A ``qdash.plugins`` entry point or registration violates the plugin contract."""


def _entry_point_origin(entry_point: EntryPoint) -> str:
    dist = entry_point.dist
    declared_by = f"distribution {dist.name!r}" if dist is not None else "an unknown distribution"
    return f"{PLUGIN_ENTRY_POINT_GROUP} entry point {entry_point.value!r} from {declared_by}"


def plugin_origin(spec: PluginSpec) -> str:
    """Describe the plugin ``spec`` for error messages of the subsystem registries."""
    return f"{PLUGIN_ENTRY_POINT_GROUP} plugin {spec.id!r} ({spec.name} {spec.version})"


def _rejected_contract(plugin_id: str, origin: str) -> PluginCompatibilityError:
    msg = (
        f"Plugin {plugin_id!r} from the {origin} declares a qdash-plugin-sdk API version that "
        f"is malformed or incompatible with API {PLUGIN_SDK_API_VERSION}"
    )
    return PluginCompatibilityError(msg)


def _load_entry_point(entry_point: EntryPoint) -> PluginSpec:
    """Load and return the spec ``entry_point`` publishes, without the contract version check.

    Raises:
        PluginImportError: The module cannot be imported, or the factory raised. The message
            describes the cause with :func:`describe_error` and the cause is not chained, so
            neither quotes a value the cause carried. ``missing_module`` names the module a
            ``ModuleNotFoundError`` reported.
        PluginCompatibilityError: Importing the module or calling the factory rejected a
            contract version, usually a malformed ``sdk_api_version``. The message names the
            plugin but never the version, which the plugin controls.
        PluginTargetError: The entry point names neither a spec nor a callable returning one.
        PluginRegistrationError: The spec's ``id`` differs from the entry point name.
    """
    origin = _entry_point_origin(entry_point)
    try:
        target = entry_point.load()
    except PluginCompatibilityError:
        raise _rejected_contract(entry_point.name, origin) from None
    except (ImportError, AttributeError) as e:
        msg = (
            f"Plugin {entry_point.name!r} could not be loaded from the {origin}: "
            f"{describe_error(e)}"
        )
        raise PluginImportError(msg, missing_module=missing_module_name(e)) from None
    spec = target
    if not isinstance(spec, PluginSpec) and callable(spec):
        try:
            spec = spec()
        except PluginCompatibilityError:
            raise _rejected_contract(entry_point.name, origin) from None
        except Exception as e:
            msg = (
                f"Plugin {entry_point.name!r} factory from the {origin} raised {describe_error(e)}"
            )
            raise PluginImportError(msg, missing_module=missing_module_name(e)) from None
    if not isinstance(spec, PluginSpec):
        msg = (
            f"Plugin {entry_point.name!r} from the {origin} is {type(spec).__name__}, not a "
            "PluginSpec or a callable returning one"
        )
        raise PluginTargetError(msg)
    if spec.id != entry_point.name:
        msg = (
            f"Plugin from the {origin} has id {spec.id!r}, but the entry point is named "
            f"{entry_point.name!r}"
        )
        raise PluginRegistrationError(msg)
    return spec


def _claims_snapshot() -> _Snapshot:
    """The ``qdash.plugins`` entry points claiming each plugin id, without loading them."""
    with _registry_lock:
        cached, generation = _discovery.claims, _discovery.generation
    if cached is not None:
        return _Snapshot(cached, generation)
    found: defaultdict[str, list[EntryPoint]] = defaultdict(list)
    for entry_point in entry_points(group=PLUGIN_ENTRY_POINT_GROUP):
        found[entry_point.name].append(entry_point)
    claims = {plugin_id: tuple(claimants) for plugin_id, claimants in found.items()}
    with _registry_lock:
        if _discovery.generation == generation:
            _discovery.claims = claims
    return _Snapshot(claims, generation)


def _entry_point_spec(plugin_id: str, snapshot: _Snapshot) -> PluginSpec:
    """Load the spec of the one entry point in ``snapshot`` claiming ``plugin_id``, unchecked.

    Raises:
        PluginRegistrationError: Several entry points claim ``plugin_id``.
    """
    cached = snapshot.cached_spec(plugin_id)
    if cached is not None:
        return cached
    claimants = snapshot.claims[plugin_id]
    if len(claimants) > 1:
        listed = "; ".join(_entry_point_origin(entry_point) for entry_point in claimants)
        msg = f"Plugin {plugin_id!r} is claimed by several entry points: {listed}"
        raise PluginRegistrationError(msg)
    spec = _load_entry_point(claimants[0])
    snapshot.keep_spec(plugin_id, spec)
    return spec


def _entry_point_plugin(plugin_id: str, snapshot: _Snapshot) -> PluginSpec:
    """Load the spec of ``plugin_id``'s entry point and check its contract version.

    Raises:
        PluginCompatibilityError: QDash cannot honor the spec's ``sdk_api_version``.
    """
    spec = _entry_point_spec(plugin_id, snapshot)
    origin = _claims_origin(plugin_id, snapshot)
    check_sdk_api_compatibility(spec.sdk_api_version, plugin_name=f"{spec.id} ({origin})")
    return spec


def register_plugin(spec: PluginSpec, *, overwrite: bool = False) -> None:
    """Register ``spec`` for this process, replacing an entry point of the same id.

    Deployments install a package with a ``qdash.plugins`` entry point; this is for tests
    and code that embeds QDash. An existing registration is replaced only with
    ``overwrite=True``.

    Raises:
        TypeError: ``spec`` is not a ``PluginSpec``.
        PluginRegistrationError: The id is registered already and ``overwrite`` is false.
        PluginCompatibilityError: QDash cannot honor the spec's ``sdk_api_version``.
    """
    if not isinstance(spec, PluginSpec):
        msg = f"Expected PluginSpec, got {type(spec).__name__}"
        raise TypeError(msg)
    check_sdk_api_compatibility(spec.sdk_api_version, plugin_name=spec.id)
    with _registry_lock:
        if spec.id in _registered and not overwrite:
            msg = f"Plugin {spec.id!r} is already registered; pass overwrite=True to replace it"
            raise PluginRegistrationError(msg)
        _registered[spec.id] = spec


def unregister_plugin(plugin_id: str) -> None:
    """Forget the in-process registration of ``plugin_id``, if any."""
    with _registry_lock:
        _registered.pop(plugin_id, None)


def clear_plugin_registry_cache() -> None:
    """Forget registrations and loaded entry points, so the next lookup rediscovers them."""
    with _registry_lock:
        _registered.clear()
        _reported_load_errors.clear()
        _discovery.generation += 1
        _discovery.claims = None
        _discovery.specs.clear()
        _discovery.origins.clear()


def _wanted(plugin_id: str, *, include_disabled: bool) -> bool:
    return include_disabled or is_plugin_enabled(plugin_id)


def _registered_snapshot() -> dict[str, PluginSpec]:
    with _registry_lock:
        return dict(_registered)


def discover_plugins(*, include_disabled: bool = False) -> tuple[PluginSpec, ...]:
    """Return every known, enabled plugin spec, sorted by id.

    A registration replaces an entry point of the same id, which is then never loaded, so
    registering a working spec masks a broken entry point. With ``include_disabled``, the
    plugins ``plugins.yaml`` disables are loaded and returned too.
    """
    registered = _registered_snapshot()
    plugins = {
        plugin_id: spec
        for plugin_id, spec in registered.items()
        if _wanted(plugin_id, include_disabled=include_disabled)
    }
    snapshot = _claims_snapshot()
    for plugin_id in snapshot.claims:
        if plugin_id in registered or not _wanted(plugin_id, include_disabled=include_disabled):
            continue
        plugins[plugin_id] = _entry_point_plugin(plugin_id, snapshot)
    return tuple(plugins[plugin_id] for plugin_id in sorted(plugins))


@dataclass(frozen=True)
class PluginLoadError:
    """A plugin that :func:`discover_plugins_with_errors` could not load.

    ``plugin_id`` is ``"*"`` when listing the ``qdash.plugins`` entry points failed.
    ``distribution_version`` is the version of the one distribution that declares the entry
    point, or ``None`` when unknown. ``required_sdk_api_version`` is the well-formed contract
    version the spec declares when the failure is a ``PluginCompatibilityError``, and ``None``
    otherwise.
    """

    plugin_id: str
    origin: str
    error: Exception
    distribution_version: str | None = None
    required_sdk_api_version: str | None = None


def _claims_origin(plugin_id: str, snapshot: _Snapshot) -> str:
    # Naming a distribution parses its metadata, and discovery runs once per result event,
    # so the origin of each claimed id is kept until the next clear. Unclaimed ids are not
    # kept: any caller may ask about any id.
    cached = snapshot.cached_origin(plugin_id)
    if cached is not None:
        return cached
    claimants = snapshot.claims.get(plugin_id, ())
    origin = "; ".join(_entry_point_origin(entry_point) for entry_point in claimants)
    if claimants:
        snapshot.keep_origin(plugin_id, origin)
    return origin


def discover_plugins_with_errors(
    *, include_disabled: bool = False
) -> tuple[tuple[PluginSpec, ...], tuple[PluginLoadError, ...]]:
    """Return every enabled plugin spec that loads, sorted by id, and the error of each that does not.

    Unlike :func:`discover_plugins`, one broken entry point does not hide the others: each is
    loaded on its own and any ``Exception`` it raises is collected. A registration replaces an
    entry point of the same id, which is then never loaded. A disabled plugin is neither
    loaded nor reported unless ``include_disabled`` is set.
    """
    registered = _registered_snapshot()
    plugins = {
        plugin_id: spec
        for plugin_id, spec in registered.items()
        if _wanted(plugin_id, include_disabled=include_disabled)
    }
    errors: list[PluginLoadError] = []
    try:
        snapshot = _claims_snapshot()
    except Exception as error:
        snapshot = _Snapshot({}, generation=-1)  # never current: caches nothing
        errors.append(PluginLoadError("*", f"{PLUGIN_ENTRY_POINT_GROUP} entry points", error))
    for plugin_id in sorted(snapshot.claims):
        if plugin_id in registered or not _wanted(plugin_id, include_disabled=include_disabled):
            continue
        try:
            plugins[plugin_id] = _entry_point_plugin(plugin_id, snapshot)
        except Exception as error:
            errors.append(_load_error(plugin_id, error, snapshot))
    specs = tuple(plugins[plugin_id] for plugin_id in sorted(plugins))
    return specs, tuple(errors)


def _load_error(plugin_id: str, error: Exception, snapshot: _Snapshot) -> PluginLoadError:
    required = (
        _declared_sdk_api_version(plugin_id, snapshot)
        if isinstance(error, PluginCompatibilityError)
        else None
    )
    return PluginLoadError(
        plugin_id,
        _claims_origin(plugin_id, snapshot),
        error,
        distribution_version=_distribution_version(plugin_id, snapshot),
        required_sdk_api_version=required,
    )


def _declared_sdk_api_version(plugin_id: str, snapshot: _Snapshot) -> str | None:
    """The well-formed contract version ``plugin_id``'s spec declares, or ``None``.

    A malformed version is dropped, since it is an arbitrary string the plugin controls.
    """
    try:
        # The spec loaded before the version check refused it, so this reads the cache.
        declared = _entry_point_spec(plugin_id, snapshot).sdk_api_version
        parse_semver(declared)
    except (PluginError, PluginCompatibilityError):
        # Either the spec itself failed to load or its version is malformed.
        return None
    return declared


def _distribution_version(plugin_id: str, snapshot: _Snapshot) -> str | None:
    claimants = snapshot.claims.get(plugin_id, ())
    dist = claimants[0].dist if len(claimants) == 1 else None
    return dist.version if dist is not None else None


def plugin_distribution_version(plugin_id: str) -> str | None:
    """Return the version of the distribution that declares ``plugin_id``, without loading it.

    Returns ``None`` for an in-process :func:`register_plugin` registration, an unknown id,
    an entry point without distribution metadata, or several claimants.
    """
    with _registry_lock:
        if plugin_id in _registered:
            return None
    return _distribution_version(plugin_id, _claims_snapshot())


@dataclass(frozen=True)
class DisabledPluginClaim:
    """An installed plugin ``plugins.yaml`` disables, described without loading its spec.

    ``name`` and ``distribution_version`` are those of the distribution that declares the
    entry point, or the plugin id and ``None`` when the distribution is unknown.
    """

    plugin_id: str
    origin: str
    name: str
    distribution_version: str | None


def _claim_description(plugin_id: str, snapshot: _Snapshot) -> DisabledPluginClaim:
    claimants = snapshot.claims[plugin_id]
    dist = claimants[0].dist if len(claimants) == 1 else None
    return DisabledPluginClaim(
        plugin_id=plugin_id,
        origin=_claims_origin(plugin_id, snapshot),
        name=dist.name if dist is not None else plugin_id,
        distribution_version=dist.version if dist is not None else None,
    )


def discover_disabled_plugins() -> tuple[tuple[PluginSpec, ...], tuple[DisabledPluginClaim, ...]]:
    """Return the plugins ``plugins.yaml`` disables, without loading any entry point.

    In-process registrations are returned as specs, since they are loaded already. An entry
    point is described from its metadata only, so a disabled plugin's module is never
    imported. Both are sorted by plugin id.
    """
    registered = _registered_snapshot()
    specs = tuple(
        registered[plugin_id]
        for plugin_id in sorted(registered)
        if not is_plugin_enabled(plugin_id)
    )
    snapshot = _claims_snapshot()
    claims = tuple(
        _claim_description(plugin_id, snapshot)
        for plugin_id in sorted(snapshot.claims)
        if plugin_id not in registered and not is_plugin_enabled(plugin_id)
    )
    return specs, claims


def plugin_source(plugin_id: str) -> str:
    """Describe where the spec of ``plugin_id`` comes from, without loading it.

    Returns ``"register_plugin()"`` for an in-process registration, the declaring entry
    point for an installed plugin, and an empty string for an unknown id.
    """
    with _registry_lock:
        if plugin_id in _registered:
            return "register_plugin()"
    return _claims_origin(plugin_id, _claims_snapshot())


def installed_plugin_ids() -> tuple[str, ...]:
    """Every registered or installed plugin id, enabled or not, sorted; nothing is loaded."""
    return tuple(sorted({*_registered_snapshot(), *_claims_snapshot().claims}))


def get_plugin(plugin_id: str, *, include_disabled: bool = False) -> PluginSpec | None:
    """Return the spec of ``plugin_id``, or ``None`` when no enabled plugin has that id.

    Only the entry point of ``plugin_id`` is loaded, and only when no registration replaces it.
    """
    if not include_disabled and not is_plugin_enabled(plugin_id):
        return None
    with _registry_lock:
        registered = _registered.get(plugin_id)
    if registered is not None:
        return registered
    snapshot = _claims_snapshot()
    if plugin_id not in snapshot.claims:
        return None
    return _entry_point_plugin(plugin_id, snapshot)


def _loadable_plugins(*, include_disabled: bool = False) -> tuple[PluginSpec, ...]:
    """Return the specs that load; log each plugin that does not, once.

    The subsystem registries read specs through this, so one broken plugin does not hide
    the others. :func:`discover_plugins` stays strict for explicit checks.
    """
    specs, errors = discover_plugins_with_errors(include_disabled=include_disabled)
    for error in errors:
        key = (error.plugin_id, describe_error(error.error))
        with _registry_lock:
            if key in _reported_load_errors:
                continue
            _reported_load_errors.add(key)
        logger.warning(
            "%s",
            f"Skipping plugin {error.plugin_id!r} from the {error.origin}: {key[1]}",
        )
    return specs


def iter_backend_specs(
    *, include_disabled: bool = False
) -> tuple[tuple[PluginSpec, BackendSpec], ...]:
    """Return each backend spec with its plugin, in plugin id order.

    A plugin that cannot be loaded is logged and skipped, and a disabled plugin is left out
    unless ``include_disabled`` is set, here and in the other ``iter_*_specs`` functions.
    """
    specs = _loadable_plugins(include_disabled=include_disabled)
    return tuple((spec, backend) for spec in specs for backend in spec.backends)


def iter_task_specs(*, include_disabled: bool = False) -> tuple[tuple[PluginSpec, TaskSpec], ...]:
    """Return each task spec for another backend with its plugin, in plugin id order."""
    specs = _loadable_plugins(include_disabled=include_disabled)
    return tuple((spec, tasks) for spec in specs for tasks in spec.tasks)


def iter_target_planner_specs(
    *, include_disabled: bool = False
) -> tuple[tuple[PluginSpec, TargetPlannerSpec], ...]:
    """Return each target planner spec with its plugin, in plugin id order."""
    specs = _loadable_plugins(include_disabled=include_disabled)
    return tuple((spec, planner) for spec in specs for planner in spec.target_planners)


def iter_scheduling_policy_specs(
    *, include_disabled: bool = False
) -> tuple[tuple[PluginSpec, SchedulingPolicySpec], ...]:
    """Return each scheduling policy spec with its plugin, in plugin id order."""
    specs = _loadable_plugins(include_disabled=include_disabled)
    return tuple((spec, policy) for spec in specs for policy in spec.scheduling_policies)


def iter_hook_specs(*, include_disabled: bool = False) -> tuple[tuple[PluginSpec, HookSpec], ...]:
    """Return each after-hook spec with its plugin, in plugin id order."""
    specs = _loadable_plugins(include_disabled=include_disabled)
    return tuple((spec, hook) for spec in specs for hook in spec.hooks)


def iter_before_hook_specs(
    *, include_disabled: bool = False
) -> tuple[tuple[PluginSpec, BeforeHookSpec], ...]:
    """Return each before-hook spec with its plugin, in plugin id order."""
    specs = _loadable_plugins(include_disabled=include_disabled)
    return tuple((spec, hook) for spec in specs for hook in spec.before_hooks)


def iter_route_specs(
    *, include_disabled: bool = False
) -> tuple[tuple[PluginSpec, ApiRouteSpec], ...]:
    """Return each API route spec with its plugin, in plugin id order."""
    specs = _loadable_plugins(include_disabled=include_disabled)
    return tuple((spec, route) for spec in specs for route in spec.routes)


def iter_agent_tool_specs(
    *, include_disabled: bool = False
) -> tuple[tuple[PluginSpec, AgentToolSpec], ...]:
    """Return each agent tool spec with its plugin, in plugin id order."""
    specs = _loadable_plugins(include_disabled=include_disabled)
    return tuple((spec, tool) for spec in specs for tool in spec.agent_tools)


def iter_exporter_specs(
    *, include_disabled: bool = False
) -> tuple[tuple[PluginSpec, ExporterSpec], ...]:
    """Return each exporter spec with its plugin, in plugin id order."""
    specs = _loadable_plugins(include_disabled=include_disabled)
    return tuple((spec, exporter) for spec in specs for exporter in spec.exporters)


def iter_knowledge_specs(
    *, include_disabled: bool = False
) -> tuple[tuple[PluginSpec, KnowledgeSpec], ...]:
    """Return each task knowledge spec with its plugin, in plugin id order."""
    specs = _loadable_plugins(include_disabled=include_disabled)
    return tuple((spec, knowledge) for spec in specs for knowledge in spec.knowledge)
