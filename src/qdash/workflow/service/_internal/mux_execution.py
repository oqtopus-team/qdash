"""Run a step's calls on the targets of one Prefect task, honoring MUX-level tasks.

A MUX-level task runs only on its MUX representative (local slot 0 in the chip
topology's MUX mapping); the other members skip it and see the representative's
result. The functions here take the session the task runs in, so the Prefect task
wrappers of :mod:`.scheduling_tasks` choose between the owner session and a borrowed
worker session.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from qdash.common.mux_mapping import canonical_qid
from qdash.workflow.service._internal.call_runner import (
    requests_multiplexed_qubits,
    run_multiplexed_mux_calls,
    run_target_calls,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from qdash.common.mux_mapping import MuxMapping
    from qdash.datamodel.task_call import StepCalls, TaskCall
    from qdash.workflow.service._internal.runtime import ExecutionRuntime
    from qdash.workflow.service._internal.types import (
        TargetCallSummaryDict,
        TargetResultsMap,
    )


def is_mux_representative(qid: str, mux_mapping: MuxMapping | None = None) -> bool:
    """Check if the qubit is the MUX representative (local slot 0 of its MUX).

    For MUX tasks, only the representative qubit executes the task. The slot
    comes from the chip topology's MUX mapping (``qid % 4`` for the legacy
    mapping).

    Args:
        qid: Qubit ID
        mux_mapping: MUX membership; the legacy mapping if None

    Returns:
        True if this qubit is the MUX representative

    Raises:
        MuxMappingError: If an explicit mapping does not contain the qubit
    """
    from qdash.common.mux_mapping import MuxMapping, MuxMappingError

    mapping = mux_mapping if mux_mapping is not None else MuxMapping.legacy()
    try:
        return mapping.slot_of(qid) == 0
    except MuxMappingError:
        if mapping.unbounded:
            # If qid is not a simple integer, assume it's a representative
            return True
        raise


def should_skip_task_for_qid(
    task_name: str,
    qid: str,
    backend_name: str,
    session: ExecutionRuntime | None = None,
) -> bool:
    """Check if a task should be skipped for the given qubit.

    MUX tasks are only executed for the representative qubit of each MUX.

    Args:
        task_name: Name of the task
        qid: Qubit ID
        backend_name: Backend name (e.g., 'qubex', 'qubex_emulator')
        session: Session whose MUX mapping decides the representative

    Returns:
        True if the task should be skipped for this qubit

    Raises:
        MuxMappingError: If a MUX task targets a standalone qubit
    """
    from qdash.common.mux_mapping import MuxMappingError
    from qdash.workflow.calibtasks.active_protocols import is_mux_task

    if is_mux_task(task_name, backend_name):
        mapping = session.mux_mapping if session is not None else None
        if mapping is not None and mapping.is_standalone(qid):
            # Never pick an arbitrary MUX for a qubit that is not multiplexed.
            raise MuxMappingError(
                f"{task_name} is a MUX-level task and cannot run on standalone qubit {qid}; "
                "it is in no MUX of the chip topology"
            )
        if not is_mux_representative(qid, mapping):
            return True
    return False


def mux_skip(session: ExecutionRuntime) -> Callable[[TaskCall, str], bool]:
    """A ``skip_call`` that skips MUX tasks on non-representative qubits.

    The session's MUX mapping decides the representative; a MUX task on a
    standalone qubit raises, and the caller records that call as failed.
    """
    backend_name = session.backend_name

    def skip(call: TaskCall, qid: str) -> bool:
        return should_skip_task_for_qid(call.name, qid, backend_name, session)

    return skip


def _representatives_first(
    session: ExecutionRuntime, qids: list[str], plan: StepCalls
) -> list[str]:
    """``qids`` with MUX representatives moved ahead of the other members.

    Only a plan with a MUX task is reordered, stably, so a member's skipped MUX
    call can see its representative's result. A group whose ordering strategy
    puts other slots first (for example a checkerboard) is otherwise unchanged.
    """
    from qdash.common.mux_mapping import MuxMappingError
    from qdash.workflow.calibtasks.active_protocols import is_mux_task

    backend_name = session.backend_name
    if not any(is_mux_task(call.name, backend_name) for call in plan.calls):
        return list(qids)
    try:
        mapping = session.mux_mapping
    except MuxMappingError:
        # Every MUX call fails on the unusable mapping; keep the planned order.
        return list(qids)

    def is_representative(qid: str) -> bool:
        try:
            return is_mux_representative(qid, mapping)
        except MuxMappingError:
            return False

    return sorted(qids, key=lambda qid: not is_representative(qid))


def _mux_representative_result(
    session: ExecutionRuntime, qid: str, results: Mapping[str, TargetCallSummaryDict]
) -> tuple[str, TargetCallSummaryDict] | None:
    """The MUX representative of ``qid`` and its result, when it ran in ``results``."""
    # Resolved only for a skipped MUX call, where the mapping already resolved.
    mapping = session.mux_mapping
    mux_id = mapping.find_mux(qid)
    if mux_id is None:
        return None
    rep_qid = canonical_qid(mapping.qids_of(mux_id)[0])
    return next(
        ((ran, result) for ran, result in results.items() if canonical_qid(ran) == rep_qid),
        None,
    )


def execute_mux_qubits_with_session(
    session: ExecutionRuntime,
    qids: list[str],
    plan: StepCalls,
    logger: Any,
) -> TargetResultsMap:
    """Run the step's calls for each qubit of a MUX group, one qubit after another.

    When the plan has a MUX task the representative runs first, and each other
    member sees its result: a member stops at a MUX call the representative
    failed or never ran, unless the representative distributed a successful run
    of that call to it. Results keep the order of ``qids``.

    When a call sets ``multiplex_qubits`` in its run settings, the group runs
    call by call instead (see ``run_multiplexed_mux_calls``) so that call can
    measure the MUX's remaining qubits together in one batch.
    """
    skip = mux_skip(session)
    ordered = _representatives_first(session, qids, plan)
    if any(requests_multiplexed_qubits(call) for call in plan.calls):
        multiplexed = run_multiplexed_mux_calls(
            session,
            ordered,
            plan,
            logger,
            skip_call=skip,
            representative_of=lambda qid, so_far: _mux_representative_result(session, qid, so_far),
        )
        return {qid: multiplexed[qid] for qid in qids}

    results: TargetResultsMap = {}
    for qid in ordered:
        results[qid] = run_target_calls(
            session,
            qid,
            plan,
            logger,
            skip_call=skip,
            representative=lambda qid=qid: _mux_representative_result(session, qid, results),
        )
    return {qid: results[qid] for qid in qids}


def execute_single_qubit_with_session(
    session: ExecutionRuntime,
    qid: str,
    plan: StepCalls,
    logger: Any,
) -> TargetCallSummaryDict:
    """Run the step's calls for a single qubit using the provided session."""
    return run_target_calls(session, qid, plan, logger, skip_call=mux_skip(session))


def execute_coupling_pair_with_session(
    session: ExecutionRuntime,
    coupling_qid: str,
    plan: StepCalls,
    logger: Any,
) -> TargetCallSummaryDict:
    """Run the step's calls for a coupling pair using the provided session."""
    return run_target_calls(session, coupling_qid, plan, logger)
