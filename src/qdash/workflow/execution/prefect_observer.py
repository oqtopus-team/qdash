"""The scheduler's batches as Prefect task runs, so the Prefect UI shows them run in parallel.

Scheduling stays with the core ``Scheduler`` and the session's driver (and ``dask_executor`` for worker
processes): Prefect never decides what runs, nor where, nor retries anything. Each batch the
driver actually runs is one Prefect task run, made by wrapping that batch's own execution on
the driver's worker thread (its wait for a Dask worker process, or its run in this process)
in a Prefect ``@task``. Nothing is recorded after the fact, and an op is never a task run of
its own.

Outside a Prefect flow run (unit tests, a CLI run, an embedded session) a batch runs as it is:
no Prefect task, no API call. Prefect itself is imported only inside a flow run.

The task run's state follows the batch (see :class:`BatchTelemetry`):

- ``Completed``: every op succeeded (``succeeded``); some ops failed while others succeeded
  (``partial``), each failure being reported per op as before; or the batch was withdrawn
  before it measured (``not_run``: its inputs changed or expired, and the scheduler runs its
  ops again in a later batch).
- ``Failed``: the batch raised or ended with an error of its own (a worker or session
  failure, an ambiguous outcome), or every op of it failed.
- ``Cancelled``: the run was interrupted before the batch measured.

A batch that raises propagates the same exception to the driver as without Prefect, and a
Prefect failure before the batch started (the API unreachable) runs it without a task run:
observation never changes what is measured.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from functools import cache
from typing import TYPE_CHECKING, Any, Final, Generic, Literal, TypeVar, cast

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

__all__ = [
    "BatchObserver",
    "BatchOutcomeKind",
    "BatchTelemetry",
    "batch_run_name",
    "flow_run_active",
]

logger = logging.getLogger(__name__)

T = TypeVar("T")

BatchOutcomeKind = Literal["succeeded", "partial", "failed", "not_run", "cancelled"]
"""How a batch ended, as its task run reports it."""

_SHOWN_TARGETS: Final = 4
"""A run name lists this many targets; more are cut to the first ones and a count."""


@dataclass(frozen=True)
class BatchTelemetry:
    """How a batch ended and where it ran.

    Attributes:
        outcome: How it ended (see the module docstring).
        worker_id: The Dask worker that ran it, or the driver thread for a batch run in
            this process; ``None`` when unknown.
        worker_pid: The process that ran it; ``None`` when unknown.
        session_recreated: Whether its backend session was set up again for it.
        message: Why it failed or did not run, or a summary of its ops.

    """

    outcome: BatchOutcomeKind
    worker_id: str | None = None
    worker_pid: int | None = None
    session_recreated: bool = False
    message: str = ""


def flow_run_active() -> bool:
    """Whether this runs in a Prefect flow run (Prefect installed and a flow run current)."""
    try:
        from prefect.context import FlowRunContext
    except ImportError:
        return False
    context = FlowRunContext.get()
    try:
        return isinstance(context, FlowRunContext) and context.flow_run is not None
    except TypeError:
        # A stand-in for Prefect (a test double): no real flow run to report to.
        return False


def batch_run_name(task_name: str, targets: Sequence[str]) -> str:
    """The task run name of a batch: ``CheckRabi[0,4,8,12]``, ``CheckRabi[0,4,8,+13]`` for
    sixteen targets, ``CheckCrossResonance[0-1,8-9]`` for couplings."""
    shown = list(targets)
    if len(shown) > _SHOWN_TARGETS:
        kept = _SHOWN_TARGETS - 1
        shown = [*shown[:kept], f"+{len(targets) - kept}"]
    return f"{task_name}[{','.join(shown)}]"


class _ObservedBatch(Generic[T]):
    """One batch's execution as its task run runs it, and what became of it."""

    def __init__(
        self,
        *,
        batch_id: str,
        task_name: str,
        targets: tuple[str, ...],
        run: Callable[[], T],
        report: Callable[[T], BatchTelemetry],
        observer: BatchObserver,
    ) -> None:
        self.batch_id = batch_id
        self.task_name = task_name
        self.targets = targets
        self.run = run
        self.report = report
        self.observer = observer
        self.started = False
        self.finished = False
        self.result: T | None = None
        self.raised: BaseException | None = None


def _fields(batch: _ObservedBatch[Any], **more: object) -> dict[str, object]:
    return {
        "batch_id": batch.batch_id,
        "task_name": batch.task_name,
        "targets": list(batch.targets),
        **more,
    }


def _line(event: str, fields: dict[str, object]) -> str:
    return f"Workflow batch {event}: " + " ".join(f"{key}={value}" for key, value in fields.items())


def _log(run_logger: Any, level: str, event: str, fields: dict[str, object]) -> None:
    """Write one telemetry line, best effort: a log that fails (a full disk, a closed API
    connection) never changes what is measured or reported."""
    try:
        getattr(run_logger, level)(_line(event, fields), extra={"workflow_batch": fields})
    except Exception:
        logger.warning("The %s log of batch %s was not written", event, fields["batch_id"])


def _run_logger() -> Any:
    """The task run's logger, else this module's: observation never stops a batch."""
    try:
        from prefect import get_run_logger

        return get_run_logger()
    except Exception:
        return logger


def _run_observed(batch: _ObservedBatch[Any]) -> Any:
    """The body of a batch's task run: the batch's own execution, logged, ending in the
    state its outcome calls for.

    ``batch.started`` is set right before the batch runs, never earlier, so a failure of
    anything before it (its start log, say) leaves the batch to run without a task run.
    """
    from prefect.states import Cancelled, Completed, Failed

    run_logger = _run_logger()
    _log(run_logger, "info", "started", _fields(batch, active_concurrency=batch.observer.active))
    began = time.monotonic()
    try:
        batch.started = True
        batch.result = batch.run()
    except BaseException as err:
        batch.raised = err
        raised = _fields(
            batch,
            active_concurrency=batch.observer.active,
            elapsed_s=round(time.monotonic() - began, 3),
            outcome="raised",
            error=f"{type(err).__name__}: {err}",
        )
        _log(run_logger, "exception", "raised", raised)
        raise
    finally:
        batch.finished = True
    telemetry = batch.report(batch.result)
    ended = _fields(
        batch,
        worker_id=telemetry.worker_id,
        worker_pid=telemetry.worker_pid,
        active_concurrency=batch.observer.active,
        session_recreated=telemetry.session_recreated,
        elapsed_s=round(time.monotonic() - began, 3),
        outcome=telemetry.outcome,
    )
    if telemetry.message:
        ended["message"] = telemetry.message
    message = telemetry.message or telemetry.outcome
    if telemetry.outcome == "failed":
        _log(run_logger, "error", "failed", ended)
        return Failed(message=message)
    if telemetry.outcome == "cancelled":
        _log(run_logger, "warning", "cancelled", ended)
        return Cancelled(message=message)
    _log(run_logger, "info", "completed", ended)
    return Completed(message=message)


@cache
def _batch_task() -> Any:
    """The Prefect task every batch's task run is a copy of, made on first use."""
    from prefect import task
    from prefect.cache_policies import NO_CACHE

    return task(
        name="workflow-batch",
        cache_policy=NO_CACHE,
        retries=0,
        log_prints=False,
        persist_result=False,
    )(_run_observed)


class BatchObserver:
    """Counts the batches of one run that execute at once, and runs each one as a Prefect
    task run when the run is part of a Prefect flow run.

    Whether it observes is decided when it is made, on the driver's thread; the driver's
    worker threads must carry that thread's context (see
    :class:`~qdash.workflow.execution.worker_pool.WorkerPool`).
    """

    def __init__(self, *, enabled: bool | None = None) -> None:
        self.enabled = flow_run_active() if enabled is None else enabled
        self._lock = threading.Lock()
        self._active = 0
        self.peak_active = 0
        self.task_runs = 0
        """Batches run as a task run of their own."""

    @property
    def active(self) -> int:
        """The batches executing now."""
        with self._lock:
            return self._active

    def run(
        self,
        *,
        batch_id: str,
        task_name: str,
        targets: Sequence[str],
        run: Callable[[], T],
        report: Callable[[T], BatchTelemetry],
    ) -> T:
        """Execute one batch with ``run``, as a task run of its own inside a flow run.

        ``report`` tells how it ended from what ``run`` returned. Whatever ``run`` raises is
        raised here too.
        """
        with self._lock:
            self._active += 1
            self.peak_active = max(self.peak_active, self._active)
        try:
            if not self.enabled:
                return run()
            batch = _ObservedBatch(
                batch_id=batch_id,
                task_name=task_name,
                targets=tuple(targets),
                run=run,
                report=report,
                observer=self,
            )
            return self._as_task_run(batch)
        finally:
            with self._lock:
                self._active -= 1

    def _as_task_run(self, batch: _ObservedBatch[T]) -> T:
        try:
            task = _batch_task().with_options(
                name=batch.task_name,
                task_run_name=batch_run_name(batch.task_name, batch.targets),
            )
            task(batch, return_state=True)
        except Exception:
            if batch.started and not batch.finished:
                raise
            if not batch.started:
                # Prefect failed before the batch started: run it all the same.
                logger.exception("Batch %s runs without a Prefect task run", batch.batch_id)
                return batch.run()
            if batch.raised is None:
                # The batch ran; only reporting its task run's state failed.
                logger.exception("The task run of batch %s was not reported", batch.batch_id)
        if batch.raised is not None:
            raise batch.raised
        if not batch.started:
            # Prefect skipped the body without raising (it never should).
            return batch.run()
        with self._lock:
            self.task_runs += 1
        return cast("T", batch.result)
