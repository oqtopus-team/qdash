"""The deterministic gate of a post-run triage: which task results need the Agent's attention.

Pure and fast: it reads task results QDash already recorded and calls nothing. A run the gate
does not flag is never sent to a model. It knows no task by name and no physics threshold:
each calibration task decides what is borderline in its own result and records it as a
``TaskWarning``. The gate only sorts what tasks recorded:

- ``TASK_FAILED_CODE_EXCEPTION``: a failed task whose error is not a postprocess validation
  (for example ``KeyError: 'fig'``). Retrying cannot help, so it is ``do_not_retry``.
- ``TASK_FAILED_VALIDATION``: a failed task whose postprocess rejected the result
  (``PostprocessValidationError``): low margin, a poor fit, a missing metric.
- ``TASK_WARNING``: a completed task that reported a quality warning, one flag per warning,
  carrying the task's own warning code. A warning that only says a figure could not be
  drawn or saved (``VISUALIZATION_WARNING_CODES``) is not a calibration problem and raises
  no flag; it stays on the task result for review.

Flags are grouped by qubit, in the order the tasks ran, so the Agent sees a cascade (a
borderline spectroscopy, then the Chevron that failed on it) rather than isolated symptoms.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

from qdash.repository.filesystem import FIGURE_PNG_EXPORT_FAILED, FIGURE_SAVE_FAILED

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import datetime

    from qdash.plugin_sdk import TaskWarning

VALIDATION_ERROR = "PostprocessValidationError"
VISUALIZATION_WARNING_CODES = frozenset(
    {
        # Emitted by plugin tasks (qdash-qubex) when a figure cannot be built.
        "figure_generation_failed",
        FIGURE_SAVE_FAILED,
        FIGURE_PNG_EXPORT_FAILED,
    }
)
"""Warning codes about figures only: the measurement and its outputs are unaffected, and
retrying the calibration would not fix them."""
DETAIL_LIMIT = 200
_TRUNCATION_MARK = "... (truncated)"


class TriageReason(StrEnum):
    """Why the gate flagged a task result."""

    TASK_FAILED_CODE_EXCEPTION = "TASK_FAILED_CODE_EXCEPTION"
    TASK_FAILED_VALIDATION = "TASK_FAILED_VALIDATION"
    TASK_WARNING = "TASK_WARNING"


@dataclass(frozen=True)
class GateTaskResult:
    """What the gate reads of one task result."""

    task_id: str
    task_name: str
    qid: str
    status: str
    message: str = ""
    stack_trace: str = ""
    warnings: Sequence[TaskWarning] = ()
    start_at: datetime | None = None
    execution_id: str = ""


@dataclass(frozen=True)
class TriageFlag:
    """One reason one task result needs attention."""

    task_id: str
    task_name: str
    qid: str
    reason: TriageReason
    detail: str
    do_not_retry: bool = False
    # The task's own code of a ``TASK_WARNING``, e.g. ``low_quality_level``.
    warning_code: str | None = None
    # The step execution that ran the task; the triage reads its Execution Tree.
    execution_id: str = ""


@dataclass(frozen=True)
class QidCascade:
    """The flags of one qubit, in the order its tasks ran."""

    qid: str
    flags: tuple[TriageFlag, ...]

    @property
    def recoverable(self) -> bool:
        """Whether any flag of the qubit is one a retry might fix."""
        return any(not flag.do_not_retry for flag in self.flags)


@dataclass(frozen=True)
class TriageGateResult:
    """Every flag of a run, grouped by qubit in the order each qubit was first flagged."""

    cascades: tuple[QidCascade, ...] = ()

    @property
    def clean(self) -> bool:
        return not self.cascades

    @property
    def flags(self) -> list[TriageFlag]:
        return [flag for cascade in self.cascades for flag in cascade.flags]

    @property
    def flagged_task_ids(self) -> list[str]:
        return list(dict.fromkeys(flag.task_id for flag in self.flags))

    @property
    def flagged_count(self) -> int:
        """Task results flagged, each counted once however many reasons it has."""
        return len(self.flagged_task_ids)

    @property
    def flagged_qids(self) -> list[str]:
        return [cascade.qid for cascade in self.cascades]

    @property
    def recoverable_qids(self) -> list[str]:
        """Qubits with at least one flag a retry might fix (not only code exceptions)."""
        return [cascade.qid for cascade in self.cascades if cascade.recoverable]

    @property
    def recoverable_tasks_by_qid(self) -> dict[str, list[str]]:
        """Each recoverable qubit's tasks a retry might fix, in flag order.

        Only that qubit's own flags count: a task flagged on another qubit, or flagged on
        this one only as a code exception, is not a retry of this qubit.
        """
        return {
            cascade.qid: list(
                dict.fromkeys(flag.task_name for flag in cascade.flags if not flag.do_not_retry)
            )
            for cascade in self.cascades
            if cascade.recoverable
        }

    @property
    def recoverable_task_names(self) -> list[str]:
        """The tasks a bounded retry of the recoverable qubits may run, in flag order."""
        return list(
            dict.fromkeys(
                flag.task_name
                for cascade in self.cascades
                if cascade.recoverable
                for flag in cascade.flags
                if not flag.do_not_retry
            )
        )


def evaluate_triage_gate(results: Sequence[GateTaskResult]) -> TriageGateResult:
    """Flag the failed and warned task results of one run, grouped by qubit."""
    ordered = [
        result
        for _, result in sorted(
            enumerate(results),
            key=lambda item: (_sort_time(item[1].start_at), item[0]),
        )
    ]
    by_qid: dict[str, list[TriageFlag]] = {}
    for result in ordered:
        flags = _flags_of(result)
        if flags:
            by_qid.setdefault(result.qid, []).extend(flags)
    return TriageGateResult(
        cascades=tuple(QidCascade(qid=qid, flags=tuple(flags)) for qid, flags in by_qid.items())
    )


def _flags_of(result: GateTaskResult) -> list[TriageFlag]:
    status = result.status.lower()
    if status == "failed":
        if is_validation_failure(result):
            return [_flag(result, TriageReason.TASK_FAILED_VALIDATION, _failure_detail(result))]
        return [
            _flag(
                result,
                TriageReason.TASK_FAILED_CODE_EXCEPTION,
                _failure_detail(result),
                do_not_retry=True,
            )
        ]
    if status != "completed":
        return []
    return [
        _flag(result, TriageReason.TASK_WARNING, warning.message, warning_code=warning.code)
        for warning in result.warnings
        if warning.code not in VISUALIZATION_WARNING_CODES
    ]


def is_validation_failure(result: GateTaskResult) -> bool:
    """Whether a failed task was rejected by its postprocess rather than by a code error.

    The task runner records the traceback of the error, which names
    ``PostprocessValidationError`` for a rejected result; the message alone is the rejection
    text and does not say so.
    """
    return VALIDATION_ERROR in result.stack_trace or VALIDATION_ERROR in result.message


def _failure_detail(result: GateTaskResult) -> str:
    """The line that names the error: the traceback's last line, else the message's first."""
    lines = [line.strip() for line in result.stack_trace.strip().splitlines() if line.strip()]
    if lines and lines[-1] != _TRUNCATION_MARK and not is_validation_failure(result):
        return lines[-1][:DETAIL_LIMIT]
    first = (result.message.strip().splitlines() or [""])[0]
    return first[:DETAIL_LIMIT] or "no error message recorded"


def _flag(
    result: GateTaskResult,
    reason: TriageReason,
    detail: str,
    *,
    do_not_retry: bool = False,
    warning_code: str | None = None,
) -> TriageFlag:
    return TriageFlag(
        task_id=result.task_id,
        task_name=result.task_name,
        qid=result.qid,
        reason=reason,
        detail=detail[:DETAIL_LIMIT],
        do_not_retry=do_not_retry,
        warning_code=warning_code,
        execution_id=result.execution_id,
    )


def _sort_time(value: datetime | None) -> float:
    return value.timestamp() if value is not None else float("-inf")


__all__ = [
    "GateTaskResult",
    "QidCascade",
    "TriageFlag",
    "TriageGateResult",
    "TriageReason",
    "evaluate_triage_gate",
    "is_validation_failure",
]
