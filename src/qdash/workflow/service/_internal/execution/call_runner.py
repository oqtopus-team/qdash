"""Run a step's task calls on its targets and record one result per call.

Two execution shapes exist, and they keep their own synchronization:

* :func:`run_target_calls` runs every call of the step on one target in order.
  It is used for a qubit, a MUX member, or a coupling inside a worker. Targets in
  different workers progress independently: one target's second call does not
  wait for another target's first call.
* :func:`run_batch_calls` runs each call once over a batch of qubits with
  ``execute_task_batch``. Every call is a barrier for the batch, because the
  hardware experiment measures the qubits together.

:mod:`.mux_calls` combines both for the qubits of whole MUXes. A step boundary is the
all-target barrier: the pipeline finishes a step's Execution before the next step starts.
:mod:`.call_results` defines the shape of the results.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from qdash.workflow.service._internal.execution.call_errors import aborts_batch_retry, is_run_ending
from qdash.workflow.service._internal.execution.call_results import (
    FAILED,
    NOT_MUX_REPRESENTATIVE,
    SKIPPED,
    STOPPED_AFTER_FAILURE,
    batch_entries,
    call_entry,
    failed_entry,
    failure_entry,
    skipped_entry,
    success_entry,
    summarize_target,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from qdash.datamodel.task_call import StepCalls, TaskCall
    from qdash.workflow.service._internal.runtime_protocol import StepRuntime
    from qdash.workflow.service._internal.types import (
        CallResultDict,
        FailedCallResultDict,
        TargetCallSummaryDict,
        TargetResultsMap,
    )


def run_target_calls(
    session: StepRuntime,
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
            calls.append(skipped_entry(call, STOPPED_AFTER_FAILURE, stopped_by))
            continue
        entry, stops = run_call_on_target(
            session, call, target, plan, logger, skip_call=skip_call, representative=representative
        )
        calls.append(entry)
        if stops:
            stopped_by = call.resolved_call_id
    return summarize_target(calls)


def run_call_on_target(
    session: StepRuntime,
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
        if is_run_ending(exc):
            raise
        # The call cannot run on this target at all (for example a MUX task
        # on a standalone qubit): record it as failed, never on guessed hardware.
        entry = failure_entry(call, exc, target)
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
        return skipped_entry(call, NOT_MUX_REPRESENTATIVE), False
    try:
        result = session.execute_task(
            call.name,
            target,
            parameters=call.settings(),
            invocation=plan.invocation(call),
        )
    except Exception as exc:
        if is_run_ending(exc):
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
        entry = failure_entry(call, exc, target)
        # error_details already holds the formatted traceback.
        logger.error(  # noqa: TRY400
            "Failed to execute %s (%s) for %s:\n%s",
            call.name,
            call.resolved_call_id,
            target,
            entry.get("error_details", ""),
        )
        return entry, plan.stops_after_failure(call)
    return success_entry(call, result), False


def _mux_member_failure(
    session: StepRuntime,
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
        rep_entry = call_entry(rep_result, call.resolved_call_id)
        if rep_entry is not None and rep_entry["status"] == SKIPPED:
            # The representative did not run this call here, so any distributed
            # run on record belongs to an earlier execution of it.
            if rep_entry["reason"] != STOPPED_AFTER_FAILURE:
                return None
            after = rep_entry.get("after_call_id", "")
            cause = call_entry(rep_result, after)
            error = f"MUX representative {rep_qid} skipped after failure of {after}"
            if cause is not None and cause["status"] == FAILED:
                error = f"{error}: {cause['error']}"
            return failed_entry(call, None, error)
    distributed = session.distributed_task_run(call.name, target, plan.invocation(call))
    if distributed is not None:
        if distributed.failed:
            return failed_entry(
                call, distributed.task_id, f"MUX distribution failed: {distributed.error}"
            )
        return None
    if rep_entry is not None and rep_entry["status"] == FAILED:
        # The representative failed before distributing this call to the member.
        return failed_entry(
            call,
            rep_entry.get("task_id"),
            f"MUX representative {rep_qid} failed: {rep_entry['error']}",
        )
    return None


def run_batch_calls(
    session: StepRuntime,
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
        active = active_qids(call, qids, calls_by_qid, stopped_by)
        if active:
            apply_batch_call(session, call, active, plan, logger, calls_by_qid, stopped_by)
    return {qid: summarize_target(calls) for qid, calls in calls_by_qid.items()}


def active_qids(
    call: TaskCall,
    qids: list[str],
    calls_by_qid: dict[str, list[CallResultDict]],
    stopped_by: Mapping[str, str],
) -> list[str]:
    """The qids still running ``call``; a stopped qid records it as skipped instead."""
    active: list[str] = []
    for qid in qids:
        if qid in stopped_by:
            calls_by_qid[qid].append(skipped_entry(call, STOPPED_AFTER_FAILURE, stopped_by[qid]))
        else:
            active.append(qid)
    return active


def apply_batch_call(
    session: StepRuntime,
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
    entries = run_call_on_batch(session, call, active, plan, logger, mux_fanout)
    record_batch_entries(call, plan, entries, calls_by_qid, stopped_by)


def run_call_on_batch(
    session: StepRuntime,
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
        results = execute_batch(session, call, qids, plan, logger, mux_fanout)
    except Exception as exc:
        # Hardware left in an unknown state must not run any later batch or call.
        if is_run_ending(exc) or aborts_batch_retry(exc):
            raise
        logger.exception("Batch call %s failed", call.resolved_call_id)
        return {qid: failure_entry(call, exc, qid) for qid in qids}
    return batch_entries(call, qids, results)


def execute_batch(
    session: StepRuntime,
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


def record_batch_entries(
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


def batch_preflight_problems(
    plan: StepCalls,
    task_defaults: Mapping[str, Mapping[str, Any]],
    batch_tasks: Mapping[str, bool],
) -> list[str]:
    """Reasons the batch path cannot run the plan, found before any hardware work.

    ``batch_tasks`` maps each task name to whether it provides a ``batch_runner``.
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
