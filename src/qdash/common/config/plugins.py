"""Deployment plugin configuration (``config/app/plugins.yaml``)."""

from __future__ import annotations

import copy
import os
from functools import lru_cache
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from qdash.common.config.loader import ConfigLoader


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


class PluginsConfig(BaseModel):
    """Complete deployment plugin configuration."""

    # Empty means "not configured"; ``get_default_backend`` then falls back to the
    # first configured backend.
    default_backend: str = ""
    backends: dict[str, BackendDefinition] = Field(default_factory=dict)


def describe_validation_error(error: ValidationError) -> str:
    """Describe each problem by location and message, never by the offending value.

    Values are expanded from environment variables and may hold a webhook URL or token,
    so Pydantic's own text, which quotes each ``input_value``, is not used.
    """
    problems = [
        f"{'.'.join(str(part) for part in item['loc']) or '<root>'}: {item['msg']} ({item['type']})"
        for item in error.errors(include_input=False, include_url=False)
    ]
    return "; ".join(problems)


@lru_cache(maxsize=1)
def load_plugins_config() -> PluginsConfig:
    """Load the deployment plugin configuration from ``config/app/plugins.yaml``.

    Raises:
        ValueError: The file is not a mapping, or a setting is invalid. The message names
            each invalid setting but none of their values.
    """
    data = ConfigLoader.load_plugins()
    try:
        return PluginsConfig(**data)
    except ValidationError as e:
        msg = f"Invalid plugin configuration: {describe_validation_error(e)}"
        # The cause would quote the values; drop it.
        raise ValueError(msg) from None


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
