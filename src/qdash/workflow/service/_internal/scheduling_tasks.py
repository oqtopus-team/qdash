"""Internal Prefect tasks and parallel runners for calibration workflows.

These are internal implementation details and should not be imported directly.

Tasks:
    calibrate_mux_qubits: Execute tasks for qubits in a single MUX sequentially
    calibrate_single_qubit: Execute tasks for a single qubit
    execute_coupling_pair: Execute tasks for a single coupling pair
    calibrate_qubit_batch: Execute batch-capable tasks for qubits in one session

Multiprocess parallel runners, each task in its own process (see :mod:`.dask_runner`):
    - run_mux_calibrations_parallel: Run multiple MUX groups in parallel processes
    - run_qubit_calibrations_parallel: Run multiple qubits in parallel processes
    - run_coupling_calibrations_parallel: Run multiple coupling pairs in parallel processes
    - run_qubit_batch_calibration_isolated: Run one qubit batch in an isolated process

Every runner takes the step's normalized calls as one ``StepCalls`` plan and
returns, per target, the ordered call results built by ``call_runner``; MUX-level
task handling lives in :mod:`.mux_execution`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, TypeVar

from prefect import get_run_logger, task

# Runtime imports: Prefect resolves the annotations of the flows defined here.
from qdash.datamodel.task_call import StepCalls  # noqa: TC001
from qdash.workflow.service._internal.call_runner import run_batch_calls
from qdash.workflow.service._internal.dask_runner import (
    ensure_prefect_logging,
    flush_prefect_logs,
    gather_subprocess_results,
    run_dask_flow,
)
from qdash.workflow.service._internal.mux_execution import (
    execute_coupling_pair_with_session,
    execute_mux_qubits_with_session,
    execute_single_qubit_with_session,
)
from qdash.workflow.service._internal.runtime import borrowed_session
from qdash.workflow.service._internal.settings import WorkerSpec  # noqa: TC001
from qdash.workflow.service._internal.types import (  # noqa: TC001
    TargetCallSummaryDict,
    TargetResultsMap,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from qdash.workflow.service._internal.runtime import ExecutionRuntime

_T = TypeVar("_T")


def _get_session() -> ExecutionRuntime:
    """Get the current session from global context (internal use)."""
    from qdash.workflow.service._internal.session_context import get_current_session

    session = get_current_session()
    if session is None:
        msg = "No active calibration session."
        raise RuntimeError(msg)
    return session


def _run_in_task_session(
    worker: WorkerSpec | None,
    qids: list[str],
    body: Callable[[ExecutionRuntime, Any], _T],
) -> _T:
    """Run ``body(session, logger)`` inside a Prefect task.

    With a ``worker``, the body runs in a worker session borrowed for ``qids``;
    without one, it uses the owner session of this process. Prefect logging is
    set up first and flushed last because Dask worker processes may otherwise
    exit before their task logs reach the API.
    """
    ensure_prefect_logging()
    logger = get_run_logger()
    try:
        if worker is None:
            return body(_get_session(), logger)
        with borrowed_session(worker, qids) as session:
            return body(session, logger)
    finally:
        flush_prefect_logs()


def _mux_task_run_name() -> str:
    """Generate dynamic task name for MUX calibration tasks."""
    from prefect.runtime import task_run

    qids = task_run.parameters.get("qids", [])
    if qids:
        # MUX membership lives in the chip topology, so label by qubit range.
        return f"mux-Q{qids[0]}-{qids[-1]}"
    return "mux-calibration"


def _single_qubit_task_run_name() -> str:
    """Generate dynamic task name for single qubit calibration tasks."""
    from prefect.runtime import task_run

    qid = task_run.parameters.get("qid", "?")
    return f"qubit-{qid}"


def _coupling_task_run_name() -> str:
    """Generate dynamic task name for coupling pair calibration tasks."""
    from prefect.runtime import task_run

    coupling_qid = task_run.parameters.get("coupling_qid", "?-?")
    return f"coupling-{coupling_qid}"


def _qubit_batch_task_run_name() -> str:
    """Generate dynamic task name for simultaneous qubit batch tasks."""
    from prefect.runtime import task_run

    qids = task_run.parameters.get("qids", [])
    return f"simultaneous-Q{'-'.join(map(str, qids))}"


@task(task_run_name=_mux_task_run_name, log_prints=True)
def calibrate_mux_qubits(
    qids: list[str],
    plan: StepCalls,
    worker: WorkerSpec | None = None,
) -> TargetResultsMap:
    """Execute a step's calls for qubits in a single MUX sequentially (Prefect task).

    For MUX-level tasks, only the representative qubit (local slot 0) executes
    the task. Other qubits in the MUX are skipped for MUX tasks.

    Note: This Prefect task uses threading. For true parallel execution with
    qubex backend, use run_mux_calibrations_parallel() instead, which
    spawns separate processes to avoid qubex's global state issues.

    Args:
        qids: List of qubit IDs in the MUX
        plan: The step's calls and failure policy
        worker: The owner's ``WorkerSpec``. If provided, runs in a borrowed
            worker session; if None, uses the owner session in this process.

    Returns:
        Dictionary mapping qid to its ordered call results
    """
    return _run_in_task_session(
        worker,
        qids,
        lambda session, logger: execute_mux_qubits_with_session(session, qids, plan, logger),
    )


@task(task_run_name=_single_qubit_task_run_name, log_prints=True)
def calibrate_single_qubit(
    qid: str,
    plan: StepCalls,
    worker: WorkerSpec | None = None,
) -> tuple[str, TargetCallSummaryDict]:
    """Execute a step's calls for a single qubit (Prefect task).

    For MUX-level tasks, only the representative qubit (local slot 0) executes
    the task. Other qubits in the MUX are skipped for MUX tasks.

    Args:
        qid: Qubit ID
        plan: The step's calls and failure policy
        worker: The owner's ``WorkerSpec``. If provided, runs in a borrowed
            worker session; if None, uses the owner session in this process.

    Returns:
        Tuple of (qid, ordered call results)
    """
    result = _run_in_task_session(
        worker,
        [qid],
        lambda session, logger: execute_single_qubit_with_session(session, qid, plan, logger),
    )
    return qid, result


@task(task_run_name=_coupling_task_run_name, log_prints=True)
def execute_coupling_pair(
    coupling_qid: str,
    plan: StepCalls,
    worker: WorkerSpec | None = None,
) -> tuple[str, TargetCallSummaryDict]:
    """Execute a step's calls for a single coupling pair.

    Args:
        coupling_qid: Coupling ID (e.g., "0-1")
        plan: The step's calls and failure policy
        worker: The owner's ``WorkerSpec``. If provided, runs in a borrowed
            worker session; if None, uses the owner session in this process.

    Returns:
        Tuple of (coupling_qid, ordered call results)
    """
    result = _run_in_task_session(
        worker,
        coupling_qid.split("-"),
        lambda session, logger: execute_coupling_pair_with_session(
            session, coupling_qid, plan, logger
        ),
    )
    return coupling_qid, result


@task(task_run_name=_qubit_batch_task_run_name, log_prints=True)
def calibrate_qubit_batch(
    qids: list[str],
    plan: StepCalls,
    worker: WorkerSpec,
) -> TargetResultsMap:
    """Execute batch-capable calls for qids in one isolated session."""
    return _run_in_task_session(
        worker,
        qids,
        lambda session, logger: run_batch_calls(session, qids, plan, logger),
    )


def _run_qubit_batch_flow(
    qids: list[str],
    plan: StepCalls,
    worker: WorkerSpec,
) -> TargetResultsMap:
    return calibrate_qubit_batch.submit(qids=qids, plan=plan, worker=worker).result()


def _run_mux_parallel_flow(
    mux_groups: list[list[str]],
    plan: StepCalls,
    worker: WorkerSpec,
) -> TargetResultsMap:
    logger = get_run_logger()
    logger.info("Running %s MUX groups in parallel processes", len(mux_groups))
    futures = [
        calibrate_mux_qubits.submit(qids=group, plan=plan, worker=worker) for group in mux_groups
    ]
    return gather_subprocess_results(logger, "qubit", (f.result() for f in futures))


def _run_qubit_parallel_flow(
    qids: list[str],
    plan: StepCalls,
    worker: WorkerSpec,
) -> TargetResultsMap:
    logger = get_run_logger()
    logger.info("Running %s qubits in parallel processes", len(qids))
    futures = [calibrate_single_qubit.submit(qid=qid, plan=plan, worker=worker) for qid in qids]
    return gather_subprocess_results(logger, "qubit", (dict([f.result()]) for f in futures))


def _run_coupling_parallel_flow(
    coupling_qids: list[str],
    plan: StepCalls,
    worker: WorkerSpec,
) -> TargetResultsMap:
    logger = get_run_logger()
    logger.info("Running %s coupling pairs in parallel processes", len(coupling_qids))
    futures = [
        execute_coupling_pair.submit(coupling_qid=cqid, plan=plan, worker=worker)
        for cqid in coupling_qids
    ]
    return gather_subprocess_results(logger, "coupling", (dict([f.result()]) for f in futures))


def run_qubit_batch_calibration_isolated(
    qids: list[str],
    plan: StepCalls,
    worker: WorkerSpec,
) -> TargetResultsMap:
    """Run batch-capable qubit calls in one isolated process.

    This is used for hardware-aware tasks that must receive all qids in one
    ``execute_task_batch`` call, while still avoiding qubex global state in the
    parent flow process.
    """
    return run_dask_flow(_run_qubit_batch_flow, 1 if qids else 0, qids, plan, worker)


def run_mux_calibrations_parallel(
    mux_groups: list[list[str]],
    plan: StepCalls,
    worker: WorkerSpec,
) -> TargetResultsMap:
    """Run multiple MUX group calibrations in parallel using separate processes.

    Each MUX group runs in its own process with isolated memory space,
    avoiding qubex's global state issues. Within a group the qubits run one
    after another; groups do not wait for each other between calls.

    Args:
        mux_groups: List of MUX groups, where each group is a list of qubit IDs
        plan: The step's calls and failure policy
        worker: The owner's ``WorkerSpec`` that every worker session inherits

    Returns:
        Dictionary mapping qid to results (combined from all MUX groups)
    """
    return run_dask_flow(_run_mux_parallel_flow, len(mux_groups), mux_groups, plan, worker)


def run_qubit_calibrations_parallel(
    qids: list[str],
    plan: StepCalls,
    worker: WorkerSpec,
) -> TargetResultsMap:
    """Run multiple qubit calibrations in parallel using separate processes.

    Each qubit runs in its own process with isolated memory space,
    avoiding qubex's global state issues.

    Args:
        qids: List of qubit IDs to calibrate in parallel
        plan: The step's calls and failure policy
        worker: The owner's ``WorkerSpec`` that every worker session inherits

    Returns:
        Dictionary mapping qid to results
    """
    return run_dask_flow(_run_qubit_parallel_flow, len(qids), qids, plan, worker)


def run_coupling_calibrations_parallel(
    coupling_qids: list[str],
    plan: StepCalls,
    worker: WorkerSpec,
) -> TargetResultsMap:
    """Run multiple coupling pair calibrations in parallel using separate processes.

    Each coupling pair runs in its own process with isolated memory space,
    avoiding qubex's global state issues.

    Args:
        coupling_qids: List of coupling IDs (e.g., ["0-1", "2-3"])
        plan: The step's calls and failure policy
        worker: The owner's ``WorkerSpec`` that every worker session inherits

    Returns:
        Dictionary mapping coupling_qid to results
    """
    return run_dask_flow(
        _run_coupling_parallel_flow, len(coupling_qids), coupling_qids, plan, worker
    )
