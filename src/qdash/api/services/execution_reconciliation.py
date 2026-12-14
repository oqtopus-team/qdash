"""How stale executions and execution-lock claims are reconciled against Prefect.

The policy lives here; ``ExecutionService`` reads Prefect and the stores and applies it.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING, NamedTuple
from uuid import UUID

from qdash.api.services.triage_tool_trace import redact_secrets
from qdash.common.utils.datetime import now
from qdash.repository.execution_finalizer import finalize_executions_by_flow_run_id

if TYPE_CHECKING:
    from collections.abc import Sequence

    from qdash.repository.execution_history import ExecutionHistoryRecord

logger = logging.getLogger(__name__)

OPEN_EXECUTION_STATUSES = ("running", "scheduled", "cancelling")
PREFECT_TERMINAL_STATES = frozenset({"COMPLETED", "FAILED", "CRASHED", "CANCELLED"})
# A claim whose execution was never recorded (the API stopped between claiming the lock and
# recording the run) is released once it is older than this. Dispatch is bounded by the
# Prefect client timeout, so a live dispatch records its execution well within it.
ORPHAN_LOCK_GRACE_SECONDS = 120.0
# An open execution whose flow run Prefect no longer reports (deleted or purged) is failed
# once it started longer ago than this, so a run Prefect has not listed yet stays open.
MISSING_FLOW_RUN_GRACE_SECONDS = 300.0


class ReconcileOutcome(NamedTuple):
    """How an open execution should be closed when its flow run is already terminal."""

    status: str
    message: str
    close_tasks: bool


_TERMINAL_STATE_OUTCOMES: dict[str, ReconcileOutcome] = {
    "FAILED": ReconcileOutcome(
        "failed", "Flow run failed before the execution was closed", close_tasks=True
    ),
    "CRASHED": ReconcileOutcome(
        "failed", "Flow run crashed before the execution was closed", close_tasks=True
    ),
    "CANCELLED": ReconcileOutcome("cancelled", "Execution was cancelled", close_tasks=True),
}

_COMPLETED_STATE_OUTCOMES: dict[str, ReconcileOutcome] = {
    "scheduled": ReconcileOutcome(
        "completed",
        "Flow run completed without starting a calibration execution",
        close_tasks=False,
    ),
    "running": ReconcileOutcome(
        "failed", "Flow run completed but the execution was never closed", close_tasks=True
    ),
    "cancelling": ReconcileOutcome(
        "failed", "Flow run completed but the execution was never closed", close_tasks=True
    ),
}


_MISSING_FLOW_RUN_OUTCOME = ReconcileOutcome(
    "failed", "Prefect flow run not found during reconciliation", close_tasks=True
)

_TRACEBACK_HEADER = "Traceback (most recent call last):"
# Markers Python prints between the tracebacks of a chained exception. The segment before the
# first marker is the root cause; Prefect's outer wrapper (``ScriptError``) comes after it.
_CHAINED_EXCEPTION_MARKERS = (
    "The above exception was the direct cause of the following exception:",
    "During handling of the above exception, another exception occurred:",
)


def _collapse_whitespace(text: str) -> str:
    return " ".join(text.split())


def _exception_line(traceback_text: str) -> str | None:
    """The exception raised by the last traceback in ``traceback_text``, as one line.

    Frame lines are indented; the exception (and any continuation of a multiline message)
    follows them unindented.
    """
    _, _, frames = traceback_text.rpartition(_TRACEBACK_HEADER)
    lines = frames.splitlines()
    for index, line in enumerate(lines):
        if line.strip() and not line[0].isspace():
            return _collapse_whitespace("\n".join(lines[index:])) or None
    return None


def _summarize_log_message(message: str) -> str | None:
    if _TRACEBACK_HEADER not in message:
        return _collapse_whitespace(message) or None
    root = message
    for marker in _CHAINED_EXCEPTION_MARKERS:
        root = root.split(marker, 1)[0]
    exception = _exception_line(root) or _exception_line(message)
    if exception is not None:
        return exception
    # A traceback cut off before its exception line holds only frames and source lines, which
    # can quote secrets; report the text that introduced it instead, if any.
    return _collapse_whitespace(message.split(_TRACEBACK_HEADER, 1)[0]) or None


def extract_error_summary(log_messages: Sequence[str], *, max_length: int = 500) -> str | None:
    """A one-line summary of why a flow run failed, from its error log messages.

    ``log_messages`` are newest first, as Prefect returns them. A message that carries a
    traceback is preferred over plain ones, since Prefect follows a crash with generic
    messages such as the process exit code. For a chained exception, the root cause is
    reported rather than Prefect's wrapper around it. Credentials in the summary are
    redacted before it is cut to ``max_length`` characters (with a trailing ``...`` when
    there is room for one). None when every message is blank, no summary can be drawn
    without quoting source lines, or ``max_length`` is not positive.
    """
    if max_length <= 0:
        return None
    messages = [message for message in log_messages if message.strip()]
    if not messages:
        return None
    chosen = next((m for m in messages if _TRACEBACK_HEADER in m), messages[0])
    summary = _summarize_log_message(chosen)
    if summary is None:
        return None
    summary = redact_secrets(summary)
    if len(summary) > max_length:
        if max_length <= 3:
            return summary[:max_length]
        summary = summary[: max_length - 3].rstrip() + "..."
    return summary


def older_than(moment: datetime | None, seconds: float, current: datetime) -> bool:
    """Whether ``moment`` lies more than ``seconds`` before ``current``; False when unknown.

    MongoDB returns naive datetimes that are UTC, so a naive ``moment`` is read as UTC.
    """
    if moment is None:
        return False
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return (current - moment).total_seconds() > seconds


def reconcile_outcome(
    flow_run_state: str | None,
    execution_status: str,
    *,
    flow_run_missing: bool = False,
) -> ReconcileOutcome | None:
    """Resolve how to close one execution, or None to leave it open.

    A completed flow run means different things depending on how far the
    execution got: a ``scheduled`` row was never picked up and is simply
    completed, while a ``running`` row should have been closed by the flow
    itself and is therefore failed. Every other terminal state closes the
    execution the same way regardless of how far it got.

    Parameters
    ----------
    flow_run_state : str | None
        The Prefect flow run state type, or None when Prefect did not
        report the run.
    execution_status : str
        The current status of the execution document.
    flow_run_missing : bool
        Whether Prefect does not report the run at all and the execution
        started longer ago than ``MISSING_FLOW_RUN_GRACE_SECONDS``. Such an
        execution is failed; one Prefect may not list yet stays open.

    Returns
    -------
    ReconcileOutcome | None
        The terminal status, message and task handling to apply, or None
        when the execution should be left untouched.

    """
    if flow_run_state == "COMPLETED":
        return _COMPLETED_STATE_OUTCOMES.get(execution_status)
    if flow_run_state is None:
        return _MISSING_FLOW_RUN_OUTCOME if flow_run_missing else None
    return _TERMINAL_STATE_OUTCOMES.get(flow_run_state)


def is_uuid(value: str) -> bool:
    """Whether ``value`` is a UUID, as every Prefect flow run ID is."""
    try:
        UUID(value)
    except ValueError:
        return False
    return True


def close_reconciled_docs(
    *,
    project_id: str,
    flow_run_id: str,
    docs: list[ExecutionHistoryRecord],
    outcome: ReconcileOutcome,
) -> None:
    """Finalize a group of same-flow-run-id executions and patch them in place.

    Finalizing an execution also releases the lock claims it owns.
    """
    end_time = now()
    for from_status in {doc.status for doc in docs}:
        finalize_executions_by_flow_run_id(
            project_id=project_id,
            flow_run_id=flow_run_id,
            status=outcome.status,
            message=outcome.message,
            from_statuses=(from_status,),
            close_tasks=outcome.close_tasks,
            context="prefect_reconcile",
            logger=logger,
        )
    for doc in docs:
        doc.status = outcome.status
        doc.end_at = end_time
        doc.message = outcome.message
