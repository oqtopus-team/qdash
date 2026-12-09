"""Helpers for resolving runtime file paths across host and container modes."""

from __future__ import annotations

import keyword
import os
from pathlib import Path

from qdash.common.config.paths import (
    CALIB_DATA_BASE,
    QUBEX_CONFIG_BASE,
    SERVICE_DIR,
    TEMPLATES_DIR,
    USER_FLOWS_DIR,
)

REPO_WORKFLOW_DIR = Path("src/qdash/workflow")
REPO_QUBEX_CONFIG_BASE = Path("config/qubex-config")


def _env_path(name: str) -> Path | None:
    """Resolve the env var to an absolute Path, or None if it is unset."""
    value = os.getenv(name)
    return Path(value).expanduser().resolve() if value is not None and value != "" else None


def _first_existing_env_path(*names: str) -> Path | None:
    """Return the resolved path of the first env var whose path exists, or None."""
    for name in names:
        env_value = _env_path(name)
        if env_value is not None and env_value.exists():
            return env_value
    return None


def _resolve_runtime_base_path(
    *,
    env_name: str | tuple[str, ...] | None,
    container_path: Path,
    repo_local_path: Path | None = None,
) -> Path:
    """Resolve a base path with explicit env, container, then repo-local fallback."""
    if env_name is not None and len(env_name) > 0:
        env_names = (env_name,) if isinstance(env_name, str) else env_name
        env_value = _first_existing_env_path(*env_names)
        if env_value is not None:
            return env_value
    if container_path.exists():
        return container_path
    if repo_local_path is not None:
        return repo_local_path.resolve()
    return container_path


def resolve_config_base_path() -> Path:
    """Resolve the Qubex backend configuration tree for host and container execution."""
    return _resolve_runtime_base_path(
        env_name="CONFIG_PATH",
        container_path=QUBEX_CONFIG_BASE,
        repo_local_path=REPO_QUBEX_CONFIG_BASE,
    )


def resolve_custom_calibtasks_path() -> Path | None:
    """Return the task directory an operator configured, or None for the built-in tasks.

    ``CALIB_TASKS_PATH`` (or the legacy ``CALTASKS_PATH``) names it; a path that does not
    exist is ignored. Without one, the API serves the built-in task catalog manifest and
    never reads the workflow task sources.
    """
    return _first_existing_env_path("CALIB_TASKS_PATH", "CALTASKS_PATH")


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
    return _resolve_runtime_base_path(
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


def resolve_user_flows_dir() -> Path:
    """Resolve the user flows directory used by the current runtime."""
    return resolve_workflow_path(USER_FLOWS_DIR, "user_flows")


def to_container_user_flow_path(file_path: Path, *, runtime_user_flows_dir: Path) -> Path:
    """Map a runtime-local user flow path to the workflow worker container path."""
    try:
        return USER_FLOWS_DIR / file_path.relative_to(runtime_user_flows_dir)
    except ValueError:
        return file_path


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

    local_base = Path(os.getenv("CALIB_DATA_PATH", "calib_data")).expanduser()
    mapped = local_base / relative_path
    return mapped if mapped.exists() else candidate


class PathOutsideCalibData(ValueError):
    """A client asked for a file outside the calibration data tree."""


def calib_data_roots() -> tuple[Path, ...]:
    """Directories whose files the API may serve back to clients."""
    local_base = Path(os.getenv("CALIB_DATA_PATH", "calib_data")).expanduser()
    return tuple(dict.fromkeys(root.resolve() for root in (CALIB_DATA_BASE, local_base)))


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
        (``CALIB_DATA_BASE / username / date_str / index``).

    Raises:
        ValueError: If execution_id does not contain a "-" separator.

    """
    date_str, separator, index = execution_id.partition("-")
    if not separator:
        raise ValueError(
            f"execution_id must be in the format 'YYYYMMDD-NNN', got: {execution_id!r}"
        )
    return CALIB_DATA_BASE / username / date_str / index
