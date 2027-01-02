"""Batch execution of a calibration task: one hardware run, then each qid on its own.

:func:`execute_batch` is the body of ``TaskRunner.execute_batch``. It runs inside the lifecycle
that class shares with a single run, so it works on the runner's own helpers and collaborators;
what only a batch needs is here.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from qdash.plugin_sdk import BatchRunner
from qdash.workflow.backends.adapters import run_before_task_hook
from qdash.workflow.execution.task.errors import (
    QID_VALIDATION_ERRORS,
    is_persistence_failure,
    persistence_error,
)
from qdash.workflow.execution.task.results.artifacts import extract_batch_raw_data
from qdash.workflow.execution.task.types import TaskExecutionError, TaskPersistenceError

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from qdash.plugin_sdk import BaseBackend
    from qdash.workflow.execution.record.record import ExecutionRecord
    from qdash.workflow.execution.task.runner import TaskRunner, _Attempt
    from qdash.workflow.execution.task.types import TaskExecutionResult, TaskProtocol

logger = logging.getLogger(__name__)


def execute_batch(
    task_runner: TaskRunner,
    task: TaskProtocol,
    backend: BaseBackend,
    qids: list[str],
    execution_record: ExecutionRecord | None = None,
    mux_fanout: Mapping[str, Sequence[str]] | None = None,
    member_results: dict[str, TaskExecutionResult] | None = None,
    target_results: dict[str, TaskExecutionResult] | None = None,
) -> tuple[ExecutionRecord | None, dict[str, TaskExecutionResult]]:
    """Run ``task`` once for all ``qids``; see ``TaskRunner.execute_batch``."""
    attempt = task_runner._begin(task, backend, qids, execution_record)
    if target_results is not None:
        target_results.update(attempt.results)
    task_name = attempt.task_name
    # Set once the batch run returns: the hardware has been measured, so a later
    # persistence failure must not make the caller measure again.
    acquired = False
    reject_batch_input_overrides(task)

    def surfaced(error: Exception) -> Exception | None:
        if isinstance(error, TaskPersistenceError):
            return None
        if acquired and is_persistence_failure(error):
            return persistence_error(task_name, qids, error)
        if isinstance(error, QID_VALIDATION_ERRORS):
            return None
        return TaskExecutionError(f"Task {task_name} batch failed: {error}")

    def cleanup_error(error: Exception) -> Exception:
        return batch_recording_error(task_name, qids, error, acquired)

    try:
        with task_runner._lifecycle(attempt, surfaced=surfaced, cleanup_error=cleanup_error):
            for qid in qids:
                task_runner._start_task(task_name, attempt.task_type, qid)
                attempt.started_qids.append(qid)
            task_runner._admit(task, qids, execution_record, batch=True)
            runner = require_batch_runner(task)

            prepare_batch_inputs(task_runner, task, runner, backend, qids, attempt)
            prepare_batch_mux_participants(runner, mux_fanout)
            with task_runner._progress_context(backend, task, qids, attempt.execution_record):
                # As in a single run, the backend checks each qid just before it is
                # measured; one refusal stops the batch before any hardware work.
                task_runner.call_before_run("check")
                for qid in qids:
                    run_before_task_hook(backend, task_name, qid)
                task_runner.call_before_run("measure")
                try:
                    run_result = runner.run(backend, qids)
                except BaseException:
                    # Qids measured before the failure still record the sweep they ran;
                    # a recording error must not replace the batch run's error.
                    try:
                        task_runner._parameter_resolver.record_post_batch_run_parameters(
                            task, runner, qids
                        )
                    except Exception:
                        logger.exception(
                            "Failed to record post-batch run parameters for task=%s "
                            "after its batch run failed",
                            task_name,
                        )
                    raise
            acquired = True
            task_runner._parameter_resolver.record_post_batch_run_parameters(task, runner, qids)

            task_runner._save_run_raw_data(
                lambda subset: extract_batch_raw_data(task, runner, backend, subset, run_result),
                qids,
                attempt,
            )
            task_runner._completer.complete_batch(
                task,
                runner,
                backend,
                run_result,
                attempt.results,
                attempt.execution_record,
                attempt.terminal_qids,
                mux_fanout,
                member_results,
            )
            task_runner._update_attempt_execution(attempt)
    except TaskPersistenceError as error:
        # The targets completed before the failure stay completed: their results go
        # with the error, so a caller never takes them for failed.
        error.results = dict(attempt.results)
        raise

    for result in attempt.results.values():
        result.calib_data_delta = task_runner.state.calib_data
    return attempt.execution_record, attempt.results


def reject_batch_input_overrides(task: TaskProtocol) -> None:
    """Reject calibration input overrides, which batch execution cannot apply."""
    if task.input_overrides:
        raise ValueError(
            f"{task.get_name()} batch execution does not support calibration input "
            "overrides: " + ", ".join(sorted(task.input_overrides))
        )


def require_batch_runner(task: TaskProtocol) -> BatchRunner:
    """The task's ``BatchRunner``; a task without one cannot run a batch."""
    runner = task.batch_runner
    if not isinstance(runner, BatchRunner):
        raise NotImplementedError(
            f"{task.get_name()} does not support batch execution: it provides no "
            "BatchRunner from its batch_runner property"
        )
    return runner


def prepare_batch_mux_participants(
    runner: BatchRunner, mux_fanout: Mapping[str, Sequence[str]] | None
) -> None:
    """Tell the batch ``runner`` which qubits of each representative's MUX still run.

    The runner receives each representative with the members it fans out to, so it
    can leave stopped members undriven; every batch call replaces the previous
    value, and a batch without ``mux_fanout`` passes ``{}``.
    """
    runner.prepare_mux_participants(
        {rep: [rep, *members] for rep, members in (mux_fanout or {}).items()}
    )


def prepare_batch_inputs(
    task_runner: TaskRunner,
    task: TaskProtocol,
    runner: BatchRunner,
    backend: BaseBackend,
    qids: list[str],
    attempt: _Attempt,
) -> None:
    """Resolve each qid's run parameters and record every task start.

    Batch execution runs no task ``resolve_inputs`` or input overrides: the runner
    resolves each qid's inputs, run parameters resolve against them, the snapshot,
    or the initial inputs, and the start record already carries them.
    """
    resolver = task_runner._parameter_resolver
    baseline = resolver.snapshot_baseline_run_parameters(task)
    for qid in qids:
        resolver.apply_snapshot_if_configured(task, qid, baseline_run_parameters=baseline)
        resolver.resolve_and_record_batch_run_parameters(task, runner, backend, qid)
        if attempt.execution_record is not None:
            task_runner._outcomes.record_task_start(task, qid, attempt.execution_record)
    task_runner._update_attempt_execution(attempt)


def batch_recording_error(
    task_name: str, qids: list[str], error: Exception, acquired: bool
) -> Exception:
    """The error a batch's failed cleanup surfaces as.

    After the measurement ran, a retry of the batch would repeat it, so the
    error becomes a ``TaskPersistenceError`` unless it already stops retries.
    """
    if not acquired or getattr(error, "abort_batch_retry", False) is True:
        return error
    wrapped = persistence_error(task_name, qids, error)
    wrapped.__cause__ = error
    return wrapped
