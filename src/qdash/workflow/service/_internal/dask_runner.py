"""Multiprocess Dask execution for the parallel calibration runners.

The ``run_*_parallel`` entry points of :mod:`.scheduling_tasks` run their Prefect tasks
in a flow on a ``DaskTaskRunner`` with ``processes=True``: each task gets its own Python
process, which avoids qubex's global state (boxpool, device_controller) without locks.
This module sizes that cluster, works around Prefect logging in Dask worker processes,
and merges what the worker processes return.
"""

from __future__ import annotations

import logging
import os
from importlib import import_module
from typing import TYPE_CHECKING, Any

from prefect import flow

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from qdash.workflow.service._internal.types import TargetResultsMap

# DaskTaskRunner is optional - only needed for multiprocess parallel execution
DaskTaskRunner: Any
try:
    prefect_dask: Any = import_module("prefect_dask")
    DaskTaskRunner = prefect_dask.DaskTaskRunner

    _DASK_AVAILABLE = True
except ImportError:
    _DASK_AVAILABLE = False
    DaskTaskRunner = None
except Exception as exc:
    # psutil can observe a stale container PID while Dask determines CPU
    # affinity during import. Treat that environment race like an unavailable
    # optional runner, while allowing unrelated import failures to surface.
    if type(exc).__name__ != "NoSuchProcess":
        raise
    _DASK_AVAILABLE = False
    DaskTaskRunner = None

MAX_PARALLEL_WORKERS_ENV = "QDASH_MAX_PARALLEL_WORKERS"
_DEFAULT_DASK_WORKERS = 16
DASK_WORKER_MEMORY_LIMIT_ENV = "QDASH_DASK_WORKER_MEMORY_LIMIT"


def ensure_prefect_logging() -> None:
    """Ensure Prefect logging is configured in Dask worker processes.

    When using DaskTaskRunner with processes=True or remote clusters,
    the APILogHandler is not automatically attached to loggers in worker
    processes. This function manually sets up logging so that task logs
    appear in the Prefect UI.

    See: https://github.com/PrefectHQ/prefect/issues/18067
    """
    try:
        from prefect.logging.configuration import setup_logging
        from prefect.logging.handlers import APILogHandler

        setup_logging()

        # Dask worker processes may miss the APILogHandler; attach it manually.
        task_logger = logging.getLogger("prefect.task_runs")
        has_api_handler = any(isinstance(h, APILogHandler) for h in task_logger.handlers)

        if not has_api_handler:
            task_logger.addHandler(APILogHandler())
            prefect_logger = logging.getLogger("prefect")
            if not any(isinstance(h, APILogHandler) for h in prefect_logger.handlers):
                prefect_logger.addHandler(APILogHandler())

    except Exception:  # noqa: S110
        # Logging is best-effort; never fail a calibration because of it.
        pass


def flush_prefect_logs() -> None:
    """Flush all Prefect log handlers to ensure logs are sent to the API.

    This is critical for Dask worker processes where logs might not be
    flushed before the process exits. Must be called before task completion.

    See: https://github.com/PrefectHQ/prefect/issues/18067
    """
    try:
        from prefect.logging.handlers import APILogHandler

        for handler in logging.root.handlers:
            if isinstance(handler, APILogHandler):
                handler.flush()

        for name in ["prefect", "prefect.task_runs", "prefect.flow_runs"]:
            logger = logging.getLogger(name)
            for handler in logger.handlers:
                if isinstance(handler, APILogHandler):
                    handler.flush()
    except Exception:  # noqa: S110
        # Flushing is best-effort, like the handler setup above.
        pass


def resolve_max_parallel_workers() -> int:
    """Return the per-step Dask worker cap from ``QDASH_MAX_PARALLEL_WORKERS``.

    An unset or empty variable selects the default of 16 workers.

    Raises:
        ValueError: If the variable is not a base-10 integer of at least 1.
    """
    raw = os.environ.get(MAX_PARALLEL_WORKERS_ENV)
    if raw is None or raw == "":
        return _DEFAULT_DASK_WORKERS
    text = raw.strip()
    value = int(text) if text.isascii() and text.isdecimal() else 0
    if value < 1:
        msg = f"{MAX_PARALLEL_WORKERS_ENV} must be an integer of at least 1, got {raw!r}"
        raise ValueError(msg)
    return value


def resolve_dask_worker_memory_limit() -> str | None:
    """Return the per-worker memory limit from ``QDASH_DASK_WORKER_MEMORY_LIMIT``.

    The value is passed to Dask as is (for example ``2GiB``), so Dask pauses, spills or
    restarts a worker that outgrows it instead of letting the host run out of memory.
    An unset or blank variable keeps Dask's default limit.
    """
    raw = os.environ.get(DASK_WORKER_MEMORY_LIMIT_ENV, "").strip()
    return raw or None


def get_dask_task_runner(n_workers: int | None = None) -> Any:
    """Get DaskTaskRunner configured for multiprocess execution.

    Args:
        n_workers: Number of Dask workers (parallel processes). ``None`` uses
            ``QDASH_MAX_PARALLEL_WORKERS`` (default 16).

    The scheduler allows no task failures: a hardware task whose worker
    process dies fails with ``KilledWorker`` instead of being replayed on
    another worker.

    Raises:
        ImportError: If prefect-dask is not installed
        ValueError: If ``QDASH_MAX_PARALLEL_WORKERS`` is invalid
    """
    if n_workers is None:
        n_workers = resolve_max_parallel_workers()
    if not _DASK_AVAILABLE:
        msg = (
            "prefect-dask is required for multiprocess parallel execution. "
            "Install with: pip install prefect-dask"
        )
        raise ImportError(msg)
    cluster_kwargs: dict[str, Any] = {
        "n_workers": n_workers,
        "threads_per_worker": 1,
        "processes": True,
        # A task that was running when its worker died may have left the
        # hardware mid-measurement, so the scheduler must never resubmit it.
        "scheduler_kwargs": {"allowed_failures": 0},
    }
    memory_limit = resolve_dask_worker_memory_limit()
    if memory_limit is not None:
        cluster_kwargs["memory_limit"] = memory_limit
    return DaskTaskRunner(cluster_kwargs=cluster_kwargs)


def run_dask_flow(
    flow_fn: Callable[..., TargetResultsMap], task_count: int, *args: Any
) -> TargetResultsMap:
    """Run ``flow_fn`` as a Prefect flow on a multiprocess Dask task runner.

    The cluster gets ``min(task_count, QDASH_MAX_PARALLEL_WORKERS)`` workers, so
    a step never starts processes it has no task for. With no tasks the flow
    does not run and no cluster starts.

    The runner is built at call time so importing this module does not need
    prefect-dask. Prefect names the flow after ``flow_fn``.
    """
    if task_count < 1:
        return {}
    n_workers = min(task_count, resolve_max_parallel_workers())
    return flow(task_runner=get_dask_task_runner(n_workers))(flow_fn)(*args)


def _log_subprocess_failures(logger: Any, kind: str, results: TargetResultsMap) -> None:
    """Log error details from subprocesses, whose own logs do not propagate."""
    for target, target_result in results.items():
        if target_result.get("status") == "failed" and "error_details" in target_result:
            logger.error(
                "[From subprocess] Failed to calibrate %s %s:\n%s",
                kind,
                target,
                target_result["error_details"],
            )


def gather_subprocess_results(
    logger: Any, kind: str, results: Iterable[TargetResultsMap]
) -> TargetResultsMap:
    """Merge per-process results, logging each failure the subprocess reported."""
    merged: TargetResultsMap = {}
    for result in results:
        _log_subprocess_failures(logger, kind, result)
        merged.update(result)
    return merged
