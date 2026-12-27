"""Run a step's calls on the qubits of whole MUXes, call by call.

:func:`run_multiplexed_mux_calls` runs one MUX and :func:`run_mux_chunk_calls` several. Every
call waits for the previous one on all their qubits, so a call that measures qubits or MUXes
together can run as one batch. Each target's result has the same shape as
:func:`~qdash.workflow.service._internal.execution.call_runner.run_target_calls` returns.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Final

from qdash.datamodel.task_settings import INPUT
from qdash.workflow.service._internal.execution.call_errors import aborts_batch_retry, is_run_ending
from qdash.workflow.service._internal.execution.call_results import batch_entries, summarize_target
from qdash.workflow.service._internal.execution.call_runner import (
    active_qids,
    apply_batch_call,
    execute_batch,
    record_batch_entries,
    run_call_on_batch,
    run_call_on_target,
)
from qdash.workflow.service._internal.execution.failure_reports import compact_failure_reports

if TYPE_CHECKING:
    from collections.abc import Callable

    from qdash.datamodel.task_call import StepCalls, TaskCall
    from qdash.workflow.service._internal.runtime_protocol import StepRuntime
    from qdash.workflow.service._internal.types import (
        CallResultDict,
        TargetCallSummaryDict,
        TargetResultsMap,
    )

# Run parameter of a task that measures several qubits of one MUX together.
MULTIPLEX_QUBITS: Final = "multiplex_qubits"


def requests_multiplexed_qubits(call: TaskCall) -> bool:
    """Whether the call's own run settings set ``multiplex_qubits`` to true."""
    entry = (call.run or {}).get(MULTIPLEX_QUBITS)
    return isinstance(entry, Mapping) and entry.get("value") is True


def run_multiplexed_mux_calls(
    session: StepRuntime,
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
    session: StepRuntime,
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
    ``cross_mux_call_ids`` (a MUX-level task with a ``batch_runner``) runs once with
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
    a ``batch_runner``) runs once over the active qubits of every group, without any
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
            entry, stops = run_call_on_target(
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
            active_set = set(active_qids(call, all_qids, calls_by_qid, stopped_by))
            active_groups = [
                active_group
                for active_group in (
                    [qid for qid in group if qid in active_set] for group in mux_groups
                )
                if active_group
            ]
            entries = _run_cross_mux_qubit_batch_call(session, call, active_groups, plan, logger)
            record_batch_entries(call, plan, entries, calls_by_qid, stopped_by)
            continue
        if call.resolved_call_id in cross_mux_call_ids:
            active = active_qids(call, all_qids, calls_by_qid, stopped_by)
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
                record_batch_entries(call, plan, entries, calls_by_qid, stopped_by)
                run_per_qubit(call, [qid for qid in active if qid not in runners])
            else:
                run_per_qubit(call, active)
            continue
        for group in mux_groups:
            active = active_qids(call, group, calls_by_qid, stopped_by)
            if _batches_call(session, call, active, logger, skip_call):
                apply_batch_call(session, call, active, plan, logger, calls_by_qid, stopped_by)
            else:
                run_per_qubit(call, active)
    # A batch that failed MUX by MUX repeats one error on every qubit of the chunk.
    return compact_failure_reports(
        {qid: summarize_target(calls) for qid, calls in calls_by_qid.items()}
    )


def _batches_call(
    session: StepRuntime,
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
        if is_run_ending(exc):
            raise
        return False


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
            if is_run_ending(exc):
                raise
            continue
        if not skipped:
            runners.append(qid)
    return runners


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
