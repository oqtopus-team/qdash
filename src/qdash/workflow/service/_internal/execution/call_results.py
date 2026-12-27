"""Build and read the recorded results of a step's calls.

Each target's result keeps every call in order, so a task that runs twice in a
step leaves two entries instead of one overwriting the other::

    {
        "status": "failed",
        "calls": [
            {"call_id": "ramsey_coarse", "name": "CheckRamsey", "status": "success",
             "task_id": "...", "output": {...}},
            {"call_id": "ramsey_fine", "name": "CheckRamsey", "status": "failed",
             "task_id": "...", "error": "..."},
            {"call_id": "t1", "name": "CheckT1", "status": "skipped",
             "reason": "stopped_after_failure"},
        ],
        "error": "ramsey_fine (CheckRamsey): ...",
    }
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Final

from qdash.workflow.service._internal.execution.call_errors import format_exception_details
from qdash.workflow.service._internal.execution.failure_reports import (
    MAX_ERROR_BYTES,
    MAX_ERROR_DETAILS_BYTES,
    bounded_utf8,
    compact_failure_reports,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash.datamodel.task_call import StepCalls, TaskCall
    from qdash.workflow.service._internal.types import (
        CallResultDict,
        FailedCallResultDict,
        SkippedCallResultDict,
        SkipReason,
        SuccessCallResultDict,
        TargetCallSummaryDict,
        TargetResultsMap,
    )

SUCCESS: Final = "success"
FAILED: Final = "failed"
SKIPPED: Final = "skipped"
NOT_MUX_REPRESENTATIVE: Final = "not_mux_representative"
STOPPED_AFTER_FAILURE: Final = "stopped_after_failure"

_RESULT_KEYS = frozenset({"task_id", "status", "error", "message"})


def success_entry(call: TaskCall, result: Mapping[str, Any]) -> SuccessCallResultDict:
    entry: SuccessCallResultDict = {
        "call_id": call.resolved_call_id,
        "name": call.name,
        "status": SUCCESS,
        "output": {key: value for key, value in result.items() if key not in _RESULT_KEYS},
    }
    if (task_id := result.get("task_id")) is not None:
        entry["task_id"] = task_id
    return entry


def failed_entry(
    call: TaskCall, task_id: Any, error: str, error_details: str | None = None
) -> FailedCallResultDict:
    entry: FailedCallResultDict = {
        "call_id": call.resolved_call_id,
        "name": call.name,
        "status": FAILED,
        "error": bounded_utf8(error, MAX_ERROR_BYTES),
    }
    if task_id is not None:
        entry["task_id"] = task_id
    if error_details is not None:
        entry["error_details"] = bounded_utf8(error_details, MAX_ERROR_DETAILS_BYTES)
    return entry


def failure_entry(call: TaskCall, exc: BaseException, target: str) -> FailedCallResultDict:
    task_ids = getattr(exc, "qdash_task_ids", None) or {}
    return failed_entry(call, task_ids.get(target), str(exc), format_exception_details(exc))


def skipped_entry(
    call: TaskCall, reason: SkipReason, after_call_id: str | None = None
) -> SkippedCallResultDict:
    entry: SkippedCallResultDict = {
        "call_id": call.resolved_call_id,
        "name": call.name,
        "status": SKIPPED,
        "reason": reason,
    }
    if after_call_id is not None:
        entry["after_call_id"] = after_call_id
    return entry


def batch_entries(
    call: TaskCall, qids: list[str], results: Mapping[str, Any]
) -> dict[str, CallResultDict]:
    """One entry per qid from a batch's per-target results."""
    entries: dict[str, CallResultDict] = {}
    for qid in qids:
        result = results.get(qid)
        if result is None:
            result = {
                "status": FAILED,
                "error": f"Batch call {call.resolved_call_id} returned no result for target {qid}",
            }
        if result.get("status", SUCCESS) == SUCCESS:
            entries[qid] = success_entry(call, result)
            continue
        entries[qid] = failed_entry(
            call,
            result.get("task_id"),
            str(result.get("error") or result.get("message") or result.get("status")),
        )
    return entries


def summarize_target(calls: list[CallResultDict]) -> TargetCallSummaryDict:
    """The target's result: its calls in order and an overall status.

    The summary's ``error`` and ``error_details`` are bounded in UTF-8 bytes, and an
    error or details shared by several calls appear once, so a target never outgrows
    its calls.
    """
    failures: list[FailedCallResultDict] = [call for call in calls if call["status"] == FAILED]
    result: TargetCallSummaryDict = {"status": FAILED if failures else SUCCESS, "calls": calls}
    if failures:
        callers: dict[str, list[str]] = {}
        for call in failures:
            callers.setdefault(call["error"], []).append(f"{call['call_id']} ({call['name']})")
        result["error"] = bounded_utf8(
            "; ".join(f"{', '.join(names)}: {error}" for error, names in callers.items()),
            MAX_ERROR_DETAILS_BYTES,
        )
        details = list(
            dict.fromkeys(detail for call in failures if (detail := call.get("error_details", "")))
        )
        if details:
            result["error_details"] = bounded_utf8("\n\n".join(details), MAX_ERROR_DETAILS_BYTES)
    return result


def chunk_failure_results(qids: list[str], plan: StepCalls, exc: BaseException) -> TargetResultsMap:
    """Results for the qubits of a worker chunk that failed as a whole.

    Used when a chunk's worker process or Prefect task raised before it
    returned per-qubit results: every call of every qubit is recorded as failed
    with the chunk's error, so other chunks keep their own results. The caller
    logs the full traceback once; the chunk's first qubit stores the bounded
    error and traceback, and the other qubits refer to it (see
    :func:`compact_failure_reports`), so a chip-scale chunk stays far below
    MongoDB's document limit.
    """
    error = f"Worker chunk failed: {exc}"
    details = format_exception_details(exc)
    return compact_failure_reports(
        {
            qid: summarize_target(
                [
                    failed_entry(call, None, error, details if index == 0 else None)
                    for index, call in enumerate(plan.calls)
                ]
            )
            for qid in qids
        }
    )


def call_entry(result: TargetCallSummaryDict, call_id: str) -> CallResultDict | None:
    return next((entry for entry in result["calls"] if entry["call_id"] == call_id), None)


def call_results(target_result: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The ordered call entries of one target's result."""
    calls = target_result.get("calls")
    return [call for call in calls if isinstance(call, dict)] if isinstance(calls, list) else []


def latest_call_output(
    target_result: Mapping[str, Any], task_name: str, *, fallback_task_name: str | None = None
) -> dict[str, Any]:
    """Output of the target's last call of ``task_name``, empty when it did not succeed.

    This is the "latest by task" view the built-in steps' metrics use. It never
    falls back to an earlier call of the task when the last one failed.
    A fallback task is used only when the preferred task has no call.
    """
    calls = call_results(target_result)
    task_names = (task_name,) if fallback_task_name is None else (task_name, fallback_task_name)
    for name in task_names:
        for call in reversed(calls):
            if call.get("name") != name:
                continue
            if call.get("status") != SUCCESS:
                return {}
            output = call.get("output")
            return dict(output) if isinstance(output, dict) else {}
    return {}
