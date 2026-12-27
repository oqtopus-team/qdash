"""Unified configuration loader for QDash.

Configuration has two layers: the bundled base directory (``get_config_dir``) and an
optional override directory (``get_config_override_dir``). A YAML file in the override
directory is deep-merged over the base file of the same relative path: mappings merge key
by key, and any other value, lists included, replaces the base value. Without an override
directory, or with an empty one, every loader returns exactly the base configuration.

The plugin configuration has one more layer: each ``plugins/<plugin id>.yaml`` of the override
directory holds one plugin's entry, ``enabled`` and ``config``, and is deep-merged over
``plugins.<plugin id>`` of the merged ``app/plugins.yaml`` (see :func:`load_plugins_layers`).

The workflow settings ``seed_import``, ``params_updater``, and ``github`` belong to the Qubex
plugin: ``plugins.qubex.config`` (usually ``config.d/plugins/qubex.yaml``) is merged over the
bundled ``app/workflow.yaml`` and the legacy override of that file (see
:meth:`ConfigLoader.load_workflow`).
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass
from functools import lru_cache
from typing import TYPE_CHECKING, Any, Final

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
    from collections.abc import Mapping
    from pathlib import Path

logger = logging.getLogger(__name__)

PLUGINS_CONFIG_FILE = "app/plugins.yaml"
LEGACY_BACKEND_CONFIG_FILE = "app/backend.yaml"
PLUGIN_OVERRIDE_DIR = "plugins"
"""Directory of the override layer that holds one ``<plugin id>.yaml`` per plugin."""
PLUGIN_OVERRIDE_SUFFIX = ".yaml"
PLUGIN_ENTRY_KEYS: Final = frozenset({"enabled", "config"})
"""The settings of one plugin entry, the fields of ``PluginEntryConfig``."""
WORKFLOW_CONFIG_FILE = "app/workflow.yaml"
WORKFLOW_PLUGIN_ID: Final = "qubex"
"""The plugin whose ``config`` holds the workflow settings of :data:`WORKFLOW_PLUGIN_KEYS`."""
WORKFLOW_PLUGIN_KEYS: Final = ("seed_import", "params_updater", "github")
"""The ``app/workflow.yaml`` settings an operator sets in ``plugins/qubex.yaml`` instead."""

# The id pattern of qdash.plugin_sdk.PluginSpec, repeated because it is private to the SDK.
_PLUGIN_ID_PATTERN: Final = re.compile(r"^[a-z][a-z0-9]*(?:[-_][a-z0-9]+)*$")
_ENV_REFERENCE: Final = re.compile(r"\$(\w+|\{[^}]*\})", re.ASCII)


class PluginsConfigError(ValueError):
    """``config/app/plugins.yaml`` is invalid; the message names each setting but no value."""


class PluginsConfigYamlError(PluginsConfigError):
    """A plugin configuration file ``path`` cannot be read as YAML; no text is quoted."""

    def __init__(self, path: Path, exc: BaseException) -> None:
        self.path = path
        super().__init__(f"'{path}' cannot be read as YAML: {describe_yaml_error(exc)}")


YAML_READ_ERRORS: Final = (OSError, ValueError, yaml.YAMLError)
"""What reading a YAML file can raise: I/O, decoding, syntax, and constructor errors.

PyYAML's constructors raise ``ValueError`` for an impossible value, such as the date
``2026-13-01``; ``UnicodeDecodeError`` is a ``ValueError`` too.
"""


def is_valid_plugin_id(value: object) -> bool:
    """Whether ``value`` is a plugin id, a lowercase name such as ``my-lab``.

    A plugin id holds no path separator, dot, or space, so it is safe as a file or
    directory name.
    """
    return isinstance(value, str) and _PLUGIN_ID_PATTERN.fullmatch(value) is not None


def describe_yaml_error(exc: BaseException) -> str:
    """Why a file is not valid YAML, without any of its text.

    PyYAML quotes the offending line in its messages, and even its problem text can quote
    input, such as an undefined alias or an unknown tag, which may be a password. Only a
    fixed message and the position are kept.
    """
    if isinstance(exc, yaml.MarkedYAMLError):
        mark = exc.problem_mark
        if mark is not None:
            return f"invalid YAML at line {mark.line + 1}, column {mark.column + 1}"
        return "invalid YAML"
    if isinstance(exc, yaml.YAMLError):
        return "invalid YAML"
    if isinstance(exc, UnicodeDecodeError):
        return "not UTF-8 text"
    if isinstance(exc, ValueError):
        # Raised by a constructor, such as for the date 2026-13-01; its text quotes the value.
        return "a value YAML cannot convert, such as an impossible date"
    if isinstance(exc, RuntimeError):
        return "a symbolic link that cannot be resolved"
    return f"cannot be read ({type(exc).__name__})"


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Deep merge two dictionaries, with override taking precedence."""
    result = base.copy()
    for key, value in override.items():
        if key in result and isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def _expandvars(text: str, environ: Mapping[str, str]) -> str:
    """``os.path.expandvars`` of POSIX, reading ``environ`` instead of ``os.environ``."""
    if "$" not in text:
        return text

    def substitute(match: re.Match[str]) -> str:
        name = match.group(1)
        if name.startswith("{"):
            name = name[1:-1]
        return environ.get(name, match.group(0))

    return _ENV_REFERENCE.sub(substitute, text)


def _expand_env_vars(value: Any, environ: Mapping[str, str] | None = None) -> Any:
    """Expand environment variable references in loaded YAML values.

    ``environ`` replaces the process environment, as ``qdash server config validate`` does.
    """
    if isinstance(value, str):
        return os.path.expandvars(value) if environ is None else _expandvars(value, environ)
    if isinstance(value, list):
        return [_expand_env_vars(item, environ) for item in value]
    if isinstance(value, dict):
        return {key: _expand_env_vars(item, environ) for key, item in value.items()}
    return value


@dataclass(frozen=True)
class PluginOverrideFile:
    """One ``plugins/<plugin id>.yaml`` of the override layer.

    ``problem`` says why the file cannot be used, without reading it: a name that is not a
    plugin id, a symbolic link out of the override directory, or an entry that is not a file.
    """

    path: Path
    plugin_id: str | None
    problem: str | None = None


def list_plugin_override_files(override_dir: Path | None) -> list[PluginOverrideFile]:
    """The ``plugins/*.yaml`` files of the override directory, sorted by name.

    Hidden files are skipped. Nothing is read: :func:`read_plugin_override_file` reads a file
    whose ``problem`` is ``None``.
    """
    if override_dir is None:
        return []
    directory = override_dir / PLUGIN_OVERRIDE_DIR
    try:
        if not directory.is_dir():
            return []
        root = override_dir.resolve()
        entries = sorted(directory.iterdir())
    except (OSError, RuntimeError) as exc:
        # The directory cannot be listed, as without read permission; report it as one entry.
        problem = f"the directory cannot be listed ({type(exc).__name__})"
        return [PluginOverrideFile(path=directory, plugin_id=None, problem=problem)]
    files: list[PluginOverrideFile] = []
    for path in entries:
        if path.name.startswith(".") or path.suffix != PLUGIN_OVERRIDE_SUFFIX:
            continue
        plugin_id = path.stem if is_valid_plugin_id(path.stem) else None
        files.append(
            PluginOverrideFile(
                path=path,
                plugin_id=plugin_id,
                problem=_override_file_problem(path, plugin_id, root),
            )
        )
    return files


def _override_file_problem(path: Path, plugin_id: str | None, root: Path) -> str | None:
    """Why the plugin file ``path`` cannot be used, or None; the file is not read."""
    if plugin_id is None:
        return "the file name is not a plugin id followed by .yaml, such as 'my-lab.yaml'"
    try:
        # strict: without it Python 3.13 resolves a loop silently. A loop raises
        # RuntimeError before Python 3.13 and OSError from it; a broken link, OSError.
        resolved = path.resolve(strict=True)
    except (OSError, RuntimeError):
        return "a symbolic link that cannot be resolved, such as a loop"
    if not resolved.is_relative_to(root):
        return f"a symbolic link out of the override directory {root}"
    try:
        is_file = path.is_file()
    except OSError as exc:
        return f"cannot be read ({type(exc).__name__})"
    return None if is_file else "not a regular file"


def read_plugin_override_file(
    file: PluginOverrideFile, environ: Mapping[str, str] | None = None
) -> dict[str, Any]:
    """The plugin entry of ``file``, with environment references expanded.

    An empty file is an empty entry. The messages name the file and, for an unknown setting,
    the setting, but never quote the file's text or values, which may hold a token.

    Raises:
        PluginsConfigError: ``file`` has a ``problem``, cannot be read as YAML, does not hold
            a mapping, or holds a setting other than ``enabled`` and ``config``.
    """
    if file.problem is not None:
        msg = f"'{file.path}': {file.problem}"
        raise PluginsConfigError(msg)
    try:
        data = yaml.safe_load(file.path.read_text(encoding="utf-8"))
    except YAML_READ_ERRORS as exc:
        error = PluginsConfigYamlError(file.path, exc)
    else:
        return _plugin_entry(file, data, environ)
    # Raised outside the handler: the cause and the context would quote the file's text.
    raise error


def _plugin_entry(
    file: PluginOverrideFile, data: object, environ: Mapping[str, str] | None
) -> dict[str, Any]:
    """Check the parsed ``data`` of ``file`` and expand its environment references."""
    if data is None:
        return {}
    if not isinstance(data, dict):
        msg = (
            f"'{file.path}' must hold a mapping with 'enabled' and 'config', "
            f"not a {type(data).__name__}"
        )
        raise PluginsConfigError(msg)
    unknown = sorted(str(key) for key in data if key not in PLUGIN_ENTRY_KEYS)
    if unknown:
        msg = (
            f"'{file.path}' sets {', '.join(repr(key) for key in unknown)}; a plugin file "
            "holds only 'enabled' and 'config', and the plugin's settings go under 'config'"
        )
        raise PluginsConfigError(msg)
    expanded = _expand_env_vars(data, environ)
    return expanded if isinstance(expanded, dict) else {}


def _read_plugins_layer(
    config_dir: Path, label: str, environ: Mapping[str, str] | None = None
) -> dict[str, Any]:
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
    try:
        with path.open(encoding="utf-8") as f:
            data = yaml.safe_load(f)
    except YAML_READ_ERRORS as exc:
        error = PluginsConfigYamlError(path, exc)
    else:
        return _plugins_layer_mapping(data, label, environ)
    # Raised outside the handler: the cause and the context would quote the file's text.
    raise error


def _plugins_layer_mapping(
    data: object, label: str, environ: Mapping[str, str] | None
) -> dict[str, Any]:
    """The parsed ``app/plugins.yaml`` of one layer, with environment references expanded."""
    if data is None:
        return {}
    if isinstance(data, dict):
        expanded = _expand_env_vars(data, environ)
        return expanded if isinstance(expanded, dict) else {}
    msg = (
        f"'{label}/{PLUGINS_CONFIG_FILE}' must hold a mapping of settings, "
        f"not a {type(data).__name__}"
    )
    raise PluginsConfigError(msg)


def load_plugins_layers(
    config_dir: Path, override_dir: Path | None, environ: Mapping[str, str] | None = None
) -> dict[str, Any]:
    """The plugin configuration of a base directory and an optional override directory.

    ``app/plugins.yaml`` of the override directory is deep-merged over the base file, then
    each ``plugins/<plugin id>.yaml`` of the override directory over ``plugins.<plugin id>``,
    in file name order. ``environ`` replaces the process environment for ``${NAME}``
    references.

    Raises:
        PluginsConfigError: A YAML root is not a mapping, a layer has only the legacy
            ``app/backend.yaml``, or a plugin file cannot be used (see
            :func:`read_plugin_override_file`).
    """
    config = _read_plugins_layer(config_dir, "config", environ)
    if override_dir is None:
        return config
    config = _deep_merge(config, _read_plugins_layer(override_dir, str(override_dir), environ))
    for file in list_plugin_override_files(override_dir):
        entry = read_plugin_override_file(file, environ)
        if entry and file.plugin_id is not None:
            config = _deep_merge(config, {"plugins": {file.plugin_id: entry}})
    return config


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

        The override layer's ``app/plugins.yaml`` is deep-merged over the base file, and
        each of its ``plugins/<plugin id>.yaml`` over that plugin's entry (see
        :func:`load_plugins_layers`). Returns an empty dict when no layer has a file or all
        are empty. A file whose YAML root is not a mapping, such as a list, raises instead of
        reading as an empty configuration. A legacy ``app/backend.yaml`` without
        ``app/plugins.yaml`` in the same layer raises instead of being read or ignored, so a
        deployment that has not renamed it fails with a migration hint rather than silently
        running without plugins.

        Raises:
            PluginsConfigError: A YAML root is not a mapping, a layer has only the legacy
                file, or a plugin file cannot be used.
        """
        return load_plugins_layers(cls.get_config_dir(), cls.get_config_override_dir())

    @classmethod
    @lru_cache(maxsize=1)
    def load_workflow(cls) -> dict[str, Any]:
        """Load the workflow configuration.

        Three layers are deep-merged, later ones winning: the bundled ``app/workflow.yaml``,
        the legacy ``app/workflow.yaml`` of the override directory, and the
        :data:`WORKFLOW_PLUGIN_KEYS` settings of ``plugins.qubex.config`` in the plugin
        configuration (:meth:`load_plugins`), such as ``config.d/plugins/qubex.yaml``. Other
        keys of that ``config`` are not workflow settings and are left out, and a plugin entry
        with ``enabled: false`` contributes nothing, as ``qdash server config validate`` does not
        check its ``config`` either.

        Raises:
            PluginsConfigError: The plugin configuration cannot be read, or the ``qubex``
                entry is invalid, such as an ``enabled`` that is not a boolean.
        """
        # Imported here: qdash.common.config.plugins imports this module.
        from pydantic import ValidationError

        from qdash.common.config.plugins import PluginEntryConfig, describe_validation_error

        config = cls._load_config(WORKFLOW_CONFIG_FILE)
        raw = (cls.load_plugins().get("plugins") or {}).get(WORKFLOW_PLUGIN_ID)
        if raw is None:
            return config
        # Read as PluginsConfig reads it, so `enabled: "false"`, `0`, or an expanded
        # ${VARIABLE} disables the plugin here exactly when it disables it everywhere else.
        try:
            entry = PluginEntryConfig.model_validate(raw)
        except ValidationError as exc:
            problem = describe_validation_error(exc)
            msg = f"Invalid plugin configuration of plugins.{WORKFLOW_PLUGIN_ID}: {problem}"
            # The cause would quote the values; drop it.
            raise PluginsConfigError(msg) from None
        if not entry.enabled:
            return config
        overrides = {key: entry.config[key] for key in WORKFLOW_PLUGIN_KEYS if key in entry.config}
        return _deep_merge(config, overrides)

    @classmethod
    def clear_cache(cls) -> None:
        """Clear all cached configurations."""
        cls.load_settings.cache_clear()
        cls.load_metrics.cache_clear()
        cls.load_agent.cache_clear()
        cls.load_plugins.cache_clear()
        cls.load_workflow.cache_clear()
