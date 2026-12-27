"""Classify the errors of a call: which end the run, and which forbid a retry.

An error that ends the run (:func:`is_run_ending`) or leaves the hardware state unknown
(:func:`aborts_batch_retry`, :func:`is_lost_worker`) must propagate. Any other error is
recorded as a failed call by :mod:`.call_results`.
"""

from __future__ import annotations

import traceback
from typing import Final

from qdash.workflow.service._internal.lifecycle import is_cancellation, is_external_termination

# Attribute an exception class sets to true when the hardware state after it is unknown,
# so a failed multi-MUX batch must not be retried MUX by MUX.
ABORT_BATCH_RETRY: Final = "abort_batch_retry"

# Dask raises this when a task's worker died more often than the scheduler allows;
# matched by name so core needs no ``distributed`` import.
_KILLED_WORKER_NAME = "KilledWorker"


def linked_exceptions(exc: BaseException) -> list[BaseException]:
    """``exc``, the exceptions it was raised from or during, and exception group members."""
    seen: set[int] = set()
    pending: list[BaseException] = [exc]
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


def aborts_batch_retry(exc: BaseException) -> bool:
    """Whether ``exc``, or an exception it was raised from or during, forbids a batch retry.

    Plugins mark such errors with a true ``abort_batch_retry`` attribute (for example
    a QuEL-3 port that failed to restore), so core needs no plugin import. The
    ``__cause__`` and ``__context__`` chain is walked because the engine wraps task
    errors, for example in ``TaskExecutionError``, and so are the members of an
    exception group, because concurrent work can raise several errors at once.
    """
    return any(
        getattr(linked, ABORT_BATCH_RETRY, False) is True for linked in linked_exceptions(exc)
    )


def is_lost_worker(exc: BaseException) -> bool:
    """Whether a Dask worker running the task died (``KilledWorker``) somewhere in ``exc``.

    A hardware task's worker may die mid-measurement, so the hardware's state is
    unknown and no later stage may drive it.
    """
    return any(
        cls.__name__ == _KILLED_WORKER_NAME
        for linked in linked_exceptions(exc)
        for cls in type(linked).__mro__
    )


def is_run_ending(exc: BaseException) -> bool:
    """Whether the exception cancels or terminates the run instead of failing a call.

    Such an exception always propagates: it is never recorded as a call failure,
    so ``continue_on_failure`` and ``on_failure="continue"`` cannot run later calls.
    The ``__cause__`` and ``__context__`` chain and the members of an exception group
    are checked: an error raised while handling a cancellation (for example cleanup
    that failed inside ``except CancelledRun:``) still ends the run, so a cancelled
    batch is never retried MUX by MUX.
    """
    return any(
        is_cancellation(linked) or is_external_termination(linked)
        for linked in linked_exceptions(exc)
    )


def format_exception_details(e: BaseException) -> str:
    """Format exception details, including sub-exceptions for ExceptionGroup."""
    sub_exceptions = getattr(e, "exceptions", None)
    if sub_exceptions is not None:
        parts = [f"{e}"]
        for i, sub_exc in enumerate(sub_exceptions, 1):
            tb_str = "".join(
                traceback.format_exception(type(sub_exc), sub_exc, sub_exc.__traceback__)
            )
            parts.append(f"\n--- Sub-exception {i} ---\n{tb_str}")
        return "".join(parts)
    return "".join(traceback.format_exception(type(e), e, e.__traceback__))
