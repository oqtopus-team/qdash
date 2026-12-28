"""Path constants and resolvers shared between API and Workflow modules.

The constants name the container layout. ``resolve_config_dir`` and
``resolve_calib_data_base`` let a process outside the container, such as a standalone
worker on a lab host, read ``QDASH_CONFIG_DIR`` and ``CALIB_DATA_PATH`` instead, so the
host needs no ``/app`` symbolic links.

An installed ``qdash`` wheel carries the versioned defaults of ``config/app`` and
``config/domain`` under ``qdash/_resources/config`` (``BUNDLED_CONFIG_DIR``), the last
fallback of ``resolve_config_dir``, so a clean install starts without ``/app/config`` or
``--config-dir``. That directory is read-only: overrides go to the override layer.

``resolve_config_override_dir`` names the optional override layer: YAML files in it are
deep-merged over the bundled configuration of the same relative path, so a deployment can
change one key or add one file without copying the whole tree.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

from qdash.plugin_sdk.runtime import CONTAINER_CONFIG_DIR

if TYPE_CHECKING:
    from collections.abc import Mapping

CONFIG_DIR: Path = CONTAINER_CONFIG_DIR
"""Base directory for configuration files grouped under app/, domain/, and agent/."""

LOCAL_CONFIG_DIR: Path = Path(__file__).resolve().parents[4] / "config"
"""The repository's ``config/`` directory, for a process started from a source checkout."""

BUNDLED_CONFIG_DIR: Path = Path(__file__).resolve().parents[2] / "_resources" / "config"
"""The default configuration the ``qdash`` wheel bundles (``hatch_build.py``).

A source checkout has no such directory; it reads ``LOCAL_CONFIG_DIR`` instead.
"""

CONFIG_DIR_ENV = "QDASH_CONFIG_DIR"
"""Environment variable naming the configuration directory outside the container."""

CONFIG_OVERRIDE_DIR: Path = Path("/app/config.d")
"""Container mount point of the host-managed configuration override layer."""

CONFIG_OVERRIDE_DIR_ENV = "QDASH_CONFIG_OVERRIDE_DIR"
"""Environment variable naming the configuration override directory."""

CALIB_DATA_BASE: Path = Path("/app/calib_data")
"""Base directory for calibration data storage."""

CALIB_DATA_PATH_ENV = "CALIB_DATA_PATH"
"""Environment variable naming the calibration data directory outside the container."""

FIGURE_PREVIEW_CACHE_DIR_NAME = ".figure-preview-cache"
"""Default directory of the API's resized figures, under the calibration data directory."""

FIGURE_PREVIEW_CACHE_DIR_ENV = "QDASH_FIGURE_PREVIEW_CACHE_DIR"
"""Environment variable naming another directory for them, or turning the disk cache off."""

FIGURE_PREVIEW_CACHE_MARK = ".qdash-figprev"
"""Part of the name of every file in that cache, so one is recognized wherever it was left."""

_FIGURE_PREVIEW_CACHE_OFF = frozenset({"off", "none", "0"})

WORKFLOW_DIR: Path = Path("/app/qdash/workflow")
"""Base directory for workflow module."""

CALIBTASKS_DIR: Path = WORKFLOW_DIR / "calibtasks"
"""Directory containing calibration task definitions."""

TEMPLATES_DIR: Path = WORKFLOW_DIR / "templates"
"""Directory for flow templates."""

SERVICE_DIR: Path = WORKFLOW_DIR / "service"
"""Directory for calibration service modules."""


PROJECTS_DATA_DIR_NAME = "projects"
"""Directory under the calibration data root that holds each project's files."""

IMPORT_STAGING_DIR_NAME = "import-staging"
"""Directory of a project's uploaded archives, private to their uploaders."""


def env_dir(name: str, environ: Mapping[str, str] | None = None) -> Path | None:
    """The absolute directory the environment variable ``name`` names, or None when unset.

    A value that is empty or only whitespace counts as unset. ``environ`` defaults to the
    process environment; ``qdash server config`` passes a copy instead.
    """
    value = (os.environ if environ is None else environ).get(name, "").strip()
    return Path(value).expanduser().resolve() if value else None


def resolve_config_dir(environ: Mapping[str, str] | None = None) -> Path:
    """The configuration directory of this process.

    ``QDASH_CONFIG_DIR`` wins when set, then the container's ``/app/config`` when it
    exists, then the repository's ``config/``, then the defaults bundled in the installed
    package. Without any of them, ``/app/config`` is returned. The environment, or
    ``environ`` when given, is read on every call.
    """
    configured = env_dir(CONFIG_DIR_ENV, environ)
    if configured is not None:
        return configured
    for candidate in (CONFIG_DIR, LOCAL_CONFIG_DIR, BUNDLED_CONFIG_DIR):
        if candidate.exists():
            return candidate
    return CONFIG_DIR


def resolve_config_override_dir(
    config_dir: Path | None = None, environ: Mapping[str, str] | None = None
) -> Path | None:
    """The configuration override directory of this process, or None when there is none.

    ``QDASH_CONFIG_OVERRIDE_DIR`` wins when set, even when the directory does not exist
    (its files are then simply absent). Otherwise the container's ``/app/config.d``
    is used when it exists and ``config_dir``, the base configuration directory the caller
    reads, is omitted or is the container's ``/app/config``: a process reading another
    configuration tree, such as a test or a host worker with ``QDASH_CONFIG_DIR``, never
    picks up a stray container override. The environment is read on every call.
    """
    configured = env_dir(CONFIG_OVERRIDE_DIR_ENV, environ)
    if configured is not None:
        return configured
    if config_dir is not None and config_dir != CONFIG_DIR:
        return None
    return CONFIG_OVERRIDE_DIR if CONFIG_OVERRIDE_DIR.is_dir() else None


def resolve_calib_data_base(environ: Mapping[str, str] | None = None) -> Path:
    """The calibration data directory of this process.

    ``CALIB_DATA_PATH`` wins when set, otherwise the container's ``/app/calib_data``. The
    environment is read on every call. The Compose files set ``CALIB_DATA_PATH`` to
    ``/app/calib_data`` inside the API and worker containers, because ``.env`` uses the
    same name for the host directory the containers mount there.
    """
    return env_dir(CALIB_DATA_PATH_ENV, environ) or CALIB_DATA_BASE


def resolve_figure_preview_cache_dir(environ: Mapping[str, str] | None = None) -> Path | None:
    """The directory of the resized figures the API keeps on disk, or None when turned off.

    ``QDASH_FIGURE_PREVIEW_CACHE_DIR`` wins when set; ``off``, ``none``, or ``0`` turns the
    cache off, and a relative path is read against the calibration data directory, because the
    working directory of the API differs between deployments. Otherwise the cache lives in
    ``.figure-preview-cache`` under the calibration data directory. The environment is read on
    every call.

    Raises:
        OSError: If the path cannot be looked up.
        RuntimeError: If ``~user`` names no user, or, before Python 3.13, links form a loop.

    """
    value = (os.environ if environ is None else environ).get(FIGURE_PREVIEW_CACHE_DIR_ENV, "")
    configured = value.strip()
    if configured.lower() in _FIGURE_PREVIEW_CACHE_OFF:
        return None
    directory = Path(configured).expanduser() if configured else Path(FIGURE_PREVIEW_CACHE_DIR_NAME)
    return (resolve_calib_data_base(environ) / directory).resolve()
