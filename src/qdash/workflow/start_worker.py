"""Startup script for the Prefect worker with file logging configured.

The worker serves one work pool: ``--pool`` or ``QDASH_WORK_POOL``, ``user-flows-pool`` by
default. Its role, ``--role`` or ``QDASH_WORKER_ROLE``, decides what it sets up first:

- ``default``: the main worker, on ``user-flows-pool`` only. It creates the pool, registers
  every system flow, relocates legacy saved-flow deployments, and sets up the automations.
- ``backend`` (or ``--backend-only``): a worker for a backend's own ``work_pool`` in
  ``config/app/plugins.yaml``, which can run in a separate virtual environment or container.
  It creates its pool and registers only the system flows that run a backend on it.

Outside the container, logs go to ``QDASH_LOG_DIR`` when it is set, and otherwise fall back to
a per-user state directory when ``/app/logs`` cannot be created. ``QDASH_CONFIG_DIR`` and
``CALIB_DATA_PATH`` name the configuration and calibration data directories, so a worker on
a lab host needs no ``/app`` symbolic links.

The worker also sets the resource defaults the Compose files give the worker container
(:data:`RESOURCE_DEFAULTS`), so a worker started without Docker behaves the same. A variable
that is already set and not blank keeps its value.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from qdash.common.config.paths import (
    BUNDLED_CONFIG_DIR,
    CALIB_DATA_PATH_ENV,
    CONFIG_DIR_ENV,
    CONFIG_OVERRIDE_DIR_ENV,
    env_dir,
)
from qdash.common.work_pools import DEFAULT_WORK_POOL
from qdash.workflow.logging_config import setup_logging
from qdash.workflow.setup_work_pool import WORK_POOL_ENV, resolve_work_pool

WORKER_COMMAND = ("prefect", "worker", "start", "--pool", DEFAULT_WORK_POOL)
"""The Prefect worker the default role becomes once setup has run."""

WORKER_ROLE_ENV = "QDASH_WORKER_ROLE"
LOG_DIR_ENV = "QDASH_LOG_DIR"
DEFAULT_ROLE = "default"
BACKEND_ROLE = "backend"
_ROLES = (DEFAULT_ROLE, BACKEND_ROLE)

RESOURCE_DEFAULTS = {
    # One BLAS/OpenMP thread per process: each parallel Dask worker is its own process,
    # so per-library thread pools would oversubscribe the CPUs.
    "OMP_NUM_THREADS": "1",
    "OPENBLAS_NUM_THREADS": "1",
    "MKL_NUM_THREADS": "1",
    "NUMEXPR_NUM_THREADS": "1",
    "QDASH_MONGO_MAX_POOL_SIZE": "10",
}
"""The worker defaults ``compose.yaml`` and ``deploy/compose.yaml`` also set."""

_CONTAINER_LOG_DIR = "/app/logs"
_PREFECT_LOG_FILE_ENV = "PREFECT_LOGGING_HANDLERS_FILE_FILENAME"
# The setup scripts sit next to this file; running them from here makes the worker start
# from any working directory, not only the container's /app/qdash/workflow.
_SCRIPT_DIR = Path(__file__).resolve().parent


def _override_prefect_logging_yaml_path() -> Path | None:
    """``$QDASH_CONFIG_OVERRIDE_DIR/app/logging/prefect.yaml``, or None when it is unset."""
    override_dir = env_dir(CONFIG_OVERRIDE_DIR_ENV)
    return None if override_dir is None else override_dir / "app" / "logging" / "prefect.yaml"


def _configured_prefect_logging_yaml_path() -> Path | None:
    """``$QDASH_CONFIG_DIR/app/logging/prefect.yaml``, or None when the variable is unset."""
    config_dir = env_dir(CONFIG_DIR_ENV)
    return None if config_dir is None else config_dir / "app" / "logging" / "prefect.yaml"


def _prefect_logging_yaml_path() -> Path:
    return Path("/app/config/app/logging/prefect.yaml")


def _local_prefect_logging_yaml_path() -> Path:
    """The repository's ``prefect.yaml``, for a worker started from a source checkout."""
    return Path(_SCRIPT_DIR).parents[2] / "config" / "app" / "logging" / "prefect.yaml"


def _bundled_prefect_logging_yaml_path() -> Path:
    """The ``prefect.yaml`` bundled in the installed ``qdash`` package."""
    return BUNDLED_CONFIG_DIR / "app" / "logging" / "prefect.yaml"


def worker_command(work_pool: str) -> list[str]:
    """The Prefect worker command for ``work_pool``."""
    return [*WORKER_COMMAND[:-1], work_pool]


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Set up and start the QDash Prefect worker.")
    parser.add_argument("--pool", help=f"Work pool to serve (default: ${WORK_POOL_ENV})")
    parser.add_argument(
        "--role", choices=_ROLES, help=f"Worker role (default: ${WORKER_ROLE_ENV} or default)"
    )
    parser.add_argument(
        "--backend-only",
        action="store_true",
        help="Same as --role backend: serve one backend's work pool",
    )
    return parser.parse_args(argv)


def _resolve_role(args: argparse.Namespace) -> str:
    requested = BACKEND_ROLE if args.backend_only else str(args.role or "")
    role = requested or os.environ.get(WORKER_ROLE_ENV, "").strip().lower() or DEFAULT_ROLE
    if role not in _ROLES:
        msg = f"Invalid {WORKER_ROLE_ENV} {role!r}: use one of {', '.join(_ROLES)}"
        raise SystemExit(msg)
    return role


def _configure_prefect_logging(log_dir: Path) -> None:
    """Point Prefect at QDash's ``prefect.yaml`` and give its file handler ``log_dir``.

    Flow and task run logs then also go to ``<log dir>/prefect.log``. The file is looked
    up in the override layer ``QDASH_CONFIG_OVERRIDE_DIR``, then under ``QDASH_CONFIG_DIR``,
    then ``/app/config``, then the repository's ``config/``, then the defaults bundled in the
    installed package. Like every logging file, an override replaces the base file instead
    of being merged with it. Without any ``prefect.yaml``, Prefect keeps its own defaults.
    """
    if "PREFECT_LOGGING_SETTINGS_PATH" not in os.environ:
        candidates = (
            _override_prefect_logging_yaml_path(),
            _configured_prefect_logging_yaml_path(),
            _prefect_logging_yaml_path(),
            _local_prefect_logging_yaml_path(),
            _bundled_prefect_logging_yaml_path(),
        )
        for candidate in candidates:
            if candidate is not None and candidate.is_file():
                os.environ["PREFECT_LOGGING_SETTINGS_PATH"] = str(candidate)
                break

    if str(log_dir) != _CONTAINER_LOG_DIR:
        # prefect.yaml names /app/logs/prefect.log; Prefect lets this variable override it.
        os.environ.setdefault(_PREFECT_LOG_FILE_ENV, str(log_dir / "prefect.log"))


def _prepare_log_dir() -> Path:
    """Create the log directory: ``QDASH_LOG_DIR``, else ``/app/logs``, else a state dir.

    The path is absolute: the setup scripts run from the workflow directory, so a relative
    ``QDASH_LOG_DIR`` would otherwise point somewhere else for them.
    """
    configured = os.environ.get(LOG_DIR_ENV, "").strip()
    log_dir = Path(configured or _CONTAINER_LOG_DIR).expanduser().resolve()
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        if configured:
            raise
        state_home = os.environ.get("XDG_STATE_HOME") or "~/.local/state"
        log_dir = (Path(state_home).expanduser() / "qdash" / "logs").resolve()
        log_dir.mkdir(parents=True, exist_ok=True)
    return log_dir


def _prefer_own_environment() -> None:
    """Put this interpreter's ``bin`` directory first on ``PATH``.

    ``prefect`` is then the one installed next to this Python, so a worker started as
    ``.venv-my-lab/bin/python start_worker.py`` without activating the environment neither
    fails to find it nor runs another environment's. The path is not resolved: a virtual
    environment's ``python`` is a symbolic link to the base interpreter.
    """
    bin_dir = str(Path(sys.executable).parent)
    entries = os.environ.get("PATH", "").split(os.pathsep)
    if entries[0] != bin_dir:
        os.environ["PATH"] = os.pathsep.join([bin_dir, *(entry for entry in entries if entry)])


def _apply_resource_defaults() -> None:
    """Set each :data:`RESOURCE_DEFAULTS` variable that is unset or blank, as Compose does."""
    for name, value in RESOURCE_DEFAULTS.items():
        if not os.environ.get(name, "").strip():
            os.environ[name] = value


def _export_absolute_dirs() -> None:
    """Make the configuration, override, and calibration data directories absolute.

    The setup scripts run from the workflow directory, so they would resolve a relative
    value against it instead of the directory the worker was started from. An unset or
    blank variable is left as it is.
    """
    for name in (CONFIG_DIR_ENV, CONFIG_OVERRIDE_DIR_ENV, CALIB_DATA_PATH_ENV):
        directory = env_dir(name)
        if directory is not None:
            os.environ[name] = str(directory)


def _run_setup(role: str, work_pool: str) -> None:
    """Run the role's setup scripts on ``work_pool``; all arguments are fixed."""
    options: dict[str, Any] = {"cwd": _SCRIPT_DIR, "env": {**os.environ, WORK_POOL_ENV: work_pool}}
    if role == BACKEND_ROLE:
        # register_system_flows.py creates the pool before registering on it.
        subprocess.run(
            [sys.executable, "register_system_flows.py", "--backend-only"], check=True, **options
        )
        return
    subprocess.run([sys.executable, "setup_work_pool.py"], check=True, **options)
    subprocess.run([sys.executable, "register_system_flows.py"], check=True, **options)
    # Point deployments of flows saved before sources moved to MongoDB at the pull step.
    # It logs and continues on any failure, so it never blocks the worker from starting.
    subprocess.run([sys.executable, "relocate_user_flow_deployments.py"], check=False, **options)
    subprocess.run([sys.executable, "setup_automations.py"], check=True, **options)


def main(argv: list[str] | None = None) -> None:
    """Configure logging, run the setup scripts, then replace this process with the worker."""
    args = _parse_args(argv)
    role = _resolve_role(args)
    try:
        work_pool = resolve_work_pool(args.pool)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    if role == BACKEND_ROLE and work_pool == DEFAULT_WORK_POOL:
        msg = (
            f"A backend worker serves a backend's own work_pool; set {WORK_POOL_ENV} or --pool "
            f"to it. The main worker serves {DEFAULT_WORK_POOL}."
        )
        raise SystemExit(msg)
    if role == DEFAULT_ROLE and work_pool != DEFAULT_WORK_POOL:
        # The API reaches the agent candidate apply flow on the default pool only.
        msg = (
            f"The default worker serves {DEFAULT_WORK_POOL}, not {work_pool!r}; start a worker "
            f"for a backend's work_pool with {WORKER_ROLE_ENV}=backend or --backend-only."
        )
        raise SystemExit(msg)

    _apply_resource_defaults()
    log_dir = _prepare_log_dir()
    # The setup scripts and the worker inherit the resolved, absolute directories.
    os.environ[LOG_DIR_ENV] = str(log_dir)
    _export_absolute_dirs()
    _prefer_own_environment()
    setup_logging(service_name="worker")
    _configure_prefect_logging(log_dir)
    _run_setup(role, work_pool)
    command = worker_command(work_pool)
    # Replace this process instead of running a child, so the worker takes over its PID
    # (PID 1 in the container) and receives SIGTERM directly when the container stops.
    os.execvp(command[0], command)  # noqa: S606 - fixed argv, no shell


if __name__ == "__main__":
    main()
