"""Internal Prefect tasks and parallel runners for calibration workflows.

These are internal implementation details and should not be imported directly.

Tasks:
    calibrate_mux_qubits: Execute tasks for qubits in a single MUX sequentially
    calibrate_mux_chunk: Execute tasks for a chunk of MUXes in one worker session
    calibrate_mux_qubits_in_session: The same, in the owner session of this process
    calibrate_single_qubit: Execute tasks for a single qubit
    execute_coupling_pair: Execute tasks for a single coupling pair

Multiprocess parallel runners, each task in its own process (see :mod:`.dask_runner`):
    - run_mux_calibrations_parallel: Run multiple MUX groups in parallel processes
    - run_mux_chunks_parallel: Run chunks of MUX groups in parallel processes
    - run_qubit_calibrations_parallel: Run multiple qubits in parallel processes
    - run_coupling_calibrations_parallel: Run multiple coupling pairs in parallel processes

Every runner takes the step's normalized calls as one ``StepCalls`` plan and
returns, per target, the ordered call results of :mod:`.call_results`; MUX-level
task handling lives in :mod:`.mux_execution`.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

from prefect import get_run_logger, task

# Runtime imports: Prefect resolves the annotations of the flows defined here.
from qdash.datamodel.task_call import StepCalls  # noqa: TC001
from qdash.workflow.engine.prefect_tasks import CACHE_POLICY_NO_CACHE
from qdash.workflow.service._internal.execution.call_errors import (
    aborts_batch_retry,
    is_lost_worker,
    is_run_ending,
)
from qdash.workflow.service._internal.execution.call_results import chunk_failure_results
from qdash.workflow.service._internal.execution.dask_runner import (
    ensure_prefect_logging,
    flush_prefect_logs,
    gather_subprocess_results,
    run_dask_flow,
)
from qdash.workflow.service._internal.execution.mux_execution import (
    execute_coupling_pair_with_session,
    execute_mux_chunk_with_session,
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
    from collections.abc import Callable, Generator

    from qdash.workflow.service._internal.runtime import CalibrationRuntime
    from qdash.workflow.service._internal.runtime_protocol import StepRuntime

_T = TypeVar("_T")


class HardwareTaskReplayError(RuntimeError):
    """A hardware task was started again after an earlier start of it.

    Its first run may have died mid-measurement, so the hardware state is
    unknown and the task must not drive it again; ``abort_batch_retry`` stops the
    run instead of recording the chunk as failed.
    """

    abort_batch_retry = True


def _claim_execution_fence(fence_path: str | None) -> None:
    """Atomically mark a hardware task as started; refuse a second start.

    ``O_CREAT | O_EXCL`` makes the claim atomic across the worker processes of
    one host, so a scheduler or runner that replays an already started task
    fails here before the task touches the hardware. ``None`` claims nothing.
    """
    if fence_path is None:
        return
    try:
        descriptor = os.open(fence_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError as err:
        msg = (
            f"Refusing to replay hardware task {Path(fence_path).name}: it already "
            "started, and its earlier run may have left the hardware in an unknown state"
        )
        raise HardwareTaskReplayError(msg) from err
    os.close(descriptor)


@contextmanager
def _execution_fences(count: int) -> Generator[list[str], None, None]:
    """``count`` unclaimed fence paths in a private directory removed afterwards."""
    directory = tempfile.mkdtemp(prefix="qdash-hardware-fence-")
    try:
        yield [str(Path(directory) / f"task-{index}") for index in range(count)]
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def _run_in_task_session(
    worker: WorkerSpec,
    qids: list[str],
    body: Callable[[CalibrationRuntime, Any], _T],
) -> _T:
    """Run ``body(session, logger)`` inside a Prefect task, in a worker session for ``qids``.

    Prefect logging is set up first and flushed last because Dask worker
    processes may otherwise exit before their task logs reach the API.
    """
    ensure_prefect_logging()
    logger = get_run_logger()
    try:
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


def _mux_chunk_task_run_name() -> str:
    """Generate dynamic task name for MUX chunk calibration tasks."""
    from prefect.runtime import task_run

    groups = [group for group in task_run.parameters.get("mux_groups", []) if group]
    if groups:
        return f"mux-chunk-Q{groups[0][0]}-{groups[-1][-1]}-{len(groups)}mux"
    return "mux-chunk-calibration"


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


@task(task_run_name=_mux_task_run_name, log_prints=True)
def calibrate_mux_qubits(
    qids: list[str],
    plan: StepCalls,
    worker: WorkerSpec,
    fence_path: str | None = None,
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
        worker: The owner's ``WorkerSpec``; the calls run in a worker session borrowed from it
        fence_path: Execution fence claimed before any hardware work; see
            ``_claim_execution_fence``. ``None`` claims none.

    Returns:
        Dictionary mapping qid to its ordered call results
    """
    _claim_execution_fence(fence_path)
    return _run_in_task_session(
        worker,
        qids,
        lambda session, logger: execute_mux_qubits_with_session(session, qids, plan, logger),
    )


@task(task_run_name=_mux_chunk_task_run_name, log_prints=True)
def calibrate_mux_chunk(
    mux_groups: list[list[str]],
    plan: StepCalls,
    worker: WorkerSpec,
    fence_path: str | None = None,
) -> TargetResultsMap:
    """Execute a step's calls for a chunk of MUX groups in one worker session (Prefect task).

    One borrowed session serves every qubit of the chunk, so the chunk costs one
    backend connection; see ``execute_mux_chunk_with_session`` for the call order.

    Args:
        mux_groups: The chunk's MUX groups, each a list of qubit IDs
        plan: The step's calls and failure policy
        worker: The owner's ``WorkerSpec``; the calls run in a worker session borrowed from it
        fence_path: Execution fence claimed before any hardware work; see
            ``_claim_execution_fence``. ``None`` claims none.

    Returns:
        Dictionary mapping qid to its ordered call results
    """
    _claim_execution_fence(fence_path)
    qids = [qid for group in mux_groups for qid in group]
    return _run_in_task_session(
        worker,
        qids,
        lambda session, logger: execute_mux_chunk_with_session(session, mux_groups, plan, logger),
    )


# The session is a live object, not a cacheable input.
@task(task_run_name=_mux_task_run_name, log_prints=True, cache_policy=CACHE_POLICY_NO_CACHE)
def calibrate_mux_qubits_in_session(
    session: StepRuntime,
    qids: list[str],
    plan: StepCalls,
) -> TargetResultsMap:
    """Execute a step's calls for one MUX's qubits in ``session``, the owner session.

    The ``sequential`` strategy runs its MUX groups one after another in the
    parent process, so it passes its own session instead of a ``WorkerSpec``.
    """
    return execute_mux_qubits_with_session(session, qids, plan, get_run_logger())


@task(task_run_name=_single_qubit_task_run_name, log_prints=True)
def calibrate_single_qubit(
    qid: str,
    plan: StepCalls,
    worker: WorkerSpec,
) -> tuple[str, TargetCallSummaryDict]:
    """Execute a step's calls for a single qubit (Prefect task).

    For MUX-level tasks, only the representative qubit (local slot 0) executes
    the task. Other qubits in the MUX are skipped for MUX tasks.

    Args:
        qid: Qubit ID
        plan: The step's calls and failure policy
        worker: The owner's ``WorkerSpec``; the calls run in a worker session borrowed from it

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
    worker: WorkerSpec,
) -> tuple[str, TargetCallSummaryDict]:
    """Execute a step's calls for a single coupling pair.

    Args:
        coupling_qid: Coupling ID (e.g., "0-1")
        plan: The step's calls and failure policy
        worker: The owner's ``WorkerSpec``; the calls run in a worker session borrowed from it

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


def _run_mux_parallel_flow(
    mux_groups: list[list[str]],
    plan: StepCalls,
    worker: WorkerSpec,
) -> TargetResultsMap:
    logger = get_run_logger()
    logger.info("Running %s MUX groups in parallel processes", len(mux_groups))
    with _execution_fences(len(mux_groups)) as fences:
        futures = [
            calibrate_mux_qubits.submit(qids=group, plan=plan, worker=worker, fence_path=fence)
            for group, fence in zip(mux_groups, fences, strict=True)
        ]
        return gather_subprocess_results(logger, "qubit", (f.result() for f in futures))


def _run_mux_chunk_parallel_flow(
    mux_chunks: list[list[list[str]]],
    plan: StepCalls,
    worker: WorkerSpec,
) -> TargetResultsMap:
    logger = get_run_logger()
    logger.info(
        "Running %s MUX groups in %s chunks in parallel processes",
        sum(len(chunk) for chunk in mux_chunks),
        len(mux_chunks),
    )
    with _execution_fences(len(mux_chunks)) as fences:
        futures = [
            (
                chunk,
                calibrate_mux_chunk.submit(
                    mux_groups=chunk, plan=plan, worker=worker, fence_path=fence
                ),
            )
            for chunk, fence in zip(mux_chunks, fences, strict=True)
        ]
        return gather_subprocess_results(
            logger,
            "qubit",
            (_chunk_result(logger, chunk, future, plan) for chunk, future in futures),
        )


def _chunk_result(
    logger: Any, chunk: list[list[str]], future: Any, plan: StepCalls
) -> TargetResultsMap:
    """The chunk's results, or every qubit of it failed when its task or process raised.

    A chunk whose Prefect task raises an ordinary error fails only its own
    qubits; the other chunks of the stage keep their results. An error that ends
    the run, that left the hardware state unknown (``abort_batch_retry``), or a
    lost Dask worker (``KilledWorker``, whose measurement may have stopped
    midway) propagates instead and aborts the stage, so no later stage drives
    that hardware.
    """
    try:
        result: TargetResultsMap = future.result()
    except Exception as exc:
        if is_run_ending(exc) or aborts_batch_retry(exc) or is_lost_worker(exc):
            raise
        qids = [qid for group in chunk for qid in group]
        logger.exception("MUX chunk %s failed as a whole; marking its qubits failed", qids)
        return chunk_failure_results(qids, plan, exc)
    return result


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


def run_mux_chunks_parallel(
    mux_chunks: list[list[list[str]]],
    plan: StepCalls,
    worker: WorkerSpec,
) -> TargetResultsMap:
    """Run chunks of MUX groups in parallel, one process and one session per chunk.

    Each chunk borrows one worker session for all of its qubits; chunks do not
    wait for each other, and a chunk that fails as a whole fails only its own
    qubits. The cluster gets one worker per chunk, up to
    ``QDASH_MAX_PARALLEL_WORKERS``.

    Args:
        mux_chunks: The chunks, each a list of MUX groups of qubit IDs
        plan: The step's calls and failure policy
        worker: The owner's ``WorkerSpec`` that every worker session inherits

    Returns:
        Dictionary mapping qid to results (combined from all chunks)
    """
    chunks = [[group for group in chunk if group] for chunk in mux_chunks]
    chunks = [chunk for chunk in chunks if chunk]
    return run_dask_flow(_run_mux_chunk_parallel_flow, len(chunks), chunks, plan, worker)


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
