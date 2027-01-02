"""Classify the errors of a task call: which end the run or the batch, and which forbid a retry.

Single, batch and MUX execution share these rules: which errors are one qid's
validation failure, which end a whole batch or the whole run (:func:`is_run_ending`),
which leave the hardware state unknown (:func:`aborts_batch_retry`,
:func:`is_lost_worker`), and which mean the measurement ran but its results could not
be recorded. Any other error is recorded as a failed call.
"""

import asyncio
import concurrent.futures
import logging
import traceback
from typing import Final

from qdash.workflow.execution.task.results.result_processor import TaskResultProcessingError
from qdash.workflow.execution.task.types import TaskPersistenceError

logger = logging.getLogger(__name__)

QID_VALIDATION_ERRORS: tuple[type[Exception], ...] = (TaskResultProcessingError, ValueError)
"""Errors that reject one qid's result: ``PostprocessValidationError``, an R²,
fidelity or output value failure, or a non-finite value."""

# Base errors of pymongo and of its BSON encoder (``DocumentTooLarge``,
# ``InvalidDocument``), matched by name so the engine needs no pymongo import.
_PERSISTENCE_ERROR_NAMES = frozenset({"PyMongoError", "BSONError"})

# Prefect's run cancellation and termination signals, matched by class name, as
# ``lifecycle`` matches them, so the engine needs no Prefect import.
_RUN_ENDING_ERROR_NAMES = frozenset({"CancelledRun", "TerminationSignal", "ExternalSignal"})

# A cancelled run, or a cancelled future, or a termination signal: the run ends.
_CANCELLING_ERROR_NAMES = _RUN_ENDING_ERROR_NAMES | {"CancelledError"}

ABORT_BATCH_RETRY: Final = "abort_batch_retry"
"""Attribute an exception class sets to true when the hardware state after it is unknown,
so a failed multi-MUX batch must not be retried MUX by MUX."""

# Dask raises this when a task's worker died more often than the scheduler allows;
# matched by name so core needs no ``distributed`` import.
_KILLED_WORKER_NAME = "KilledWorker"


def linked_errors(error: BaseException) -> list[BaseException]:
    """``error``, the errors it was raised from or during, and exception group members."""
    seen: set[int] = set()
    pending: list[BaseException] = [error]
    found: list[BaseException] = []
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        found.append(current)
        pending.extend(
            linked for linked in (current.__cause__, current.__context__) if linked is not None
        )
        if isinstance(current, BaseExceptionGroup):
            pending.extend(current.exceptions)
    return found


def is_persistence_failure(error: BaseException) -> bool:
    """Whether ``error``, an error it was raised from or during, or a group member is a
    database or BSON encoding error."""
    return any(
        isinstance(linked, TaskPersistenceError)
        or any(cls.__name__ in _PERSISTENCE_ERROR_NAMES for cls in type(linked).__mro__)
        for linked in linked_errors(error)
    )


def aborts_batch_retry(error: BaseException) -> bool:
    """Whether ``error``, an error it was raised from or during, or a group member is
    marked ``abort_batch_retry``: the hardware state is unknown or already measured,
    so the batch must not be retried.

    Plugins mark such errors with a true ``abort_batch_retry`` attribute (for example
    a QuEL-3 port that failed to restore), so core needs no plugin import. The
    ``__cause__`` and ``__context__`` chain is walked because the engine wraps task
    errors, for example in ``TaskExecutionError``.
    """
    return any(getattr(linked, ABORT_BATCH_RETRY, False) is True for linked in linked_errors(error))


def is_lost_worker(error: BaseException) -> bool:
    """Whether a Dask worker running the task died (``KilledWorker``) somewhere in ``error``.

    A hardware task's worker may die mid-measurement, so the hardware's state is
    unknown and no later stage may drive it.
    """
    return any(
        cls.__name__ == _KILLED_WORKER_NAME
        for linked in linked_errors(error)
        for cls in type(linked).__mro__
    )


def is_run_ending(error: BaseException) -> bool:
    """Whether ``error`` cancels or terminates the run instead of failing a call.

    Such an error always propagates: it is never recorded as a call failure, so
    ``continue_on_failure`` and ``on_failure="continue"`` cannot run later calls. The
    ``__cause__`` and ``__context__`` chain and the members of an exception group are
    checked: an error raised while handling a cancellation (for example cleanup that failed
    inside ``except CancelledRun:``) still ends the run, so a cancelled batch is never
    retried MUX by MUX.
    """
    return any(
        cls.__name__ in _CANCELLING_ERROR_NAMES
        for linked in linked_errors(error)
        for cls in type(linked).__mro__
    )


def format_exception_details(error: BaseException) -> str:
    """``error``'s traceback, with each sub-exception's for an exception group."""
    sub_exceptions = getattr(error, "exceptions", None)
    if sub_exceptions is not None:
        parts = [f"{error}"]
        for i, sub_exc in enumerate(sub_exceptions, 1):
            tb_str = "".join(
                traceback.format_exception(type(sub_exc), sub_exc, sub_exc.__traceback__)
            )
            parts.append(f"\n--- Sub-exception {i} ---\n{tb_str}")
        return "".join(parts)
    return "".join(traceback.format_exception(type(error), error, error.__traceback__))


def ends_batch(error: BaseException) -> bool:
    """Whether ``error`` must end the batch instead of failing one qid.

    A cancellation or termination, or an error a plugin marks ``abort_batch_retry``
    (the hardware state is unknown), counts wherever it is linked: a task often
    raises an ordinary ``ValueError`` while handling one. A ``TaskPersistenceError``
    forbids a retry too, but the measured qids after it must still be stored, so its
    own marker does not end the batch.
    """
    return any(
        isinstance(linked, (asyncio.CancelledError, concurrent.futures.CancelledError))
        or (
            getattr(linked, ABORT_BATCH_RETRY, False) is True
            and not isinstance(linked, TaskPersistenceError)
        )
        or any(cls.__name__ in _RUN_ENDING_ERROR_NAMES for cls in type(linked).__mro__)
        for linked in linked_errors(error)
    )


def is_qid_validation_failure(error: BaseException) -> bool:
    """Whether ``error`` rejects only one qid's result and leaves the others to run.

    A validation-shaped error raised from or during a database failure is a
    persistence failure, not a rejection of the qid's result.
    """
    return (
        isinstance(error, QID_VALIDATION_ERRORS)
        and not ends_batch(error)
        and not is_persistence_failure(error)
    )


def persistence_error(
    task_name: str, qids: list[str], error: BaseException
) -> TaskPersistenceError:
    """The error a persistence failure after a batch's measurement surfaces as."""
    logger.error(
        "Task %s measured %s but recording its results failed; not retrying the batch",
        task_name,
        qids,
    )
    return TaskPersistenceError(
        f"Task {task_name} measured {qids} but recording its results failed: {error}"
    )


def raise_unless_active(
    task_name: str, recording_error: Exception, active_error: BaseException | None
) -> None:
    """Raise a cleanup ``recording_error`` only when no other error is propagating.

    A cancellation or a task failure already on its way to the caller is what the
    caller must see; the recording error is logged and attached to it as a note.
    A note is invisible to the call runner, so when the recording error forbids a
    batch retry (the batch was measured), the active error carries that marker too.
    """
    if active_error is None:
        raise recording_error
    logger.error(
        "Recording %s failed while %s was propagating: %s",
        task_name,
        type(active_error).__name__,
        recording_error,
    )
    active_error.add_note(f"Recording {task_name} afterwards also failed: {recording_error}")
    if aborts_batch_retry(recording_error):
        active_error.abort_batch_retry = True  # ty: ignore[missing-attribute]
