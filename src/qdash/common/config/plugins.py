"""Deployment plugin configuration (``config/app/plugins.yaml``)."""

from __future__ import annotations

import copy
import logging
import os
import sys
import threading
from dataclasses import dataclass
from functools import lru_cache
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field, ValidationError, field_validator

from qdash.common.config.loader import ConfigLoader, PluginsConfigError
from qdash.common.work_pools import DEFAULT_WORK_POOL, is_valid_work_pool_name

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

logger = logging.getLogger(__name__)

_reported_default_fallbacks: set[tuple[str, str]] = set()
_reported_lock = threading.Lock()


class BackendDefinition(BaseModel):
    """Definition of a single backend.

    ``tasks`` is an optional allowlist grouped by display category. When it lists any task,
    the backend exposes exactly those tasks, in that order. When it is empty or omitted, the
    backend exposes every task its task sources define, grouped by task type. Either way,
    ``disabled_tasks`` hides the tasks it names.
    """

    description: str = ""
    # An optional plugin can ship a task allowlist without advertising an absent backend.
    plugin_only: bool = False
    tasks: dict[str, list[str]] = Field(default_factory=dict)
    disabled_tasks: list[str] = Field(default_factory=list)
    # "<module>:<attribute>" of a BaseBackend subclass or factory; the workflow
    # backend registry validates and imports it. Built-in backends omit it.
    adapter: str | None = None
    # Deployment-level defaults for the backend's session ``backend_options``.
    # A run's own ``backend_options`` override these key by key.
    options: dict[str, Any] = Field(default_factory=dict)

    # Dotted module paths imported to register this backend's calibration tasks; the
    # workflow task loader validates and imports them when the backend first runs.
    task_modules: list[str] = Field(default_factory=list)

    # Prefect work pool the backend's runs go to; ``None`` keeps the default
    # ``user-flows-pool``. A worker started for the pool must be running.
    work_pool: str | None = None

    @field_validator("work_pool")
    @classmethod
    def _check_work_pool(cls, value: str | None) -> str | None:
        if value is not None and not is_valid_work_pool_name(value):
            msg = (
                "work_pool must be 1-63 lowercase letters, digits, hyphens or underscores, "
                "starting with a letter or digit"
            )
            raise ValueError(msg)
        return value


class PluginEntryConfig(BaseModel):
    """Deployment settings of one ``qdash.plugins`` plugin, keyed by its id."""

    # A disabled plugin's entry point is never loaded, so none of its specs apply.
    enabled: bool = True
    # Passed to the plugin's hook and exporter classes, validated into its config_schema.
    config: dict[str, Any] = Field(default_factory=dict)


class PluginsConfig(BaseModel):
    """Complete deployment plugin configuration."""

    # Empty means "not configured"; ``get_default_backend`` then falls back to the
    # first configured backend.
    default_backend: str = ""
    backends: dict[str, BackendDefinition] = Field(default_factory=dict)
    plugins: dict[str, PluginEntryConfig] = Field(default_factory=dict)


def describe_validation_error(error: ValidationError) -> str:
    """Describe each problem by its location and Pydantic error type, such as ``int_parsing``.

    Values are expanded from environment variables and may hold a webhook URL or token.
    Pydantic's text quotes each ``input_value``, and the message of a custom validator, such
    as ``value_error``, can quote the value too, so neither is used.
    """
    problems = [
        f"{'.'.join(str(part) for part in item['loc']) or '<root>'}: {item['type']}"
        for item in error.errors(include_input=False, include_url=False)
    ]
    return "; ".join(problems)


def unknown_plugin_settings(data: Mapping[Any, Any]) -> list[str]:
    """The dotted names of the settings in plugin configuration ``data`` no model defines.

    The services ignore them; ``qdash server config validate`` reports them, so a
    misspelling such as ``plugins.slack.enable`` does not go unnoticed. Only the top level,
    each ``plugins`` entry, and each ``backends`` entry are checked: a plugin's ``config`` is
    for its ``config_schema``, and ``options`` for its backend. Names, never values.
    """
    unknown = [str(key) for key in data if key not in PluginsConfig.model_fields]
    for section, model in (("plugins", PluginEntryConfig), ("backends", BackendDefinition)):
        entries = data.get(section)
        if not isinstance(entries, dict):
            continue
        for name, entry in entries.items():
            if isinstance(entry, dict):
                unknown.extend(
                    f"{section}.{name}.{key}" for key in entry if key not in model.model_fields
                )
    return unknown


@lru_cache(maxsize=1)
def load_plugins_config() -> PluginsConfig:
    """Load the deployment plugin configuration from ``config/app/plugins.yaml``.

    Raises:
        PluginsConfigError: A setting is invalid. The message names each invalid setting
            but none of their values.
    """
    data = ConfigLoader.load_plugins()
    try:
        # model_validate, not PluginsConfig(**data): a YAML key such as 1 is not a keyword.
        return PluginsConfig.model_validate(data)
    except ValidationError as e:
        msg = f"Invalid plugin configuration: {describe_validation_error(e)}"
        # The cause would quote the values; drop it.
        raise PluginsConfigError(msg) from None


def has_task_allowlist(backend: str) -> bool:
    """Whether ``plugins.yaml`` lists the tasks of ``backend`` explicitly.

    A backend without a list, or with an empty one, exposes every task it defines (see
    :func:`resolve_tasks`).
    """
    backend_def = load_plugins_config().backends.get(backend)
    return backend_def is not None and any(backend_def.tasks.values())


def get_disabled_tasks(backend: str) -> list[str]:
    """Get the task names ``plugins.yaml`` hides for a backend."""
    backend_def = load_plugins_config().backends.get(backend)
    return list(backend_def.disabled_tasks) if backend_def is not None else []


def get_tasks(backend: str) -> list[str]:
    """Get the tasks ``plugins.yaml`` lists for a backend, without its ``disabled_tasks``.

    Empty for a backend without an explicit list, which exposes the tasks it defines; use
    :func:`resolve_tasks` to resolve those.
    """
    return [task for tasks in get_task_groups(backend).values() for task in tasks]


def get_task_groups(backend: str) -> dict[str, list[str]]:
    """Get the configured task groups of a backend in display order, without disabled tasks."""
    backend_def = load_plugins_config().backends.get(backend)
    if backend_def is None:
        return {}
    disabled = set(backend_def.disabled_tasks)
    return {
        category: [task for task in tasks if task not in disabled]
        for category, tasks in backend_def.tasks.items()
    }


def resolve_tasks(backend: str, discovered: Iterable[str]) -> list[str]:
    """Get the tasks a backend exposes, given the task names its sources define.

    With an explicit ``tasks`` list, the result is that list minus ``disabled_tasks``
    and ``discovered`` is ignored. Otherwise it is ``discovered`` minus ``disabled_tasks``,
    in the given order without duplicates. A backend that is neither configured in
    ``plugins.yaml`` nor provided by an enabled plugin exposes no task.
    """
    if has_task_allowlist(backend):
        return get_tasks(backend)
    if backend not in get_available_backends():
        return []
    disabled = set(get_disabled_tasks(backend))
    return [task for task in dict.fromkeys(discovered) if task not in disabled]


def resolve_inherited_tasks(backend: str, lender_tasks: Iterable[str]) -> list[str]:
    """Get the task names ``backend`` borrows from the backend it inherits tasks from.

    ``lender_tasks`` are the tasks the lender itself defines. With an explicit ``tasks``
    list, the borrowed names are that list minus ``disabled_tasks``, as before; the caller
    reports a listed task the lender lacks. Otherwise every lender task is borrowed minus
    ``disabled_tasks``. Either way the caller skips the tasks ``backend`` defines itself.
    The API catalog, catalog generation, and the worker's task loader share this rule.
    """
    if has_task_allowlist(backend):
        return get_tasks(backend)
    disabled = set(get_disabled_tasks(backend))
    return [task for task in dict.fromkeys(lender_tasks) if task not in disabled]


def resolve_task_groups(
    backend: str, discovered: Iterable[tuple[str, str | None]]
) -> dict[str, list[str]]:
    """Get the task groups of a backend, given ``(task name, task type)`` pairs it defines.

    With an explicit ``tasks`` list, the configured groups are returned. Otherwise each
    exposed task is grouped under its task type (``"other"`` when it declares none), groups
    and tasks in name order.
    """
    if has_task_allowlist(backend):
        return get_task_groups(backend)
    types = dict(discovered)
    groups: dict[str, list[str]] = {}
    for task in sorted(resolve_tasks(backend, types)):
        groups.setdefault(types[task] or "other", []).append(task)
    return dict(sorted(groups.items()))


def get_backend_options(backend: str) -> dict[str, Any]:
    """Get a copy of the deployment-level ``options`` for a backend.

    Returns an empty dict for an unknown backend. The copy is deep so callers
    cannot mutate the cached configuration.
    """
    backend_def = load_plugins_config().backends.get(backend)
    if backend_def is None:
        return {}
    return copy.deepcopy(backend_def.options)


def get_backend_work_pool(backend: str | None = None, *, default: str = DEFAULT_WORK_POOL) -> str:
    """The Prefect work pool that runs ``backend``.

    ``backend`` defaults to :func:`get_default_backend`. Returns ``default`` for an unknown
    backend or one that sets no ``work_pool``.
    """
    name = backend or get_default_backend()
    backend_def = load_plugins_config().backends.get(name)
    if backend_def is None or backend_def.work_pool is None:
        return default
    return backend_def.work_pool


def is_plugin_enabled(plugin_id: str) -> bool:
    """Whether ``plugins.yaml`` leaves the plugin ``plugin_id`` enabled; true when omitted."""
    entry = load_plugins_config().plugins.get(plugin_id)
    return entry is None or entry.enabled


def get_plugin_config(plugin_id: str) -> dict[str, Any]:
    """Get a copy of the ``config`` mapping ``plugins.yaml`` sets for ``plugin_id``.

    Returns an empty dict for a plugin without an entry. The copy is deep so callers
    cannot mutate the cached configuration.
    """
    entry = load_plugins_config().plugins.get(plugin_id)
    if entry is None:
        return {}
    return copy.deepcopy(entry.config)


def get_available_backends() -> list[str]:
    """Get the names of the available backends.

    The backends configured in ``plugins.yaml`` come first, in configured order, followed
    by the backends of enabled ``qdash.plugins`` plugins that ``plugins.yaml`` does not
    configure, in plugin id order. An installed plugin's backend is therefore available
    without a ``plugins.yaml`` entry.
    """
    configured = load_plugins_config().backends
    provided = dict.fromkeys(_plugin_backend_names())
    names = [
        name
        for name, definition in configured.items()
        if not definition.plugin_only or name in provided or definition.adapter is not None
    ]
    names.extend(name for name in provided if name not in names)
    return names


def _plugin_backend_names() -> list[str]:
    """The backend names of the enabled ``qdash.plugins`` plugins, in plugin id order."""
    # Imported here: the plugin registry reads this module to skip disabled plugins.
    from qdash.common.plugins import iter_backend_specs

    return [backend_spec.name for _spec, backend_spec in iter_backend_specs()]


def get_default_backend() -> str:
    """Get the default backend name.

    Resolution order: the ``DEFAULT_BACKEND`` environment variable, then
    ``default_backend`` in ``plugins.yaml``, then the first available backend (see
    :func:`get_available_backends`). Returns an empty string when none of them is set.

    A ``default_backend`` from ``plugins.yaml`` that is certainly not installed gives way to
    the first installed backend, with a warning: the bundled ``default_backend: qubex`` would
    otherwise break an installation that has only another backend plugin. See
    :func:`_installed_default_backend` for when that applies; ``DEFAULT_BACKEND`` is always
    taken as it is.
    """
    env_backend = os.environ.get("DEFAULT_BACKEND", "")
    if env_backend:
        return env_backend
    config = load_plugins_config()
    if config.default_backend:
        return _installed_default_backend(config)
    if config.backends:
        return next(iter(config.backends))
    return next(iter(get_available_backends()), "")


def _installed_default_backend(config: PluginsConfig) -> str:
    """``config.default_backend``, or the first installed backend when it is not installed.

    The configured name is kept whenever it might run: ``plugins.yaml`` gives it an
    ``adapter``, ``register_backend()`` registered it in this process, an enabled plugin
    provides it, no plugin provides any backend, or some installed plugin is disabled or fails
    to load and might be the one that provides it. Only then does the first backend an
    ``adapter``, a registration, or an enabled plugin provides replace it, so a broken or
    disabled hardware plugin never silently hands its runs to another backend. One plugin
    discovery answers both what the plugins provide and whether every one of them loaded.
    """
    name = config.default_backend
    # A missing optional simulator must never redirect its runs to hardware.
    selected = config.backends.get(name)
    if selected is not None and selected.plugin_only:
        return name
    with_adapter = {
        backend for backend, definition in config.backends.items() if definition.adapter is not None
    }
    registered = _registered_backend_names()
    if name in with_adapter or name in registered:
        return name
    installed = _installed_backends()
    provided = set(installed.provided)
    if not provided or name in provided or not installed.complete:
        return name
    runnable = provided | with_adapter | registered
    candidates = dict.fromkeys([*config.backends, *installed.provided, *sorted(registered)])
    fallback = next((backend for backend in candidates if backend in runnable), None)
    if fallback is None:
        return name
    with _reported_lock:
        first_report = (name, fallback) not in _reported_default_fallbacks
        _reported_default_fallbacks.add((name, fallback))
    if first_report:
        logger.warning(
            "Default backend %r from plugins.yaml is not installed; using %r. Set "
            "DEFAULT_BACKEND or default_backend in the configuration override to choose one.",
            name,
            fallback,
        )
    return fallback


@dataclass(frozen=True)
class _InstalledBackends:
    """What one plugin discovery found.

    ``provided`` holds the backends of the enabled plugins that load, in plugin id order.
    ``complete`` is whether every installed plugin is enabled and loads: only then is a
    backend no loaded plugin provides certainly not installed, since a disabled plugin is
    never loaded and its backends are unknown.
    """

    provided: tuple[str, ...]
    complete: bool


def _installed_backends() -> _InstalledBackends:
    """The backends the installed plugins provide, and whether every plugin loaded, at once."""
    # Imported here: the plugin registry reads this module to skip disabled plugins.
    from qdash.common.plugins.registry import (
        discover_disabled_plugins,
        discover_plugins_with_errors,
    )

    specs, errors = discover_plugins_with_errors()
    provided = tuple(dict.fromkeys(backend.name for spec in specs for backend in spec.backends))
    if errors:
        return _InstalledBackends(provided=provided, complete=False)
    disabled_specs, disabled_claims = discover_disabled_plugins()
    return _InstalledBackends(
        provided=provided, complete=not disabled_specs and not disabled_claims
    )


_WORKFLOW_BACKEND_REGISTRY = "qdash.workflow.backends.registry"


def _registered_backend_names() -> frozenset[str]:
    """The backends ``register_backend()`` registered in this process.

    Read only when the workflow backend registry is already imported: without it nothing can
    have been registered, and importing it here would load the workflow from the API.
    """
    module = sys.modules.get(_WORKFLOW_BACKEND_REGISTRY)
    if module is None:
        return frozenset()
    return frozenset(module.registered_backend_names())


def is_task_available(task_name: str, backend: str) -> bool:
    """Check whether ``plugins.yaml`` lets ``backend`` expose ``task_name``.

    With an explicit ``tasks`` list, the task must be listed and not disabled. Otherwise any
    task of an available backend that ``disabled_tasks`` does not name is allowed; the
    caller still has to confirm that the backend defines the task.
    """
    if has_task_allowlist(backend):
        return task_name in get_tasks(backend)
    return task_name not in get_disabled_tasks(backend) and backend in get_available_backends()


def get_task_category(task_name: str, backend: str, task_type: str | None = None) -> str | None:
    """Get the display category of a task.

    With an explicit ``tasks`` list, the group that lists the task, or None. Otherwise the
    task's ``task_type`` (``"other"`` when it has none) when the task is exposed, else None.
    """
    if has_task_allowlist(backend):
        for category, tasks in get_task_groups(backend).items():
            if task_name in tasks:
                return category
        return None
    if not is_task_available(task_name, backend):
        return None
    return task_type or "other"


def clear_cache() -> None:
    """Clear the configuration cache."""
    load_plugins_config.cache_clear()
    ConfigLoader.clear_cache()
    with _reported_lock:
        _reported_default_fallbacks.clear()
