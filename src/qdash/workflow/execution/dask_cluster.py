"""Multiprocess Dask execution for the parallel calibration runners.

The ``run_*_parallel`` entry points of :mod:`.barriers.parallel_tasks` run their Prefect tasks
in a flow on a ``DaskTaskRunner`` with ``processes=True``: each task gets its own Python
process, which avoids qubex's global state (boxpool, device_controller) without locks.
This module sizes that cluster, works around Prefect logging in Dask worker processes,
and merges what the worker processes return.

Each call starts and closes its own ``LocalCluster`` unless it runs inside
:func:`persistent_dask_cluster`, which shares one cluster across the calls of a
calibration run.

The execution session submits its batches to the same clusters without Prefect tasks:
:func:`dask_client` connects a client to the scope's shared cluster, or to a cluster of
its own, and never becomes the default client.
"""

from __future__ import annotations

import logging
import os
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import cache
from importlib import import_module
from typing import TYPE_CHECKING, Any, Protocol, cast

from prefect import flow

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterable

    from qdash.workflow.execution.call_types import TargetResultsMap

# DaskTaskRunner is optional - only needed for multiprocess parallel execution
DaskTaskRunner: Any
LocalCluster: Any
try:
    prefect_dask: Any = import_module("prefect_dask")
    DaskTaskRunner = prefect_dask.DaskTaskRunner
    LocalCluster = import_module("distributed").LocalCluster

    _DASK_AVAILABLE = True
except ImportError:
    _DASK_AVAILABLE = False
    DaskTaskRunner = None
    LocalCluster = None
except Exception as exc:
    # psutil can observe a stale container PID while Dask determines CPU
    # affinity during import. Treat that environment race like an unavailable
    # optional runner, while allowing unrelated import failures to surface.
    if type(exc).__name__ != "NoSuchProcess":
        raise
    _DASK_AVAILABLE = False
    DaskTaskRunner = None
    LocalCluster = None

logger = logging.getLogger(__name__)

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


def _check_workers(n_workers: object) -> None:
    """Refuse a worker count that is not an ``int`` of at least 1 (a bool is not one).

    Raises:
        ValueError: ``n_workers`` is not a positive ``int``.
    """
    if isinstance(n_workers, bool) or not isinstance(n_workers, int) or n_workers < 1:
        raise ValueError(f"n_workers must be an int of at least 1, not {n_workers!r}")


def _cluster_kwargs(n_workers: int) -> dict[str, Any]:
    """Return the ``LocalCluster`` settings every multiprocess calibration cluster uses."""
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
    return cluster_kwargs


def get_dask_task_runner(n_workers: int | None = None) -> Any:
    """Get DaskTaskRunner configured for multiprocess execution.

    Args:
        n_workers: Number of Dask workers (parallel processes). ``None`` uses
            ``QDASH_MAX_PARALLEL_WORKERS`` (default 16).

    The scheduler allows no task failures: a hardware task whose worker
    process dies fails with ``KilledWorker`` instead of being replayed on
    another worker. The runner starts its own cluster even when a default Dask
    client of another cluster exists (see :func:`_isolated_runner_class`).

    Raises:
        ImportError: If prefect-dask is not installed
        ValueError: If ``n_workers`` or ``QDASH_MAX_PARALLEL_WORKERS`` is invalid
    """
    if n_workers is None:
        n_workers = resolve_max_parallel_workers()
    _check_workers(n_workers)
    if not _DASK_AVAILABLE:
        msg = (
            "prefect-dask is required for multiprocess parallel execution. "
            "Install with: pip install prefect-dask"
        )
        raise ImportError(msg)
    return _isolated_runner_class()(cluster_kwargs=_cluster_kwargs(n_workers))


class _Cluster(Protocol):
    """The part of ``distributed.LocalCluster`` a shared scope uses."""

    @property
    def scheduler_address(self) -> str: ...

    def close(self) -> None: ...


@cache
def _isolated_runner_class() -> Any:
    """``DaskTaskRunner`` that runs on its own cluster or its given address only.

    Prefect's runner first asks ``distributed.get_client()`` for a default client and
    submits to that client's cluster, ignoring both ``address`` and ``cluster_kwargs``. A
    default client of another cluster, which may replay a task whose worker died, must
    never run hardware tasks, so this runner connects to its ``address`` or starts a
    ``LocalCluster`` from its ``cluster_kwargs``, as Prefect does without a default client,
    and never becomes the default client itself. Built on first use, since prefect-dask
    is optional.
    """
    from prefect_dask.client import PrefectDaskClient

    class IsolatedDaskTaskRunner(DaskTaskRunner):
        @property
        def client(self) -> Any:
            if not self._client:
                if self.address:
                    self._connect_to = self.address
                else:
                    self._connect_to = self._cluster = self._exit_stack.enter_context(
                        LocalCluster(**self.cluster_kwargs)
                    )
                self._client = self._exit_stack.enter_context(
                    PrefectDaskClient(
                        self._connect_to, **{**self.client_kwargs, "set_as_default": False}
                    )
                )
            return self._client

    return IsolatedDaskTaskRunner


@dataclass(eq=False)
class _SharedCluster:
    """The cluster of one :func:`persistent_dask_cluster` scope, started on first use.

    Starting and closing hold ``lock``: a close waits for a start under way and closes
    what it started, and once closed the scope starts no cluster again, also from a
    context copied before it closed.
    """

    n_workers: int | None
    cluster: _Cluster | None = None
    closed: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock)

    def scheduler_address(self) -> str:
        """The scope's scheduler address, starting its cluster on first use.

        Raises:
            RuntimeError: The scope already exited.
        """
        with self.lock:
            if self.closed:
                raise RuntimeError("the shared Dask cluster of this scope is already closed")
            if self.cluster is None:
                # The calls of a run differ in task count, so the shared cluster is sized
                # to the server cap rather than to the first call. Each call still runs at
                # most ``task_count`` tasks at once (one thread per worker), so a step's
                # parallelism matches a per-call cluster of ``min(task_count, cap)``.
                n_workers = (
                    self.n_workers if self.n_workers is not None else resolve_max_parallel_workers()
                )
                # The cluster lives for the whole run; nobody reads its dashboard, so it
                # does not hold an HTTP port for that long.
                self.cluster = cast(
                    "_Cluster", LocalCluster(**_cluster_kwargs(n_workers), dashboard_address=None)
                )
            return self.cluster.scheduler_address

    def close(self) -> None:
        """Close the cluster, if one started, and refuse to start one from now on."""
        with self.lock:
            self.closed = True
            cluster, self.cluster = self.cluster, None
        if cluster is not None:
            cluster.close()


_shared_cluster: ContextVar[_SharedCluster | None] = ContextVar(
    "qdash_shared_dask_cluster", default=None
)


@contextmanager
def persistent_dask_cluster(n_workers: int | None = None) -> Generator[None]:
    """Share one multiprocess Dask cluster across the :func:`run_dask_flow` calls inside.

    The ``LocalCluster`` starts on the first call that has a task, so a scope that never
    runs a parallel step starts no process, and it closes when the scope exits, also on
    an exception. It uses the per-call cluster settings, including no task replay, and
    every call connects to it alone, never to a default Dask client of another cluster.

    A nested scope reuses the outer scope's cluster and ignores its own ``n_workers``,
    so a run never holds two clusters. Without prefect-dask the scope does nothing and
    :func:`run_dask_flow` fails as it does outside a scope. A failure to close the
    cluster after the body raised is logged, so the body's error propagates unmasked.

    Args:
        n_workers: Number of worker processes. ``None`` uses ``QDASH_MAX_PARALLEL_WORKERS``
            (default 16), read when the cluster starts.

    Raises:
        ValueError: ``n_workers`` is given but not an ``int`` of at least 1.
    """
    if n_workers is not None:
        _check_workers(n_workers)
    if not _DASK_AVAILABLE or _shared_cluster.get() is not None:
        yield
        return
    shared = _SharedCluster(n_workers)
    token = _shared_cluster.set(shared)
    try:
        yield
    except BaseException:
        try:
            shared.close()
        except Exception:
            logger.exception("Closing the shared Dask cluster failed")
        raise
    else:
        shared.close()
    finally:
        _shared_cluster.reset(token)


def run_dask_flow(
    flow_fn: Callable[..., TargetResultsMap], task_count: int, *args: Any
) -> TargetResultsMap:
    """Run ``flow_fn`` as a Prefect flow on a multiprocess Dask task runner.

    The cluster gets ``min(task_count, QDASH_MAX_PARALLEL_WORKERS)`` workers, so
    a step never starts processes it has no task for. With no tasks the flow
    does not run and no cluster starts. Inside :func:`persistent_dask_cluster`
    the flow runs on the scope's shared cluster instead, and only on it.

    The runner is built at call time so importing this module does not need
    prefect-dask. Prefect names the flow after ``flow_fn``.

    Raises:
        RuntimeError: The flow runs in the context of a scope that already exited.
    """
    if task_count < 1:
        return {}
    return flow(task_runner=_task_runner(task_count))(flow_fn)(*args)


def _task_runner(task_count: int) -> Any:
    """The Dask task runner of a call with ``task_count`` tasks (see :func:`run_dask_flow`)."""
    # Read the cap on every call so an invalid value fails before any cluster starts.
    max_workers = resolve_max_parallel_workers()
    shared = _shared_cluster.get()
    if shared is None:
        return get_dask_task_runner(min(task_count, max_workers))
    return _isolated_runner_class()(address=shared.scheduler_address())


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


def active_dask_scheduler_address() -> str | None:
    """The scheduler address of the enclosing :func:`persistent_dask_cluster` scope,
    starting its cluster on first use; ``None`` outside a scope (or without prefect-dask).

    Raises:
        RuntimeError: The scope already exited.
    """
    shared = _shared_cluster.get()
    return None if shared is None else shared.scheduler_address()


@contextmanager
def dask_client(n_workers: int | None = None) -> Generator[Any]:
    """A ``distributed.Client`` on the multiprocess calibration cluster.

    Inside :func:`persistent_dask_cluster` it connects to the scope's shared cluster, which
    it leaves running; outside, it starts a ``LocalCluster`` with the same settings (no
    task replay, one thread per worker) and closes both. The client is never the default
    Dask client, so no other code submits to it by accident, nor it to another cluster.

    Args:
        n_workers: Worker processes of a cluster of its own. ``None`` uses
            ``QDASH_MAX_PARALLEL_WORKERS`` (default 16). Ignored inside a scope.

    Raises:
        ImportError: ``distributed`` is not installed.
        ValueError: ``n_workers`` or ``QDASH_MAX_PARALLEL_WORKERS`` is invalid.
    """
    try:
        client_class = import_module("distributed").Client
    except ImportError as err:
        msg = "distributed is required for multiprocess execution: pip install 'prefect[dask]'"
        raise ImportError(msg) from err
    address = active_dask_scheduler_address()
    if address is not None:
        client = client_class(address, set_as_default=False)
        try:
            yield client
        finally:
            client.close()
        return
    if n_workers is None:
        n_workers = resolve_max_parallel_workers()
    _check_workers(n_workers)
    # Its HTTP server takes any free port: the default one may be another cluster's.
    cluster = import_module("distributed").LocalCluster(
        **_cluster_kwargs(n_workers), dashboard_address=":0"
    )
    try:
        client = client_class(cluster, set_as_default=False)
        try:
            yield client
        finally:
            client.close()
    finally:
        cluster.close()
