"""Errors that must end a batch instead of failing one of its qubits.

A batch task turns an ordinary error of one qubit into that qubit's failure so the
others keep their results. A cancellation, or an error that left the hardware state
unknown, must never be turned into one: it is often wrapped, for example in a
``ValueError`` raised while handling it, so the checks walk every linked error.
"""

import asyncio
import concurrent.futures
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar

from qdash_qubex.tasks._runtime.quel3_workarounds import aborts_hardware_use, linked_errors

# Prefect's run cancellation and the signals that terminate a flow process
# (``TerminationSignal`` is an ``ExternalSignal``); matched by class name, as QDash
# core matches them, so the check needs no Prefect import and works when Prefect
# is stubbed.
_RUN_ENDING_NAMES = frozenset({"CancelledRun", "TerminationSignal", "ExternalSignal"})


class CalibrationNoteSaveError(RuntimeError):
    """Saving the calibration note failed after a batch's measurement completed.

    The hardware already ran, so retrying the batch MUX by MUX would measure
    again; ``abort_batch_retry`` tells QDash to stop instead.
    """

    abort_batch_retry = True


# The task whose note saves follow a batch measurement in the running context:
# set while a one-qubit batch runs, or while one of its qids is postprocessed.
_MEASURED_BATCH: ContextVar[object | None] = ContextVar("qdash_qubex_measured_batch", default=None)


@contextmanager
def measured_batch_scope(task: object) -> Generator[None, None, None]:
    """Mark ``task``'s note saves as following a batch measurement until the block ends.

    The previous scope is restored afterwards.
    """
    token = _MEASURED_BATCH.set(task)
    try:
        yield
    finally:
        _MEASURED_BATCH.reset(token)


def in_measured_batch(task: object) -> bool:
    """Whether ``task``'s note saves currently follow a batch measurement."""
    return _MEASURED_BATCH.get() is task


@contextmanager
def batch_note_save(task: object, name: str) -> Generator[None, None, None]:
    """Turn a failed note write in ``task``'s batch scope into ``CalibrationNoteSaveError``.

    Within :func:`measured_batch_scope` every save follows a completed
    measurement, so a failed write (``OSError``) must never make QDash measure
    the batch again MUX by MUX. Outside it the error passes unchanged.
    """
    if not in_measured_batch(task):
        yield
        return
    try:
        yield
    except OSError as error:
        raise CalibrationNoteSaveError(
            f"{name} measured its batch but could not save the calibration note: {error}"
        ) from error


def is_cancellation(error: BaseException) -> bool:
    """Whether ``error``, an error it was raised from or during, or a group member ends the run.

    A cancellation and a termination signal both end it.
    """
    return any(
        isinstance(linked, (concurrent.futures.CancelledError, asyncio.CancelledError))
        or any(cls.__name__ in _RUN_ENDING_NAMES for cls in type(linked).__mro__)
        for linked in linked_errors(error)
    )


def ends_batch(error: BaseException) -> bool:
    """Whether ``error`` must propagate instead of failing one qubit of a batch.

    A cancellation ends the run, and an error that left the hardware state
    unknown makes every later measurement untrustworthy.
    """
    return aborts_hardware_use(error) or is_cancellation(error)
