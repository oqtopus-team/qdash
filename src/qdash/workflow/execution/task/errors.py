"""Classify errors raised while a task's results are postprocessed and recorded.

Single, batch and MUX execution share these rules: which errors are one qid's
validation failure, which end a whole batch, and which mean the measurement ran
but its results could not be recorded.
"""

import asyncio
import concurrent.futures
import logging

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
    so the batch must not be retried."""
    return any(
        getattr(linked, "abort_batch_retry", False) is True for linked in linked_errors(error)
    )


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
            getattr(linked, "abort_batch_retry", False) is True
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
