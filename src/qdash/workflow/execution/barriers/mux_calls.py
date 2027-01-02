"""Run a step's calls on the qubits of whole MUXes, call by call.

Every call waits for the previous one on all their qubits, so each runs as one batch over the
MUXes of a ``parallel_batch`` chunk. Each target's result has the same shape as
:func:`~qdash.workflow.execution.barriers.call_runner.run_batch_calls` returns.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from qdash.workflow.execution.barriers.call_runner import (
    active_qids,
    execute_batch,
    mux_member_entry,
    record_batch_entries,
    run_call_on_batch,
)
from qdash.workflow.execution.call_results import batch_entries, failure_entry, summarize_target
from qdash.workflow.execution.failure_reports import compact_failure_reports
from qdash.workflow.execution.task.errors import aborts_batch_retry, is_run_ending

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from qdash.datamodel.task_call import StepCalls, TaskCall
    from qdash.workflow.execution.barriers.step_runtime import StepRuntime
    from qdash.workflow.execution.call_types import (
        CallResultDict,
        TargetCallSummaryDict,
        TargetResultsMap,
    )


def run_mux_chunk_calls(
    session: StepRuntime,
    mux_groups: list[list[str]],
    plan: StepCalls,
    logger: Any,
    *,
    mux_level_call_ids: frozenset[str],
    skip_call: Callable[[TaskCall, str], bool],
    representative_of: Callable[
        [str, Mapping[str, TargetCallSummaryDict]], tuple[str, TargetCallSummaryDict] | None
    ],
) -> TargetResultsMap:
    """Run the calls of several MUX groups call by call in one session.

    Each call waits for the previous call of every group, and every call's task has a
    ``batch_runner`` (``check_parallel_batch_plan``). A call whose id is in
    ``mux_level_call_ids`` (a MUX-level task) runs once with ``execute_task_batch`` over the
    qubits of all groups that run it, which are the MUX representatives: the qubits
    ``skip_call`` does not skip. It stays a batch even when a single representative is left,
    because only the batch fans each representative's result out to just the members of its
    group that are still running; a single-target run would publish to every member of the
    MUX, including stopped members and qubits outside the chunk. When such a batch over
    several representatives raises, each representative retries it in a batch of its own (see
    :func:`_run_cross_mux_batch_call`), so one broken MUX does not fail the healthy MUXes of
    the chunk. The members then record the call from their representative's result
    (``representative_of``) and distributed run.

    Every other call runs once over the active qubits of every group, without any fan-out, and
    retries MUX by MUX when that batch raises (see :func:`_run_cross_mux_qubit_batch_call`). A
    qubit it fails stops only itself for the later calls.
    """
    all_qids = [qid for group in mux_groups for qid in group]
    group_of = {qid: index for index, group in enumerate(mux_groups) for qid in group}
    calls_by_qid: dict[str, list[CallResultDict]] = {qid: [] for qid in all_qids}
    stopped_by: dict[str, str] = {}

    for call in plan.calls:
        active = active_qids(call, all_qids, calls_by_qid, stopped_by)
        if call.resolved_call_id not in mux_level_call_ids:
            active_set = set(active)
            active_groups = [
                active_group
                for group in mux_groups
                if (active_group := [qid for qid in group if qid in active_set])
            ]
            entries = _run_cross_mux_qubit_batch_call(session, call, active_groups, plan, logger)
            record_batch_entries(call, plan, entries, calls_by_qid, stopped_by)
            continue
        runners, refused = _split_runners(call, active, skip_call, logger)
        record_batch_entries(call, plan, refused, calls_by_qid, stopped_by)
        members = [qid for qid in active if qid not in runners and qid not in refused]
        if runners:
            fanout = {
                rep: [qid for qid in members if group_of[qid] == group_of[rep]] for rep in runners
            }
            entries = _run_cross_mux_batch_call(session, call, runners, plan, logger, fanout)
            record_batch_entries(call, plan, entries, calls_by_qid, stopped_by)
        so_far = {qid: summarize_target(calls) for qid, calls in calls_by_qid.items()}
        skipped = {
            qid: mux_member_entry(session, call, qid, plan, logger, representative_of(qid, so_far))
            for qid in members
        }
        record_batch_entries(call, plan, skipped, calls_by_qid, stopped_by)
    # A batch that failed MUX by MUX repeats one error on every qubit of the chunk.
    return compact_failure_reports(
        {qid: summarize_target(calls) for qid, calls in calls_by_qid.items()}
    )


def _split_runners(
    call: TaskCall,
    active: list[str],
    skip_call: Callable[[TaskCall, str], bool],
    logger: Any,
) -> tuple[list[str], dict[str, CallResultDict]]:
    """The active qids that run ``call`` themselves, and a failed entry for each one whose
    skip check raises: the call cannot run on it at all (a MUX task on a standalone qubit)."""
    runners: list[str] = []
    refused: dict[str, CallResultDict] = {}
    for qid in active:
        try:
            skipped = skip_call(call, qid)
        except Exception as exc:
            if is_run_ending(exc):
                raise
            logger.exception("Cannot run %s (%s) for %s", call.name, call.resolved_call_id, qid)
            refused[qid] = failure_entry(call, exc, qid)
            continue
        if not skipped:
            runners.append(qid)
    return runners, refused


def _run_cross_mux_batch_call(
    session: StepRuntime,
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
        return run_call_on_batch(session, call, representatives, plan, logger, mux_fanout)
    try:
        results = execute_batch(session, call, representatives, plan, logger, mux_fanout)
    except Exception as exc:
        if is_run_ending(exc):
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
                run_call_on_batch(session, call, [rep], plan, logger, {rep: list(mux_fanout[rep])})
            )
        return entries
    return batch_entries(call, representatives, results)


def _run_cross_mux_qubit_batch_call(
    session: StepRuntime,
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
        return run_call_on_batch(session, call, active_groups[0], plan, logger)
    qids = [qid for group in active_groups for qid in group]
    try:
        results = execute_batch(session, call, qids, plan, logger, None)
    except Exception as exc:
        if is_run_ending(exc):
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
            entries.update(run_call_on_batch(session, call, group, plan, logger))
        return entries
    return batch_entries(call, qids, results)
