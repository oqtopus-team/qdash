"""Run a step's task calls on its targets and record one result per call.

Two execution shapes exist, and they keep their own synchronization:

* :func:`run_target_calls` runs every call of the step on one target in order.
  It is used for a qubit, a MUX member, or a coupling inside a worker. Targets in
  different workers progress independently: one target's second call does not
  wait for another target's first call.
* :func:`run_batch_calls` runs each call once over a batch of qubits with
  ``execute_task_batch``. Every call is a barrier for the batch, because the
  hardware experiment measures the qubits together.

A step boundary is the all-target barrier: the pipeline finishes a step's
Execution before the next step starts.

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

import traceback
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Final

from qdash.datamodel.task_settings import INPUT
from qdash.workflow.service._internal.failure_reports import (
    MAX_ERROR_BYTES,
    MAX_ERROR_DETAILS_BYTES,
    bounded_utf8,
    compact_failure_reports,
)
from qdash.workflow.service._internal.lifecycle import is_cancellation, is_external_termination

if TYPE_CHECKING:
    from collections.abc import Callable

    from qdash.datamodel.task_call import StepCalls, TaskCall
    from qdash.workflow.service._internal.runtime import ExecutionRuntime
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
# Run parameter of a task that measures several qubits of one MUX together.
MULTIPLEX_QUBITS: Final = "multiplex_qubits"

_RESULT_KEYS = frozenset({"task_id", "status", "error", "message"})


# Attribute an exception class sets to true when the hardware state after it is unknown,
# so a failed multi-MUX batch must not be retried MUX by MUX.
ABORT_BATCH_RETRY: Final = "abort_batch_retry"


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


# Dask raises this when a task's worker died more often than the scheduler allows;
# matched by name so core needs no ``distributed`` import.
_KILLED_WORKER_NAME = "KilledWorker"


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


def _ends_run(exc: BaseException) -> bool:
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


def _success_entry(call: TaskCall, result: Mapping[str, Any]) -> SuccessCallResultDict:
    entry: SuccessCallResultDict = {
        "call_id": call.resolved_call_id,
        "name": call.name,
        "status": SUCCESS,
        "output": {key: value for key, value in result.items() if key not in _RESULT_KEYS},
    }
    if (task_id := result.get("task_id")) is not None:
        entry["task_id"] = task_id
    return entry


def _failed_entry(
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


def _failure_entry(call: TaskCall, exc: BaseException, target: str) -> FailedCallResultDict:
    task_ids = getattr(exc, "qdash_task_ids", None) or {}
    return _failed_entry(call, task_ids.get(target), str(exc), format_exception_details(exc))


def _skipped_entry(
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


def _call_entry(result: TargetCallSummaryDict, call_id: str) -> CallResultDict | None:
    return next((entry for entry in result["calls"] if entry["call_id"] == call_id), None)


def _mux_member_failure(
    session: ExecutionRuntime,
    call: TaskCall,
    target: str,
    plan: StepCalls,
    representative: tuple[str, TargetCallSummaryDict] | None,
) -> FailedCallResultDict | None:
    """The failure a skipped MUX call leaves on a member, or ``None`` when it goes on.

    The run the representative distributed to the member decides. Without one, the
    member fails when the representative failed this call, or never ran it because
    an earlier call stopped it. A representative outside this run leaves only the
    distributed run to go by.
    """
    rep_qid, rep_entry = None, None
    if representative is not None:
        rep_qid, rep_result = representative
        rep_entry = _call_entry(rep_result, call.resolved_call_id)
        if rep_entry is not None and rep_entry["status"] == SKIPPED:
            # The representative did not run this call here, so any distributed
            # run on record belongs to an earlier execution of it.
            if rep_entry["reason"] != STOPPED_AFTER_FAILURE:
                return None
            after = rep_entry.get("after_call_id", "")
            cause = _call_entry(rep_result, after)
            error = f"MUX representative {rep_qid} skipped after failure of {after}"
            if cause is not None and cause["status"] == FAILED:
                error = f"{error}: {cause['error']}"
            return _failed_entry(call, None, error)
    distributed = session.distributed_task_run(call.name, target, plan.invocation(call))
    if distributed is not None:
        if distributed.failed:
            return _failed_entry(
                call, distributed.task_id, f"MUX distribution failed: {distributed.error}"
            )
        return None
    if rep_entry is not None and rep_entry["status"] == FAILED:
        # The representative failed before distributing this call to the member.
        return _failed_entry(
            call,
            rep_entry.get("task_id"),
            f"MUX representative {rep_qid} failed: {rep_entry['error']}",
        )
    return None


def run_target_calls(
    session: ExecutionRuntime,
    target: str,
    plan: StepCalls,
    logger: Any,
    *,
    skip_call: Callable[[TaskCall, str], bool] | None = None,
    representative: Callable[[], tuple[str, TargetCallSummaryDict] | None] | None = None,
) -> TargetCallSummaryDict:
    """Run the step's calls on one target, in order, and return its result.

    A failed call stops the target's later calls when the plan says so (see
    ``StepCalls.stops_after_failure``); the skipped calls stay in the result.
    ``skip_call`` marks calls a target does not run, such as a MUX task on a
    qubit that is not the MUX representative. ``representative`` returns the MUX
    representative's qid and result when it ran earlier in the same group.
    A skipped MUX call is recorded as failed, and stops later calls under the
    same policy, when the representative's run distributed to this target failed,
    or when the representative failed or stopped before distributing it.
    """
    calls: list[CallResultDict] = []
    stopped_by: str | None = None
    for call in plan.calls:
        if stopped_by is not None:
            calls.append(_skipped_entry(call, STOPPED_AFTER_FAILURE, stopped_by))
            continue
        entry, stops = _run_target_call(
            session, call, target, plan, logger, skip_call=skip_call, representative=representative
        )
        calls.append(entry)
        if stops:
            stopped_by = call.resolved_call_id
    return summarize_target(calls)


def _run_target_call(
    session: ExecutionRuntime,
    call: TaskCall,
    target: str,
    plan: StepCalls,
    logger: Any,
    *,
    skip_call: Callable[[TaskCall, str], bool] | None,
    representative: Callable[[], tuple[str, TargetCallSummaryDict] | None] | None,
) -> tuple[CallResultDict, bool]:
    """Run one call on one target; return its entry and whether it stops the target."""
    try:
        skipped = skip_call is not None and skip_call(call, target)
    except Exception as exc:
        if _ends_run(exc):
            raise
        # The call cannot run on this target at all (for example a MUX task
        # on a standalone qubit): record it as failed, never on guessed hardware.
        entry = _failure_entry(call, exc, target)
        logger.exception("Cannot run %s (%s) for %s", call.name, call.resolved_call_id, target)
        return entry, plan.stops_after_failure(call)
    if skipped:
        failure = None
        if plan.stops_after_failure(call):
            failure = _mux_member_failure(
                session,
                call,
                target,
                plan,
                representative() if representative is not None else None,
            )
        if failure is not None:
            # The representative ran this call for the whole MUX and it did not
            # succeed for this target, so stop here as the representative does.
            logger.warning(
                "MUX task %s (%s) failed for %s: %s",
                call.name,
                call.resolved_call_id,
                target,
                failure["error"],
            )
            return failure, True
        logger.info(
            "Skipping MUX task %s (%s) for %s (not MUX representative)",
            call.name,
            call.resolved_call_id,
            target,
        )
        return _skipped_entry(call, NOT_MUX_REPRESENTATIVE), False
    try:
        result = session.execute_task(
            call.name,
            target,
            parameters=call.settings(),
            invocation=plan.invocation(call),
        )
    except Exception as exc:
        if _ends_run(exc):
            raise
        if aborts_batch_retry(exc):
            # The hardware state is unknown, so no later call may run on it.
            logger.exception(
                "%s (%s) for %s left the hardware state unknown; stopping the run",
                call.name,
                call.resolved_call_id,
                target,
            )
            raise
        entry = _failure_entry(call, exc, target)
        # error_details already holds the formatted traceback.
        logger.error(  # noqa: TRY400
            "Failed to execute %s (%s) for %s:\n%s",
            call.name,
            call.resolved_call_id,
            target,
            entry.get("error_details", ""),
        )
        return entry, plan.stops_after_failure(call)
    return _success_entry(call, result), False


def batch_preflight_problems(
    plan: StepCalls,
    task_defaults: Mapping[str, Mapping[str, Any]],
    batch_tasks: Mapping[str, bool],
) -> list[str]:
    """Reasons the batch path cannot run the plan, found before any hardware work.

    ``batch_tasks`` maps each task name to whether it implements ``batch_run``.
    Batch execution measures every qubit together, so per-call calibration input
    overrides are not supported there, from the call or from the per-task defaults.
    """
    problems: list[str] = []
    for call in plan.calls:
        label = f"{plan.step_id}.{call.resolved_call_id} ({call.name})"
        supports = batch_tasks.get(call.name)
        if supports is None:
            problems.append(f"{label}: task is not registered for this backend")
        elif not supports:
            problems.append(f"{label}: task does not support batch execution")
        effective = call.effective_settings(task_defaults)
        if effective.get("input"):
            problems.append(
                f"{label}: batch execution does not support calibration input overrides "
                f"({', '.join(sorted(effective['input']))})"
            )
    return problems


def run_batch_calls(
    session: ExecutionRuntime,
    qids: list[str],
    plan: StepCalls,
    logger: Any,
) -> TargetResultsMap:
    """Run each call once over the batch of qubits and return per-qubit results.

    Every call waits for the whole batch. A qubit whose call failed with a
    stopping policy leaves the batch for the rest of the step; the others go on.
    """
    calls_by_qid: dict[str, list[CallResultDict]] = {qid: [] for qid in qids}
    stopped_by: dict[str, str] = {}
    for call in plan.calls:
        active = _active_qids(call, qids, calls_by_qid, stopped_by)
        if active:
            _apply_batch_call(session, call, active, plan, logger, calls_by_qid, stopped_by)
    return {qid: summarize_target(calls) for qid, calls in calls_by_qid.items()}


def _active_qids(
    call: TaskCall,
    qids: list[str],
    calls_by_qid: dict[str, list[CallResultDict]],
    stopped_by: Mapping[str, str],
) -> list[str]:
    """The qids still running ``call``; a stopped qid records it as skipped instead."""
    active: list[str] = []
    for qid in qids:
        if qid in stopped_by:
            calls_by_qid[qid].append(_skipped_entry(call, STOPPED_AFTER_FAILURE, stopped_by[qid]))
        else:
            active.append(qid)
    return active


def _apply_batch_call(
    session: ExecutionRuntime,
    call: TaskCall,
    active: list[str],
    plan: StepCalls,
    logger: Any,
    calls_by_qid: dict[str, list[CallResultDict]],
    stopped_by: dict[str, str],
    mux_fanout: Mapping[str, list[str]] | None = None,
) -> None:
    """Run ``call`` as one batch, record each qid's entry, and stop the qids it fails.

    ``mux_fanout`` is passed on to ``execute_task_batch`` only when given, so an
    ordinary batch never publishes a result for a qid outside ``active``.
    """
    entries = _run_batch_call(session, call, active, plan, logger, mux_fanout)
    _record_batch_entries(call, plan, entries, calls_by_qid, stopped_by)


def _record_batch_entries(
    call: TaskCall,
    plan: StepCalls,
    entries: Mapping[str, CallResultDict],
    calls_by_qid: dict[str, list[CallResultDict]],
    stopped_by: dict[str, str],
) -> None:
    for qid, entry in entries.items():
        calls_by_qid[qid].append(entry)
        if entry["status"] == FAILED and plan.stops_after_failure(call):
            stopped_by[qid] = call.resolved_call_id


def _execute_batch(
    session: ExecutionRuntime,
    call: TaskCall,
    qids: list[str],
    plan: StepCalls,
    logger: Any,
    mux_fanout: Mapping[str, list[str]] | None,
) -> Mapping[str, Any]:
    """Run one call once over ``qids`` with ``execute_task_batch``; raises what it raises."""
    logger.info("Running batch call %s (%s) for qids=%s", call.resolved_call_id, call.name, qids)
    options: dict[str, Any] = {} if mux_fanout is None else {"mux_fanout": mux_fanout}
    return session.execute_task_batch(
        call.name,
        qids,
        parameters=call.settings(),
        invocation=plan.invocation(call),
        **options,
    )


def _run_batch_call(
    session: ExecutionRuntime,
    call: TaskCall,
    qids: list[str],
    plan: StepCalls,
    logger: Any,
    mux_fanout: Mapping[str, list[str]] | None = None,
) -> dict[str, CallResultDict]:
    """Run one call once over ``qids`` with ``execute_task_batch``; one entry per qid.

    A raised error becomes a failed entry for every qid, except one that ends the
    run or leaves the hardware state unknown (:func:`aborts_batch_retry`), which
    propagates so no later MUX, call or retry runs on that hardware.
    """
    try:
        results = _execute_batch(session, call, qids, plan, logger, mux_fanout)
    except Exception as exc:
        # Hardware left in an unknown state must not run any later batch or call.
        if _ends_run(exc) or aborts_batch_retry(exc):
            raise
        logger.exception("Batch call %s failed", call.resolved_call_id)
        return {qid: _failure_entry(call, exc, qid) for qid in qids}
    return _batch_entries(call, qids, results)


def _run_cross_mux_batch_call(
    session: ExecutionRuntime,
    call: TaskCall,
    representatives: list[str],
    plan: StepCalls,
    logger: Any,
    mux_fanout: Mapping[str, list[str]],
) -> dict[str, CallResultDict]:
    """Run one call over several MUX representatives, retrying MUX by MUX if the batch raises.

    A batch over several MUXes fails as a whole when one MUX's hardware fails
    (for example one unit timing out), so on an exception that does not end the
    run each representative runs the call again in a batch of its own, with
    only its own fan-out. Only the MUX that fails again records a failure; the
    healthy MUXes of the chunk still complete. An error that leaves the hardware
    state unknown (see :func:`aborts_batch_retry`) is raised instead of retried.
    """
    if len(representatives) == 1:
        return _run_batch_call(session, call, representatives, plan, logger, mux_fanout)
    try:
        results = _execute_batch(session, call, representatives, plan, logger, mux_fanout)
    except Exception as exc:
        if _ends_run(exc):
            raise
        if aborts_batch_retry(exc):
            logger.exception(
                "Batch call %s failed over MUX representatives %s with an error that forbids "
                "a retry (hardware state unknown or measured results unsaved); not retrying",
                call.resolved_call_id,
                representatives,
            )
            raise
        logger.exception(
            "Batch call %s failed over MUX representatives %s; retrying each MUX on its own",
            call.resolved_call_id,
            representatives,
        )
        entries: dict[str, CallResultDict] = {}
        for rep in representatives:
            entries.update(
                _run_batch_call(session, call, [rep], plan, logger, {rep: list(mux_fanout[rep])})
            )
        return entries
    return _batch_entries(call, representatives, results)


def _run_cross_mux_qubit_batch_call(
    session: ExecutionRuntime,
    call: TaskCall,
    active_groups: list[list[str]],
    plan: StepCalls,
    logger: Any,
) -> dict[str, CallResultDict]:
    """Run a qubit-level call once over the active qubits of several MUXes.

    ``active_groups`` holds each MUX's active qubits. No result is fanned out:
    every qubit publishes only its own result. When the batch over several MUXes
    raises an error that does not end the run, each MUX's qubits retry it in a
    batch of their own, so one broken MUX does not fail the healthy MUXes of the
    chunk. An error that leaves the hardware state unknown (see
    :func:`aborts_batch_retry`) is raised instead of retried, from the joint
    batch or from any per-MUX retry.
    """
    if not active_groups:
        return {}
    if len(active_groups) == 1:
        return _run_batch_call(session, call, active_groups[0], plan, logger)
    qids = [qid for group in active_groups for qid in group]
    try:
        results = _execute_batch(session, call, qids, plan, logger, None)
    except Exception as exc:
        if _ends_run(exc):
            raise
        if aborts_batch_retry(exc):
            logger.exception(
                "Batch call %s failed over qubits %s of several MUXes with an error that "
                "forbids a retry (hardware state unknown or measured results unsaved); "
                "not retrying",
                call.resolved_call_id,
                qids,
            )
            raise
        logger.exception(
            "Batch call %s failed over qubits %s of several MUXes; retrying each MUX on its own",
            call.resolved_call_id,
            qids,
        )
        entries: dict[str, CallResultDict] = {}
        for group in active_groups:
            entries.update(_run_batch_call(session, call, group, plan, logger))
        return entries
    return _batch_entries(call, qids, results)


def _batch_entries(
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
            entries[qid] = _success_entry(call, result)
            continue
        entries[qid] = _failed_entry(
            call,
            result.get("task_id"),
            str(result.get("error") or result.get("message") or result.get("status")),
        )
    return entries


def requests_multiplexed_qubits(call: TaskCall) -> bool:
    """Whether the call's own run settings set ``multiplex_qubits`` to true."""
    entry = (call.run or {}).get(MULTIPLEX_QUBITS)
    return isinstance(entry, Mapping) and entry.get("value") is True


def _batches_call(
    session: ExecutionRuntime,
    call: TaskCall,
    active: list[str],
    logger: Any,
    skip_call: Callable[[TaskCall, str], bool] | None,
) -> bool:
    """Whether a multiplexed call runs as one batch over the active qubits of a MUX.

    A single active qubit, calibration input overrides (which batch execution
    rejects), or a call some qubit skips or cannot run (a MUX task) keep the
    per-qubit path, which also records why a qubit cannot run.
    """
    if not requests_multiplexed_qubits(call) or len(active) < 2:
        return False
    effective = call.effective_settings(session.task_parameters)
    if effective.get(INPUT):
        logger.warning(
            "Running %s (%s) one qubit at a time: batch execution does not support "
            "calibration input overrides (%s)",
            call.name,
            call.resolved_call_id,
            ", ".join(sorted(effective[INPUT])),
        )
        return False
    if skip_call is None:
        return True
    try:
        return not any(skip_call(call, qid) for qid in active)
    except Exception as exc:
        if _ends_run(exc):
            raise
        return False


def run_multiplexed_mux_calls(
    session: ExecutionRuntime,
    qids: list[str],
    plan: StepCalls,
    logger: Any,
    *,
    skip_call: Callable[[TaskCall, str], bool] | None,
    representative_of: Callable[
        [str, Mapping[str, TargetCallSummaryDict]], tuple[str, TargetCallSummaryDict] | None
    ],
) -> TargetResultsMap:
    """Run a MUX group's calls call by call, batching the calls that multiplex qubits.

    Unlike :func:`run_target_calls` per qubit, every call waits for the group's
    previous call, so a call with ``multiplex_qubits`` can measure the qubits that
    are still running together with ``execute_task_batch``. Other calls run per
    qubit in ``qids`` order exactly as :func:`run_target_calls` runs them,
    including the MUX representative checks: ``representative_of(qid, results)``
    finds the representative in the group's results so far. A failed call stops
    a qubit's later calls under the same policy, and each qubit's result has the
    same shape as :func:`run_target_calls` returns.
    """
    return run_mux_chunk_calls(
        session,
        [qids],
        plan,
        logger,
        skip_call=skip_call,
        representative_of=representative_of,
    )


def run_mux_chunk_calls(
    session: ExecutionRuntime,
    mux_groups: list[list[str]],
    plan: StepCalls,
    logger: Any,
    *,
    skip_call: Callable[[TaskCall, str], bool] | None,
    representative_of: Callable[
        [str, Mapping[str, TargetCallSummaryDict]], tuple[str, TargetCallSummaryDict] | None
    ],
    cross_mux_call_ids: frozenset[str] = frozenset(),
    cross_mux_qubit_call_ids: frozenset[str] = frozenset(),
) -> TargetResultsMap:
    """Run the calls of several MUX groups call by call in one session.

    Each call waits for the previous call of every group. A call whose id is in
    ``cross_mux_call_ids`` (a MUX-level task with ``batch_run``) runs once with
    ``execute_task_batch`` over the qubits of all groups that run it, which are
    the MUX representatives. It stays a batch even when a single representative
    is left, because only the batch fans each representative's result out to just
    the members of its group that are still running; a single-target run would
    publish to every member of the MUX, including stopped members and qubits
    outside the chunk. When such a batch over several representatives raises,
    each representative retries it in a batch of its own (see
    :func:`_run_cross_mux_batch_call`), so one broken MUX does not fail the
    healthy MUXes of the chunk. The members then record the call as
    :func:`run_target_calls` does, seeing their representative's result and
    distributed run.

    A call whose id is in ``cross_mux_qubit_call_ids`` (a qubit-level task with
    ``batch_run``) runs once over the active qubits of every group, without any
    fan-out, and retries MUX by MUX when that batch raises (see
    :func:`_run_cross_mux_qubit_batch_call`). A qubit it fails stops only itself
    for the later calls. Every other call runs group by group as
    :func:`run_multiplexed_mux_calls` runs it for one group. Each qubit's result
    has the same shape as :func:`run_target_calls` returns.
    """
    all_qids = [qid for group in mux_groups for qid in group]
    group_of = {qid: index for index, group in enumerate(mux_groups) for qid in group}
    calls_by_qid: dict[str, list[CallResultDict]] = {qid: [] for qid in all_qids}
    stopped_by: dict[str, str] = {}

    def results_so_far() -> dict[str, TargetCallSummaryDict]:
        return {qid: summarize_target(calls) for qid, calls in calls_by_qid.items()}

    def run_per_qubit(call: TaskCall, qids: list[str]) -> None:
        for qid in qids:
            entry, stops = _run_target_call(
                session,
                call,
                qid,
                plan,
                logger,
                skip_call=skip_call,
                representative=lambda qid=qid: representative_of(qid, results_so_far()),
            )
            calls_by_qid[qid].append(entry)
            if stops:
                stopped_by[qid] = call.resolved_call_id

    for call in plan.calls:
        if call.resolved_call_id in cross_mux_qubit_call_ids:
            active_set = set(_active_qids(call, all_qids, calls_by_qid, stopped_by))
            active_groups = [
                active_group
                for active_group in (
                    [qid for qid in group if qid in active_set] for group in mux_groups
                )
                if active_group
            ]
            entries = _run_cross_mux_qubit_batch_call(session, call, active_groups, plan, logger)
            _record_batch_entries(call, plan, entries, calls_by_qid, stopped_by)
            continue
        if call.resolved_call_id in cross_mux_call_ids:
            active = _active_qids(call, all_qids, calls_by_qid, stopped_by)
            runners = _qids_running(call, active, skip_call)
            if runners:
                fanout = {
                    rep: [
                        qid
                        for qid in active
                        if qid != rep and qid not in runners and group_of[qid] == group_of[rep]
                    ]
                    for rep in runners
                }
                entries = _run_cross_mux_batch_call(session, call, runners, plan, logger, fanout)
                _record_batch_entries(call, plan, entries, calls_by_qid, stopped_by)
                run_per_qubit(call, [qid for qid in active if qid not in runners])
            else:
                run_per_qubit(call, active)
            continue
        for group in mux_groups:
            active = _active_qids(call, group, calls_by_qid, stopped_by)
            if _batches_call(session, call, active, logger, skip_call):
                _apply_batch_call(session, call, active, plan, logger, calls_by_qid, stopped_by)
            else:
                run_per_qubit(call, active)
    # A batch that failed MUX by MUX repeats one error on every qubit of the chunk.
    return compact_failure_reports(
        {qid: summarize_target(calls) for qid, calls in calls_by_qid.items()}
    )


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
                    _failed_entry(call, None, error, details if index == 0 else None)
                    for index, call in enumerate(plan.calls)
                ]
            )
            for qid in qids
        }
    )


def is_run_ending(exc: BaseException) -> bool:
    """Whether ``exc`` cancels or terminates the run; such an exception always propagates."""
    return _ends_run(exc)


def _qids_running(
    call: TaskCall,
    active: list[str],
    skip_call: Callable[[TaskCall, str], bool] | None,
) -> list[str]:
    """The active qids that run ``call`` themselves instead of skipping it.

    A qid whose skip check raises is left out, so the per-qubit path records why
    it cannot run.
    """
    if skip_call is None:
        return list(active)
    runners: list[str] = []
    for qid in active:
        try:
            skipped = skip_call(call, qid)
        except Exception as exc:
            if _ends_run(exc):
                raise
            continue
        if not skipped:
            runners.append(qid)
    return runners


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
