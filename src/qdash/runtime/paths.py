"""Directories of a QDash process started by the ``qdash`` command.

The server and the worker read their directories from the environment:
``QDASH_CONFIG_DIR`` (configuration tree), ``QDASH_CONFIG_OVERRIDE_DIR`` (site overrides
merged over it), ``QDASH_LOG_DIR`` (log files), ``CALIB_DATA_PATH`` (calibration data),
``QUBEX_CONFIG_PATH`` and its legacy name ``CONFIG_PATH`` (a backend's configuration
repository), and ``CALIB_TASKS_EXTRA_PATHS``
(custom task directories, separated by ``os.pathsep``). The command-line options of
``qdash server start`` and ``qdash worker start`` set some of those variables, and every
value, set by an option or inherited, is exported as an absolute path, as is the file
``AGENT_RUNTIME_TOKEN_FILE`` names. A relative value is therefore read against the
directory the command was started from, not against the working directory of a setup script
or a reloaded server process, and nothing assumes the repository or ``/app`` layout.

``QDASH_HOME`` names the application home directory. It is separate from the SDK's
``config.toml``, which ``qdash config init`` writes under ``$XDG_CONFIG_HOME/qdash``:
:func:`sdk_config_conflicts` reports a home or override directory placed there.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping, MutableMapping

# The names match qdash.common.config.paths and qdash.workflow.start_worker; they are
# repeated here so that resolving paths imports neither the server nor the workflow code.
CONFIG_DIR_ENV = "QDASH_CONFIG_DIR"
LOG_DIR_ENV = "QDASH_LOG_DIR"
CALIB_DATA_PATH_ENV = "CALIB_DATA_PATH"
HOME_ENV = "QDASH_HOME"
# As in qdash.common.config.paths and qdash.common.config.path_resolver.
CONFIG_OVERRIDE_DIR_ENV = "QDASH_CONFIG_OVERRIDE_DIR"
CALIB_TASKS_EXTRA_PATHS_ENV = "CALIB_TASKS_EXTRA_PATHS"
# Read by the backend plugins, such as qdash_qubex.config.paths; CONFIG_PATH is the legacy name.
QUBEX_CONFIG_PATH_ENV = "QUBEX_CONFIG_PATH"
CONFIG_PATH_ENV = "CONFIG_PATH"
CONFIG_TREE_ENVS = (QUBEX_CONFIG_PATH_ENV, CONFIG_PATH_ENV)
"""The variables naming the backend configuration tree, in precedence order."""

PATH_ENVS = (
    CONFIG_DIR_ENV,
    CONFIG_OVERRIDE_DIR_ENV,
    LOG_DIR_ENV,
    CALIB_DATA_PATH_ENV,
    QUBEX_CONFIG_PATH_ENV,
    CONFIG_PATH_ENV,
)
"""The directory variables :func:`apply_path_overrides` exports as absolute paths."""

PATH_LIST_ENVS = (CALIB_TASKS_EXTRA_PATHS_ENV,)
"""The ``os.pathsep``-separated lists whose every entry is exported as an absolute path."""

# As in qdash.common.capabilities and qdash.api.services.agent.pi_chat.config.
AGENT_RUNTIME_TOKEN_FILE_ENV = "AGENT_RUNTIME_TOKEN_FILE"  # noqa: S105 - the name of a variable
PATH_FILE_ENVS = (AGENT_RUNTIME_TOKEN_FILE_ENV,)
"""Files exported as absolute paths, so the API reads the file the command was given.

A value whose ``~user`` names no user is left as it is: ``qdash server config validate``
reports it, and the API finds no file there.
"""


@dataclass(frozen=True)
class PathOverrides:
    """Directories given on the command line; None keeps the inherited variable."""

    config_dir: str | None = None
    log_dir: str | None = None
    calib_data_dir: str | None = None
    config_override_dir: str | None = None

    def by_env(self) -> dict[str, str | None]:
        """The overrides keyed by the environment variable each one sets."""
        return {
            CONFIG_DIR_ENV: self.config_dir,
            CONFIG_OVERRIDE_DIR_ENV: self.config_override_dir,
            LOG_DIR_ENV: self.log_dir,
            CALIB_DATA_PATH_ENV: self.calib_data_dir,
            QUBEX_CONFIG_PATH_ENV: None,
            CONFIG_PATH_ENV: None,
        }


def select_config_tree(environ: Mapping[str, str]) -> tuple[str, str] | None:
    """The variable that names the backend configuration tree, with its value; None if unset.

    The first of :data:`CONFIG_TREE_ENVS` that names an existing directory wins, as in the
    plugins' resolver (``qdash.plugin_sdk.resolve_plugin_data_dir``), so a legacy
    ``CONFIG_PATH`` naming a directory beats a ``QUBEX_CONFIG_PATH`` naming none. Without
    one, the first that is set wins. A blank variable counts as unset.
    """
    given = [(name, value) for name in CONFIG_TREE_ENVS if (value := environ.get(name, "").strip())]
    for name, value in given:
        if Path(value).expanduser().is_dir():
            return name, value
    return given[0] if given else None


def _absolute(value: str, cwd: Path) -> Path:
    path = Path(value).expanduser()
    return (path if path.is_absolute() else cwd / path).resolve()


def apply_path_overrides(
    overrides: PathOverrides,
    environ: MutableMapping[str, str] | None = None,
    *,
    cwd: Path | None = None,
) -> dict[str, Path]:
    """Export the directory variables as absolute paths and return the ones that are set.

    An override replaces the inherited value. A relative path, given or inherited, is
    resolved against ``cwd`` (the current directory by default). A variable that is unset
    or blank and has no override stays as it is, so each process keeps its own default.
    Each entry of a list variable (:data:`PATH_LIST_ENVS`) is resolved the same way and
    empty entries are dropped; the lists are not part of the returned mapping.
    """
    env = os.environ if environ is None else environ
    base = Path.cwd() if cwd is None else cwd
    resolved: dict[str, Path] = {}
    for name, override in overrides.by_env().items():
        value = (override if override is not None else env.get(name, "")).strip()
        if not value:
            continue
        path = _absolute(value, base)
        env[name] = str(path)
        resolved[name] = path
    for name in PATH_LIST_ENVS:
        entries = [entry.strip() for entry in env.get(name, "").split(os.pathsep)]
        if any(entries):
            env[name] = os.pathsep.join(str(_absolute(entry, base)) for entry in entries if entry)
    for name in PATH_FILE_ENVS:
        value = env.get(name, "").strip()
        if not value:
            continue
        try:
            env[name] = str(_absolute(value, base))
        except RuntimeError:  # an unknown ~user, or no home directory to expand ~ against
            continue
    return resolved


def qdash_home(environ: MutableMapping[str, str] | None = None) -> Path:
    """The QDash application home: ``QDASH_HOME``, else ``$XDG_DATA_HOME/qdash``.

    ``XDG_DATA_HOME`` defaults to ``~/.local/share``. The directory is not created.
    """
    env = os.environ if environ is None else environ
    configured = env.get(HOME_ENV, "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    data_home = env.get("XDG_DATA_HOME", "").strip()
    base = Path(data_home).expanduser() if data_home else Path.home() / ".local" / "share"
    return (base / "qdash").resolve()


def sdk_config_dir(environ: Mapping[str, str] | None = None) -> Path:
    """The directory of the SDK's ``config.toml``: ``$XDG_CONFIG_HOME/qdash``.

    ``XDG_CONFIG_HOME`` defaults to ``~/.config``. The server never reads this directory.
    """
    env = os.environ if environ is None else environ
    config_home = env.get("XDG_CONFIG_HOME", "").strip()
    base = Path(config_home).expanduser() if config_home else Path.home() / ".config"
    return (base / "qdash").resolve()


def sdk_config_conflicts(home: Path | None, environ: Mapping[str, str] | None = None) -> list[str]:
    """Warnings for an instance home or override directory inside :func:`sdk_config_dir`.

    ``home`` is the instance home, or None when the command manages none. The override
    directory is ``QDASH_CONFIG_OVERRIDE_DIR`` when it is set. Server files there would sit
    next to the SDK's ``config.toml``, which is for clients only.
    """
    env = os.environ if environ is None else environ
    sdk_dir = sdk_config_dir(env)
    candidates: list[tuple[str, Path]] = []
    if home is not None:
        candidates.append((HOME_ENV, home.expanduser().resolve()))
    override = env.get(CONFIG_OVERRIDE_DIR_ENV, "").strip()
    if override:
        candidates.append((CONFIG_OVERRIDE_DIR_ENV, Path(override).expanduser().resolve()))
    return [
        f"{name} {path} is inside {sdk_dir}, the directory of the QDash SDK's config.toml; "
        "keep server files elsewhere, such as the default ~/.local/share/qdash"
        for name, path in candidates
        if path.is_relative_to(sdk_dir)
    ]
