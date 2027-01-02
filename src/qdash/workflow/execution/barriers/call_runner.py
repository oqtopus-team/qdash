"""Run a step's task calls over batches of qubits and record one result per call.

:func:`run_batch_calls` runs each call once over a batch of qubits with
``execute_task_batch``. Every call is a barrier for the batch, because the hardware experiment
measures the qubits together. :mod:`.mux_calls` runs the qubits of whole MUXes with the same
helpers, and :func:`mux_member_entry` records a MUX-level call on the members its
representative measured. A step boundary is the all-target barrier: the run finishes a step's
Execution before the next step starts. :mod:`.call_results` defines the shape of the results.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from qdash.workflow.execution.call_results import (
    FAILED,
    NOT_MUX_REPRESENTATIVE,
    SKIPPED,
    STOPPED_AFTER_FAILURE,
    batch_entries,
    call_entry,
    failed_entry,
    failure_entry,
    skipped_entry,
    summarize_target,
)
from qdash.workflow.execution.task.errors import aborts_batch_retry, is_run_ending

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash.datamodel.task_call import StepCalls, TaskCall
    from qdash.workflow.execution.barriers.step_runtime import StepRuntime
    from qdash.workflow.execution.call_types import (
        CallResultDict,
        FailedCallResultDict,
        TargetCallSummaryDict,
        TargetResultsMap,
    )


def mux_member_entry(
    session: StepRuntime,
    call: TaskCall,
    target: str,
    plan: StepCalls,
    logger: Any,
    representative: tuple[str, TargetCallSummaryDict] | None,
) -> CallResultDict:
    """The entry of a MUX-level call on ``target``, a member its representative runs it for.

    ``representative`` is the representative's qid and result so far, when it runs in the same
    chunk. The call is skipped on the member, or failed when it stops a target that fails and
    the representative's run did not succeed for this member.
    """
    failure = None
    if plan.stops_after_failure(call):
        failure = _mux_member_failure(session, call, target, plan, representative)
    if failure is not None:
        logger.warning(
            "MUX task %s (%s) failed for %s: %s",
            call.name,
            call.resolved_call_id,
            target,
            failure["error"],
        )
        return failure
    logger.info(
        "Skipping MUX task %s (%s) for %s (not MUX representative)",
        call.name,
        call.resolved_call_id,
        target,
    )
    return skipped_entry(call, NOT_MUX_REPRESENTATIVE)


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
            entries = run_call_on_batch(session, call, active, plan, logger)
            record_batch_entries(call, plan, entries, calls_by_qid, stopped_by)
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
    """Record each qid's entry, and stop the qids the call fails under a stopping policy."""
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
