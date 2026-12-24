"""Directories of a QDash process started by the ``qdash`` command.

The server and the worker read their directories from the environment:
``QDASH_CONFIG_DIR`` (configuration tree), ``QDASH_LOG_DIR`` (log files), and
``CALIB_DATA_PATH`` (calibration data). The command-line options of ``qdash server start``
and ``qdash worker start`` set those variables, and every value, set by an option or
inherited, is exported as an absolute path. A relative value is therefore read against the
directory the command was started from, not against the working directory of a setup script
or a reloaded server process, and nothing assumes the repository or ``/app`` layout.

``QDASH_HOME`` names the application home directory. It is separate from the SDK's
``config.toml``, which ``qdash config init`` writes under ``$XDG_CONFIG_HOME/qdash``.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import MutableMapping

# The names match qdash.common.config.paths and qdash.workflow.start_worker; they are
# repeated here so that resolving paths imports neither the server nor the workflow code.
CONFIG_DIR_ENV = "QDASH_CONFIG_DIR"
LOG_DIR_ENV = "QDASH_LOG_DIR"
CALIB_DATA_PATH_ENV = "CALIB_DATA_PATH"
HOME_ENV = "QDASH_HOME"

PATH_ENVS = (CONFIG_DIR_ENV, LOG_DIR_ENV, CALIB_DATA_PATH_ENV)
"""The directory variables :func:`apply_path_overrides` exports as absolute paths."""


@dataclass(frozen=True)
class PathOverrides:
    """Directories given on the command line; None keeps the inherited variable."""

    config_dir: str | None = None
    log_dir: str | None = None
    calib_data_dir: str | None = None

    def by_env(self) -> dict[str, str | None]:
        """The overrides keyed by the environment variable each one sets."""
        return {
            CONFIG_DIR_ENV: self.config_dir,
            LOG_DIR_ENV: self.log_dir,
            CALIB_DATA_PATH_ENV: self.calib_data_dir,
        }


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
