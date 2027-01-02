"""The Prefect task and parallel runner of ``parallel_batch``.

These are internal implementation details and should not be imported directly.

:func:`run_mux_chunks_parallel` runs chunks of MUX groups in parallel, each as one
``calibrate_mux_chunk`` task in a process of its own (see
:mod:`qdash.workflow.execution.dask_cluster`). It takes the step's normalized calls as one
``StepCalls`` plan and returns, per target, the ordered call results of :mod:`.call_results`;
MUX-level task handling lives in :mod:`.mux_execution`.
"""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

from prefect import get_run_logger, task

# Runtime imports: Prefect resolves the annotations of the flows defined here.
from qdash.datamodel.task_call import StepCalls  # noqa: TC001
from qdash.workflow.execution import execution_fence
from qdash.workflow.execution.barriers.mux_execution import execute_mux_chunk_with_session
from qdash.workflow.execution.barriers.step_runtime import WorkerSessionOpener  # noqa: TC001
from qdash.workflow.execution.call_results import chunk_failure_results
from qdash.workflow.execution.call_types import TargetResultsMap  # noqa: TC001
from qdash.workflow.execution.dask_cluster import (
    ensure_prefect_logging,
    flush_prefect_logs,
    gather_subprocess_results,
    run_dask_flow,
)
from qdash.workflow.execution.settings import WorkerSpec  # noqa: TC001
from qdash.workflow.execution.task.errors import aborts_batch_retry, is_lost_worker, is_run_ending

if TYPE_CHECKING:
    from collections.abc import Callable, Generator

_T = TypeVar("_T")

# One class for every runner's fences, still importable from here as before.
HardwareTaskReplayError = execution_fence.HardwareTaskReplayError


def _claim_execution_fence(fence_path: str | None) -> None:
    """Atomically mark a hardware task as started; refuse a second start.

    ``O_CREAT | O_EXCL`` makes the claim atomic across the worker processes of
    one host, so a scheduler or runner that replays an already started task
    fails here before the task touches the hardware. ``None`` claims nothing.
    """
    if fence_path is not None:
        execution_fence.claim_execution_fence(fence_path)


@contextmanager
def _execution_fences(count: int) -> Generator[list[str], None, None]:
    """``count`` unclaimed fence paths in a private directory removed afterwards."""
    with execution_fence.execution_fence_dir() as directory:
        yield [str(Path(directory) / f"task-{index}") for index in range(count)]


def _run_in_task_session(
    worker: WorkerSpec,
    qids: list[str],
    body: Callable[[Any, Any], _T],
    open_session: WorkerSessionOpener,
) -> _T:
    """Run ``body(session, logger)`` inside a Prefect task, in a worker session for ``qids``.

    Prefect logging is set up first and flushed last because Dask worker
    processes may otherwise exit before their task logs reach the API.
    """
    ensure_prefect_logging()
    logger = get_run_logger()
    try:
        with open_session(worker, qids) as session:
            return body(session, logger)
    finally:
        flush_prefect_logs()


def _mux_chunk_task_run_name() -> str:
    """Generate dynamic task name for MUX chunk calibration tasks."""
    from prefect.runtime import task_run

    groups = [group for group in task_run.parameters.get("mux_groups", []) if group]
    if groups:
        return f"mux-chunk-Q{groups[0][0]}-{groups[-1][-1]}-{len(groups)}mux"
    return "mux-chunk-calibration"


@task(task_run_name=_mux_chunk_task_run_name, log_prints=True)
def calibrate_mux_chunk(
    mux_groups: list[list[str]],
    plan: StepCalls,
    worker: WorkerSpec,
    open_session: WorkerSessionOpener,
    fence_path: str | None = None,
) -> TargetResultsMap:
    """Execute a step's calls for a chunk of MUX groups in one worker session (Prefect task).

    One borrowed session serves every qubit of the chunk, so the chunk costs one
    backend connection; see ``execute_mux_chunk_with_session`` for the call order.

    Args:
        mux_groups: The chunk's MUX groups, each a list of qubit IDs
        plan: The step's calls and failure policy
        worker: The owner's ``WorkerSpec``; the calls run in a worker session borrowed from it
        open_session: How the worker process borrows that session (the owner's
            ``StepRuntime.worker_session_opener``)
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
        open_session,
    )


# The session is a live object, not a cacheable input.
def _run_mux_chunk_parallel_flow(
    mux_chunks: list[list[list[str]]],
    plan: StepCalls,
    worker: WorkerSpec,
    open_session: WorkerSessionOpener,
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
                    mux_groups=chunk,
                    plan=plan,
                    worker=worker,
                    fence_path=fence,
                    open_session=open_session,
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


def run_mux_chunks_parallel(
    mux_chunks: list[list[list[str]]],
    plan: StepCalls,
    worker: WorkerSpec,
    open_session: WorkerSessionOpener,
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
        open_session: How each worker process borrows its session from the owner

    Returns:
        Dictionary mapping qid to results (combined from all chunks)
    """
    chunks = [[group for group in chunk if group] for chunk in mux_chunks]
    chunks = [chunk for chunk in chunks if chunk]
    return run_dask_flow(
        _run_mux_chunk_parallel_flow, len(chunks), chunks, plan, worker, open_session
    )
