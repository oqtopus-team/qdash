"""Unified configuration loader for QDash.

Configuration has two layers: the bundled base directory (``get_config_dir``) and an
optional override directory (``get_config_override_dir``). A YAML file in the override
directory is deep-merged over the base file of the same relative path: mappings merge key
by key, and any other value, lists included, replaces the base value. Without an override
directory, or with an empty one, every loader returns exactly the base configuration.
"""

from __future__ import annotations

import logging
import os
from functools import lru_cache
from typing import TYPE_CHECKING, Any

import yaml

from qdash.common.config.agent_profile import (
    AgentModelFiles,
    ProfileFileKind,
    load_agent_profile_file,
    resolve_agent_config_path,
    resolve_agent_model_files,
    resolve_agent_override_dir,
)
from qdash.common.config.paths import (
    BUNDLED_CONFIG_DIR,
    CONFIG_DIR,
    CONFIG_DIR_ENV,
    CONFIG_OVERRIDE_DIR_ENV,
    LOCAL_CONFIG_DIR,
    env_dir,
    resolve_config_override_dir,
)

if TYPE_CHECKING:
    from pathlib import Path

logger = logging.getLogger(__name__)

PLUGINS_CONFIG_FILE = "app/plugins.yaml"
LEGACY_BACKEND_CONFIG_FILE = "app/backend.yaml"


class PluginsConfigError(ValueError):
    """``config/app/plugins.yaml`` is invalid; the message names each setting but no value."""


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Deep merge two dictionaries, with override taking precedence."""
    result = base.copy()
    for key, value in override.items():
        if key in result and isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def _expand_env_vars(value: Any) -> Any:
    """Expand environment variable references in loaded YAML values."""
    if isinstance(value, str):
        return os.path.expandvars(value)
    if isinstance(value, list):
        return [_expand_env_vars(item) for item in value]
    if isinstance(value, dict):
        return {key: _expand_env_vars(item) for key, item in value.items()}
    return value


class ConfigLoader:
    """Unified configuration loader."""

    _CONFIG_DIR: Path = CONFIG_DIR
    LOCAL_CONFIG_DIR: Path = LOCAL_CONFIG_DIR
    BUNDLED_CONFIG_DIR: Path = BUNDLED_CONFIG_DIR
    _CONFIG_OVERRIDE_DIR: Path | None = None

    @classmethod
    def get_config_dir(cls) -> Path:
        """Get the configuration directory.

        ``QDASH_CONFIG_DIR`` wins when set, then ``_CONFIG_DIR`` (the container's
        ``/app/config``) when it exists, then the repository's ``config/``, then the
        defaults bundled in the installed package. A ``_CONFIG_DIR`` replaced by a test or an embedding process takes precedence over
        ``QDASH_CONFIG_DIR``. The cached loaders keep what they read until
        ``clear_cache``.
        """
        if cls._CONFIG_DIR == CONFIG_DIR:
            configured = env_dir(CONFIG_DIR_ENV)
            if configured is not None:
                return configured
        if cls._CONFIG_DIR.exists():
            return cls._CONFIG_DIR
        if not cls.LOCAL_CONFIG_DIR.exists() and cls.BUNDLED_CONFIG_DIR.exists():
            return cls.BUNDLED_CONFIG_DIR
        return cls.LOCAL_CONFIG_DIR

    @classmethod
    def get_config_override_dir(cls) -> Path | None:
        """Get the configuration override directory, or None when there is none.

        A ``_CONFIG_OVERRIDE_DIR`` set by a test or an embedding process wins, then
        ``QDASH_CONFIG_OVERRIDE_DIR``. The container's ``/app/config.d`` is used
        only when it exists and the base directory is the container's ``/app/config``, so
        a replaced ``_CONFIG_DIR`` never picks up the host's override directory.
        """
        if cls._CONFIG_OVERRIDE_DIR is not None:
            return cls._CONFIG_OVERRIDE_DIR
        configured = env_dir(CONFIG_OVERRIDE_DIR_ENV)
        if configured is not None:
            return configured
        if cls._CONFIG_DIR != CONFIG_DIR:
            return None
        return resolve_config_override_dir(cls.get_config_dir())

    @classmethod
    def _load_yaml(cls, path: Path) -> dict[str, Any]:
        """Load a YAML file."""
        if not path.exists():
            return {}
        with path.open(encoding="utf-8") as f:
            config = yaml.safe_load(f) or {}
        expanded = _expand_env_vars(config)
        return expanded if isinstance(expanded, dict) else {}

    @classmethod
    def _load_config(cls, filename: str) -> dict[str, Any]:
        """Load a YAML file relative to the configuration directory, with its override."""
        config = cls._load_yaml(cls.get_config_dir() / filename)
        override_dir = cls.get_config_override_dir()
        if override_dir is None:
            return config
        override_path = override_dir / filename
        if not override_path.is_file():
            return config
        return _deep_merge(config, cls._load_yaml(override_path))

    @classmethod
    @lru_cache(maxsize=1)
    def load_settings(cls) -> dict[str, Any]:
        """Load settings configuration."""
        return cls._load_config("app/settings.yaml")

    @classmethod
    @lru_cache(maxsize=1)
    def load_metrics(cls) -> dict[str, Any]:
        """Load metrics configuration."""
        return cls._load_config("domain/metrics.yaml")

    @classmethod
    def get_agent_config_path(cls) -> Path:
        """The shared Agent ``config.yaml`` (see ``resolve_agent_config_path``)."""
        return resolve_agent_config_path(cls.get_config_dir())

    @classmethod
    def get_agent_override_dir(cls) -> Path | None:
        """The override layer's ``agent/`` (see ``resolve_agent_override_dir``)."""
        return resolve_agent_override_dir(cls.get_config_override_dir())

    @classmethod
    @lru_cache(maxsize=1)
    def load_agent(cls) -> dict[str, Any]:
        """Load agent configuration.

        ``config.yaml`` is shared: ``config/agent/config.yaml``, or the file
        that ``AGENT_CONFIG_PATH`` names. The chat and evaluation models come
        from ``chat.yaml`` and ``evaluation.yaml`` next to it, or from the
        profile that ``QDASH_AGENT_PROFILE`` names (see ``agent_profile``).
        Each file of the override layer's ``agent/`` is deep-merged over the
        base file of the same name; ``AGENT_CONFIG_PATH`` disables that layer.
        The variables are read on every uncached load, so ``clear_cache``
        picks up the current selection.
        """
        config_path = cls.get_agent_config_path()
        override_dir = cls.get_agent_override_dir()
        override_config = None if override_dir is None else override_dir / "config.yaml"
        if not config_path.is_file() and (override_config is None or not override_config.is_file()):
            logger.warning("Agent config %s not found; using defaults", config_path)
        config = cls._load_yaml(config_path)
        if override_config is not None:
            config = _deep_merge(config, cls._load_yaml(override_config))
        files = resolve_agent_model_files(config_path, override_agent_dir=override_dir)
        if files.profile is not None:
            logger.info("Agent profile %s: %s", files.profile, files.chat.parent)
        for layer in cls._agent_model_layers(files):
            config = _deep_merge(config, layer)
        return config

    @classmethod
    def _agent_model_layers(cls, files: AgentModelFiles) -> list[dict[str, Any]]:
        """The chat and evaluation mappings, each with its override merged over it."""

        def load(kind: ProfileFileKind, path: Path) -> dict[str, Any]:
            if files.profile is None:
                return cls._load_yaml(path)
            return load_agent_profile_file(kind, path)

        layers: list[dict[str, Any]] = []
        for kind, base, override in (
            ("chat", files.chat, files.chat_override),
            ("evaluation", files.evaluation, files.evaluation_override),
        ):
            layer = load(kind, base)
            if override is not None:
                layer = _deep_merge(layer, load(kind, override))
            layers.append(layer)
        return layers

    @classmethod
    @lru_cache(maxsize=1)
    def load_plugins(cls) -> dict[str, Any]:
        """Load the deployment plugin configuration, ``app/plugins.yaml``.

        The override layer's ``app/plugins.yaml`` is deep-merged over the base file.
        Returns an empty dict when neither layer has the file or both are empty. A file
        whose YAML root is not a mapping, such as a list, raises instead of reading as an
        empty configuration. A legacy ``app/backend.yaml`` without ``app/plugins.yaml``
        in the same layer raises instead of being read or ignored, so a deployment that
        has not renamed it fails with a migration hint rather than silently running
        without plugins.

        Raises:
            PluginsConfigError: A YAML root is not a mapping, or a layer has only the
                legacy file.
        """
        config = cls._load_plugins_layer(cls.get_config_dir(), "config")
        override_dir = cls.get_config_override_dir()
        if override_dir is None:
            return config
        return _deep_merge(config, cls._load_plugins_layer(override_dir, str(override_dir)))

    @classmethod
    def _load_plugins_layer(cls, config_dir: Path, label: str) -> dict[str, Any]:
        """Read ``app/plugins.yaml`` of one layer; ``label`` names the layer in errors."""
        path = config_dir / PLUGINS_CONFIG_FILE
        if not path.exists() and (config_dir / LEGACY_BACKEND_CONFIG_FILE).exists():
            msg = (
                f"Legacy config '{LEGACY_BACKEND_CONFIG_FILE}' found without "
                f"'{PLUGINS_CONFIG_FILE}' in {config_dir}. Rename "
                f"'{label}/{LEGACY_BACKEND_CONFIG_FILE}' to '{label}/{PLUGINS_CONFIG_FILE}'."
            )
            raise PluginsConfigError(msg)
        if not path.exists():
            return {}
        with path.open(encoding="utf-8") as f:
            data = yaml.safe_load(f)
        if data is None:
            return {}
        if isinstance(data, dict):
            expanded = _expand_env_vars(data)
            return expanded if isinstance(expanded, dict) else {}
        msg = (
            f"'{label}/{PLUGINS_CONFIG_FILE}' must hold a mapping of settings, "
            f"not a {type(data).__name__}"
        )
        raise PluginsConfigError(msg)

    @classmethod
    @lru_cache(maxsize=1)
    def load_workflow(cls) -> dict[str, Any]:
        """Load workflow configuration."""
        return cls._load_config("app/workflow.yaml")

    @classmethod
    def clear_cache(cls) -> None:
        """Clear all cached configurations."""
        cls.load_settings.cache_clear()
        cls.load_metrics.cache_clear()
        cls.load_agent.cache_clear()
        cls.load_plugins.cache_clear()
        cls.load_workflow.cache_clear()
