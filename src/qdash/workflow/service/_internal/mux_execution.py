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
from qdash.datamodel.task_settings import INPUT
from qdash.workflow.service._internal.call_runner import (
    batch_preflight_problems,
    requests_multiplexed_qubits,
    run_multiplexed_mux_calls,
    run_mux_chunk_calls,
    run_target_calls,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from qdash.common.mux_mapping import MuxMapping
    from qdash.datamodel.task_call import StepCalls, TaskCall
    from qdash.workflow.calibtasks.instances import ProjectTaskClasses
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
    from qdash.workflow.calibtasks.instances import is_mux_task

    project_tasks = session.project_task_classes if session is not None else None
    if is_mux_task(task_name, backend_name, project_tasks):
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
    from qdash.workflow.calibtasks.instances import is_mux_task

    backend_name = session.backend_name
    project_tasks = session.project_task_classes
    if not any(is_mux_task(call.name, backend_name, project_tasks) for call in plan.calls):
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


def batch_capable_tasks(
    backend_name: str, project_tasks: ProjectTaskClasses | None = None
) -> dict[str, bool]:
    """Task name -> whether the task implements ``batch_run`` on this backend.

    ``project_tasks`` holds the classes of the tasks the runtime's project defines.
    """
    from qdash.workflow.calibtasks.instances import backend_task_classes

    return {
        name: task_class.supports_batch_run()
        for name, task_class in backend_task_classes(backend_name, project_tasks).items()
    }


def parallel_batch_preflight_problems(
    plan: StepCalls,
    task_defaults: Mapping[str, Mapping[str, Any]],
    backend_name: str,
    project_tasks: ProjectTaskClasses | None = None,
) -> list[str]:
    """Reasons ``parallel_batch`` cannot run the plan, found before any hardware work.

    Every call must implement ``batch_run`` and have no calibration input
    overrides, because ``parallel_batch`` runs each call once per chunk (a
    MUX-level task over the MUX representatives, a qubit-level task over the
    active qubits of every MUX) and never falls back to single-target runs.
    """
    return batch_preflight_problems(
        plan, task_defaults, batch_capable_tasks(backend_name, project_tasks)
    )


def simultaneous_spectroscopy_preflight_problems(
    plan: StepCalls,
    task_defaults: Mapping[str, Mapping[str, Any]],
    backend_name: str,
    project_tasks: ProjectTaskClasses | None = None,
) -> list[str]:
    """Reasons ``simultaneous_spectroscopy`` cannot run the plan, found before any hardware work.

    Besides the shared batch checks, MUX-level tasks are rejected: a
    ``simultaneous_spectroscopy`` batch holds one qubit per MUX slot and never fans
    a MUX result out to the members, so a MUX-level result would publish only the
    batch's qubit (a remapped resonator would then sit on two qubits) and the next
    slot batch would measure the MUX again from that state.
    """
    from qdash.workflow.calibtasks.instances import is_mux_task

    capable = batch_capable_tasks(backend_name, project_tasks)
    problems = batch_preflight_problems(plan, task_defaults, capable)
    problems.extend(
        f"{plan.step_id}.{call.resolved_call_id} ({call.name}): task is MUX-level; "
        "run it with parallel_batch or parallel_by_mux"
        for call in plan.calls
        if capable.get(call.name) is not None
        and is_mux_task(call.name, backend_name, project_tasks)
    )
    return problems


def check_simultaneous_spectroscopy_plan(session: ExecutionRuntime, plan: StepCalls) -> None:
    """Raise ``ValueError`` before any hardware work when ``simultaneous_spectroscopy`` cannot run."""
    problems = simultaneous_spectroscopy_preflight_problems(
        plan, session.task_parameters, session.backend_name, session.project_task_classes
    )
    if problems:
        raise ValueError("simultaneous_spectroscopy cannot run this step: " + "; ".join(problems))


def check_parallel_batch_plan(session: ExecutionRuntime, plan: StepCalls) -> None:
    """Raise ``ValueError`` before any hardware work when ``parallel_batch`` cannot run ``plan``."""
    problems = parallel_batch_preflight_problems(
        plan, session.task_parameters, session.backend_name, session.project_task_classes
    )
    if problems:
        raise ValueError("parallel_batch cannot run this step: " + "; ".join(problems))


def parallel_batch_target_problems(
    plan: StepCalls,
    qids: list[str],
    mux_mapping: MuxMapping,
    backend_name: str,
    project_tasks: ProjectTaskClasses | None = None,
) -> list[str]:
    """Reasons ``parallel_batch`` cannot run ``plan`` on the selected ``qids``.

    A MUX-level call runs on a MUX's representative (local slot 0) and fans its
    result out to the members, so a selection that keeps members of a MUX but
    drops its representative leaves those members without the MUX result they
    depend on. Standalone qubits belong to no MUX and are not checked.
    """
    from qdash.workflow.calibtasks.instances import is_mux_task

    mux_calls = [
        call.name for call in plan.calls if is_mux_task(call.name, backend_name, project_tasks)
    ]
    if not mux_calls:
        return []
    mux_ids, _ = mux_mapping.partition_qids(qids)
    selected = {canonical_qid(qid) for qid in qids}
    problems: list[str] = []
    for mux_id in mux_ids:
        representative = mux_mapping.slots_of(mux_id).get(0)
        if representative is None or representative in selected:
            continue
        members = [qid for qid in mux_mapping.qids_of(mux_id) if qid in selected]
        problems.append(
            f"MUX {mux_id} keeps qubits {members} but excludes its representative "
            f"{representative}, which runs the MUX-level calls {sorted(set(mux_calls))}; "
            f"include qubit {representative} or exclude the whole MUX"
        )
    return problems


def check_parallel_batch_targets(
    session: ExecutionRuntime, plan: StepCalls, qids: list[str], *, step: str
) -> None:
    """Raise ``ValueError`` before any hardware work when ``qids`` drop a needed representative."""
    problems = parallel_batch_target_problems(
        plan, qids, session.mux_mapping, session.backend_name, session.project_task_classes
    )
    if problems:
        raise ValueError(
            f"[{step}] parallel_batch cannot run these targets: " + "; ".join(problems)
        )


def cross_mux_batch_call_ids(
    session: ExecutionRuntime, plan: StepCalls, logger: Any
) -> tuple[frozenset[str], frozenset[str]]:
    """Ids of the plan's calls that a MUX chunk runs once across its MUXes.

    Returns ``(mux_level, qubit_level)``: a MUX-level task with ``batch_run``
    runs over the chunk's MUX representatives, a qubit-level task with
    ``batch_run`` over the active qubits of every MUX. The task's
    ``is_mux_level`` decides which; it is never inferred from which qubits
    run, because a chunk of slot-0 qubits runs a MUX-level call on all of them.
    A call with calibration input overrides, which batch execution rejects, runs
    MUX by MUX instead.
    """
    from qdash.workflow.calibtasks.instances import is_mux_task

    backend_name = session.backend_name
    project_tasks = session.project_task_classes
    capable = batch_capable_tasks(backend_name, project_tasks)
    mux_level: set[str] = set()
    qubit_level: set[str] = set()
    for call in plan.calls:
        if capable.get(call.name) is not True:
            continue
        effective = call.effective_settings(session.task_parameters)
        if effective.get(INPUT):
            logger.warning(
                "Running %s (%s) MUX by MUX: batch execution does not support "
                "calibration input overrides (%s)",
                call.name,
                call.resolved_call_id,
                ", ".join(sorted(effective[INPUT])),
            )
            continue
        if is_mux_task(call.name, backend_name, project_tasks):
            mux_level.add(call.resolved_call_id)
        else:
            qubit_level.add(call.resolved_call_id)
    return frozenset(mux_level), frozenset(qubit_level)


def execute_mux_chunk_with_session(
    session: ExecutionRuntime,
    mux_groups: list[list[str]],
    plan: StepCalls,
    logger: Any,
) -> TargetResultsMap:
    """Run the step's calls for a chunk of MUX groups in one session.

    A MUX-level call with ``batch_run`` runs once over the representatives of
    the chunk's MUXes that are still running (as a batch even when one is left),
    so the backend can measure them together and each result reaches only the
    chunk's running members of that MUX; each member
    then records the call exactly as in :func:`execute_mux_qubits_with_session`,
    from its representative's result and distributed run. A qubit-level call
    with ``batch_run`` runs once over the running qubits of every MUX of the
    chunk, without fan-out, retrying MUX by MUX if that batch raises. The other
    calls run MUX by MUX, call by call, and a call with ``multiplex_qubits``
    still batches the qubits of one MUX. A representative that failed or stopped leaves the
    later batches, and its members fail or skip under the step's policy.

    A chunk of one MUX still runs such a call as a batch, so ``parallel_batch``
    never falls back to single-target runs. A plan with no such call runs each
    MUX with :func:`execute_mux_qubits_with_session` unchanged. Results are keyed
    by qid.
    """
    groups = [list(group) for group in mux_groups if group]
    call_ids, qubit_call_ids = cross_mux_batch_call_ids(session, plan, logger)
    if not call_ids and not qubit_call_ids:
        results: TargetResultsMap = {}
        for group in groups:
            results.update(execute_mux_qubits_with_session(session, group, plan, logger))
        return results
    chunk_results = run_mux_chunk_calls(
        session,
        [_representatives_first(session, group, plan) for group in groups],
        plan,
        logger,
        skip_call=mux_skip(session),
        representative_of=lambda qid, so_far: _mux_representative_result(session, qid, so_far),
        cross_mux_call_ids=call_ids,
        cross_mux_qubit_call_ids=qubit_call_ids,
    )
    return {qid: chunk_results[qid] for group in groups for qid in group}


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
