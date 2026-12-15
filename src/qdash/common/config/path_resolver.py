"""Helpers for resolving runtime file paths across host and container modes."""

from __future__ import annotations

import keyword
import logging
import os
from pathlib import Path

from qdash.common.config.paths import (
    CALIB_DATA_BASE,
    CALIB_DATA_PATH_ENV,
    SERVICE_DIR,
    TEMPLATES_DIR,
    env_dir,
    resolve_calib_data_base,
)
from qdash.plugin_sdk.runtime import resolve_runtime_base_path

REPO_WORKFLOW_DIR = Path("src/qdash/workflow")

logger = logging.getLogger(__name__)


def _env_path(name: str) -> Path | None:
    """Resolve the env var to an absolute Path, or None if it is unset."""
    value = os.getenv(name)
    return Path(value).expanduser().resolve() if value is not None and value != "" else None


# Files only the core qdash.workflow.calibtasks package holds; a task directory has none.
_CORE_CALIBTASKS_MARKERS = ("__init__.py", "loader.py", "extensions.py")
_CORE_CALIBTASKS_TAIL = ("qdash", "workflow", "calibtasks")
_warned_core_calibtasks: set[Path] = set()


def is_core_calibtasks_package(path: Path) -> bool:
    """Return whether ``path`` is the core ``qdash.workflow.calibtasks`` package itself.

    Releases before 1.12.0 kept the built-in tasks there, and their ``.env.example`` set
    ``CALIB_TASKS_PATH`` to it (``/app/source/qdash/workflow/calibtasks`` in the API
    container). The tasks now ship with the plugins, so that directory holds no backend
    directory and would hide every built-in task. A directory with any backend directory,
    or without the package's own modules, is a custom task directory.
    """
    if path.parts[-len(_CORE_CALIBTASKS_TAIL) :] != _CORE_CALIBTASKS_TAIL:
        return False
    if not all((path / marker).is_file() for marker in _CORE_CALIBTASKS_MARKERS):
        return False
    return not any(
        child.is_dir() and is_extension_module_name(child.name) for child in path.iterdir()
    )


def resolve_custom_calibtasks_path() -> Path | None:
    """Return the task directory an operator configured, or None for the built-in tasks.

    ``CALIB_TASKS_PATH`` (or the legacy ``CALTASKS_PATH``) names it; a path that does not
    exist is ignored. Without one, the API serves the built-in task catalog manifest and
    never reads the workflow task sources. The core task package an earlier release's
    ``.env.example`` named is ignored with a warning, so it cannot hide the plugin tasks.
    """
    for name in ("CALIB_TASKS_PATH", "CALTASKS_PATH"):
        path = _env_path(name)
        if path is None or not path.exists():
            continue
        if is_core_calibtasks_package(path):
            if path not in _warned_core_calibtasks:
                _warned_core_calibtasks.add(path)
                logger.warning(
                    "%s=%s names the core qdash.workflow.calibtasks package, which holds no "
                    "tasks since 1.12.0; using the built-in plugin task catalog. Remove %s "
                    "from .env, or set it to a directory of custom tasks.",
                    name,
                    path,
                    name,
                )
            continue
        return path
    return None


CALIB_TASKS_EXTRA_PATHS_ENV = "CALIB_TASKS_EXTRA_PATHS"


def resolve_extra_calibtasks_paths() -> tuple[Path, ...]:
    """Return the custom task directories ``CALIB_TASKS_EXTRA_PATHS`` lists, in order.

    The value is an ``os.pathsep``-separated list (``:`` on Linux and macOS). Each
    directory mirrors the built-in layout, ``<backend>/**/*.py``, and adds to the built-in
    tasks instead of replacing them. Empty entries are skipped and repeated directories are
    kept once, at their first position. Directories that do not exist are returned too, so
    callers can report them; they contribute no tasks.
    """
    value = os.getenv(CALIB_TASKS_EXTRA_PATHS_ENV, "")
    entries = (entry.strip() for entry in value.split(os.pathsep))
    paths = (Path(entry).expanduser().resolve() for entry in entries if entry)
    return tuple(dict.fromkeys(paths))


def is_extension_module_name(name: str) -> bool:
    """Return whether a custom task directory loads a backend, package, or module of this name.

    The workflow imports, and the API catalog parses, only entries whose name (a module's
    without ``.py``) is a public Python identifier: hidden entries, names that start with
    ``_``, keywords, and names such as ``my-tasks`` are skipped by both.
    """
    return name.isidentifier() and not keyword.iskeyword(name) and not name.startswith("_")


def resolve_workflow_path(container_path: Path, relative_path: str) -> Path:
    """Resolve a workflow path for host and container execution."""
    return resolve_runtime_base_path(
        env_name=None,
        container_path=container_path,
        repo_local_path=REPO_WORKFLOW_DIR / relative_path,
    )


def resolve_workflow_templates_dir() -> Path:
    """Resolve the workflow templates directory."""
    return resolve_workflow_path(TEMPLATES_DIR, "templates")


def resolve_workflow_service_dir() -> Path:
    """Resolve the workflow service helpers directory."""
    return resolve_workflow_path(SERVICE_DIR, "service")


def resolve_calib_data_path(path: str | Path) -> Path:
    """Resolve a calibration data path stored from either host or container runtime.

    Workflow workers commonly store figure paths using the container mount point
    (``/app/calib_data``). When the API runs directly on the host for local
    development, those paths need to be read through ``CALIB_DATA_PATH`` instead.
    """
    candidate = Path(path)
    if candidate.exists():
        return candidate

    try:
        relative_path = candidate.relative_to(CALIB_DATA_BASE)
    except ValueError:
        return candidate

    mapped = _host_calib_data_base() / relative_path
    return mapped if mapped.exists() else candidate


def _host_calib_data_base() -> Path:
    """``CALIB_DATA_PATH``, normalized as the writers read it, else ``./calib_data``.

    The same normalization as ``resolve_calib_data_base`` keeps the files a process writes
    inside the tree it serves.
    """
    return env_dir(CALIB_DATA_PATH_ENV) or Path("calib_data").resolve()


class PathOutsideCalibData(ValueError):
    """A client asked for a file outside the calibration data tree."""


def calib_data_roots() -> tuple[Path, ...]:
    """Directories whose files the API may serve back to clients."""
    return tuple(
        dict.fromkeys(root.resolve() for root in (CALIB_DATA_BASE, _host_calib_data_base()))
    )


def resolve_served_calib_data_path(path: str | Path) -> Path:
    """Resolve a client-supplied calibration data path for reading.

    Paths stored by the workflow are absolute, so endpoints take them from the
    client. The resolved file (``..`` and symlinks followed) must stay inside the
    calibration data tree; anything else is refused, so an endpoint cannot be
    used to read arbitrary server files.

    Raises:
        PathOutsideCalibData: If the path leaves the calibration data tree.

    """
    resolved = resolve_calib_data_path(path).resolve()
    if not any(resolved.is_relative_to(root) for root in calib_data_roots()):
        raise PathOutsideCalibData(str(path))
    return resolved


def execution_calib_data_dir(username: str, execution_id: str) -> Path:
    """Resolve the calibration data directory for a specific execution.

    Equivalent to ``PathResolver.execution_data_dir`` in
    ``qdash.workflow.paths``, but usable from modules that should not depend
    on the workflow package.

    Args:
        username: Username the execution belongs to
        execution_id: Execution ID in the format "YYYYMMDD-NNN"

    Returns:
        Path to the execution's calibration data directory
        (``<CALIB_DATA_PATH or /app/calib_data> / username / date_str / index``).

    Raises:
        ValueError: If execution_id does not contain a "-" separator.

    """
    date_str, separator, index = execution_id.partition("-")
    if not separator:
        raise ValueError(
            f"execution_id must be in the format 'YYYYMMDD-NNN', got: {execution_id!r}"
        )
    return resolve_calib_data_base() / username / date_str / index
