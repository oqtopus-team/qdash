"""Deployment plugin configuration (``config/app/plugins.yaml``)."""

from __future__ import annotations

import copy
import os
from functools import lru_cache
from typing import Any

from pydantic import BaseModel, Field, ValidationError, field_validator

from qdash.common.config.loader import ConfigLoader, PluginsConfigError
from qdash.common.work_pools import DEFAULT_WORK_POOL, is_valid_work_pool_name


class BackendDefinition(BaseModel):
    """Definition of a single backend."""

    description: str = ""
    tasks: dict[str, list[str]] = Field(default_factory=dict)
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


@lru_cache(maxsize=1)
def load_plugins_config() -> PluginsConfig:
    """Load the deployment plugin configuration from ``config/app/plugins.yaml``.

    Raises:
        PluginsConfigError: A setting is invalid. The message names each invalid setting
            but none of their values.
    """
    data = ConfigLoader.load_plugins()
    try:
        return PluginsConfig(**data)
    except ValidationError as e:
        msg = f"Invalid plugin configuration: {describe_validation_error(e)}"
        # The cause would quote the values; drop it.
        raise PluginsConfigError(msg) from None


def get_tasks(backend: str) -> list[str]:
    """Get list of tasks for a backend."""
    config = load_plugins_config()
    backend_def = config.backends.get(backend)
    if backend_def is None:
        return []
    return [task for tasks in backend_def.tasks.values() for task in tasks]


def get_task_groups(backend: str) -> dict[str, list[str]]:
    """Get task groups for a backend in configured display order."""
    backend_def = load_plugins_config().backends.get(backend)
    return backend_def.tasks if backend_def is not None else {}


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
    """Get list of available backend names."""
    return list(load_plugins_config().backends.keys())


def get_default_backend() -> str:
    """Get the default backend name.

    Resolution order: the ``DEFAULT_BACKEND`` environment variable, then
    ``default_backend`` in ``plugins.yaml``, then the first backend listed in
    ``plugins.yaml``. Returns an empty string when none of them is set.
    """
    env_backend = os.environ.get("DEFAULT_BACKEND", "")
    if env_backend:
        return env_backend
    config = load_plugins_config()
    if config.default_backend:
        return config.default_backend
    return next(iter(config.backends), "")


def is_task_available(task_name: str, backend: str) -> bool:
    """Check if a task is available for a backend."""
    return task_name in get_tasks(backend)


def get_task_category(task_name: str, backend: str) -> str | None:
    """Get the category for a task."""
    for category, tasks in get_task_groups(backend).items():
        if task_name in tasks:
            return category
    return None


def clear_cache() -> None:
    """Clear the configuration cache."""
    load_plugins_config.cache_clear()
    ConfigLoader.clear_cache()
