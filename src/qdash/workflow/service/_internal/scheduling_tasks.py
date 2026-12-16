"""Internal Prefect tasks for calibration workflows.

This module consolidates common Prefect tasks used across calibration strategies.
These are internal implementation details and should not be imported directly.

Tasks:
    calibrate_mux_qubits: Execute tasks for qubits in a single MUX sequentially
    calibrate_single_qubit: Execute tasks for a single qubit
    execute_coupling_pair: Execute tasks for a single coupling pair
    calibrate_qubit_batch: Execute batch-capable tasks for qubits in one session

Multiprocess Parallel Execution (using Dask):
    For parallel execution with isolated sessions, use the multiprocess versions:
    - run_mux_calibrations_parallel: Run multiple MUX groups in parallel processes
    - run_qubit_calibrations_parallel: Run multiple qubits in parallel processes
    - run_coupling_calibrations_parallel: Run multiple coupling pairs in parallel processes
    - run_qubit_batch_calibration_isolated: Run one qubit batch in an isolated process

    These use DaskTaskRunner with processes=True to spawn separate Python processes,
    each with its own memory space. This avoids qubex's global state issues
    (boxpool, device_controller) without requiring locks.

Every runner takes the step's normalized calls as one ``StepCalls`` plan and
returns, per target, the ordered call results built by ``call_runner``.
"""

from __future__ import annotations

import logging
import os
from importlib import import_module
from typing import TYPE_CHECKING, Any, TypeVar

from prefect import flow, get_run_logger, task

from qdash.common.mux_mapping import canonical_qid

# Runtime imports: Prefect resolves the annotations of the flows defined here.
from qdash.datamodel.task_call import StepCalls, TaskCall  # noqa: TC001
from qdash.workflow.service._internal.call_runner import (
    requests_multiplexed_qubits,
    run_batch_calls,
    run_multiplexed_mux_calls,
    run_target_calls,
)
from qdash.workflow.service._internal.runtime import borrowed_session
from qdash.workflow.service._internal.settings import WorkerSpec  # noqa: TC001
from qdash.workflow.service._internal.types import (  # noqa: TC001
    TargetCallSummaryDict,
    TargetResultsMap,
)

# DaskTaskRunner is optional - only needed for multiprocess parallel execution
DaskTaskRunner: Any
try:
    prefect_dask: Any = import_module("prefect_dask")
    DaskTaskRunner = prefect_dask.DaskTaskRunner

    _DASK_AVAILABLE = True
except ImportError:
    _DASK_AVAILABLE = False
    DaskTaskRunner = None
except Exception as exc:
    # psutil can observe a stale container PID while Dask determines CPU
    # affinity during import. Treat that environment race like an unavailable
    # optional runner, while allowing unrelated import failures to surface.
    if type(exc).__name__ != "NoSuchProcess":
        raise
    _DASK_AVAILABLE = False
    DaskTaskRunner = None

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping

    from qdash.common.mux_mapping import MuxMapping
    from qdash.workflow.service._internal.runtime import ExecutionRuntime

_T = TypeVar("_T")


def _ensure_prefect_logging() -> None:
    """Ensure Prefect logging is configured in Dask worker processes.

    When using DaskTaskRunner with processes=True or remote clusters,
    the APILogHandler is not automatically attached to loggers in worker
    processes. This function manually sets up logging so that task logs
    appear in the Prefect UI.

    See: https://github.com/PrefectHQ/prefect/issues/18067
    """
    try:
        from prefect.logging.configuration import setup_logging
        from prefect.logging.handlers import APILogHandler

        setup_logging()

        # Dask worker processes may miss the APILogHandler; attach it manually.
        task_logger = logging.getLogger("prefect.task_runs")
        has_api_handler = any(isinstance(h, APILogHandler) for h in task_logger.handlers)

        if not has_api_handler:
            task_logger.addHandler(APILogHandler())
            prefect_logger = logging.getLogger("prefect")
            if not any(isinstance(h, APILogHandler) for h in prefect_logger.handlers):
                prefect_logger.addHandler(APILogHandler())

    except Exception:  # noqa: S110
        # Logging is best-effort; never fail a calibration because of it.
        pass


def _flush_prefect_logs() -> None:
    """Flush all Prefect log handlers to ensure logs are sent to the API.

    This is critical for Dask worker processes where logs might not be
    flushed before the process exits. Must be called before task completion.

    See: https://github.com/PrefectHQ/prefect/issues/18067
    """
    try:
        from prefect.logging.handlers import APILogHandler

        for handler in logging.root.handlers:
            if isinstance(handler, APILogHandler):
                handler.flush()

        for name in ["prefect", "prefect.task_runs", "prefect.flow_runs"]:
            logger = logging.getLogger(name)
            for handler in logger.handlers:
                if isinstance(handler, APILogHandler):
                    handler.flush()
    except Exception:  # noqa: S110
        # Flushing is best-effort, like the handler setup above.
        pass


def _is_mux_representative(qid: str, mux_mapping: MuxMapping | None = None) -> bool:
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


def _should_skip_task_for_qid(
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
        if not _is_mux_representative(qid, mapping):
            return True
    return False


def _mux_skip(session: ExecutionRuntime) -> Callable[[TaskCall, str], bool]:
    """A ``skip_call`` that skips MUX tasks on non-representative qubits.

    The session's MUX mapping decides the representative; a MUX task on a
    standalone qubit raises, and the caller records that call as failed.
    """
    backend_name = session.backend_name

    def skip(call: TaskCall, qid: str) -> bool:
        return _should_skip_task_for_qid(call.name, qid, backend_name, session)

    return skip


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
    _ensure_prefect_logging()
    logger = get_run_logger()
    try:
        if worker is None:
            return body(_get_session(), logger)
        with borrowed_session(worker, qids) as session:
            return body(session, logger)
    finally:
        _flush_prefect_logs()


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
            return _is_mux_representative(qid, mapping)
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


def _execute_mux_qubits_with_session(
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
    skip = _mux_skip(session)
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


def _execute_single_qubit_with_session(
    session: ExecutionRuntime,
    qid: str,
    plan: StepCalls,
    logger: Any,
) -> TargetCallSummaryDict:
    """Run the step's calls for a single qubit using the provided session."""
    return run_target_calls(session, qid, plan, logger, skip_call=_mux_skip(session))


def _execute_coupling_pair_with_session(
    session: ExecutionRuntime,
    coupling_qid: str,
    plan: StepCalls,
    logger: Any,
) -> TargetCallSummaryDict:
    """Run the step's calls for a coupling pair using the provided session."""
    return run_target_calls(session, coupling_qid, plan, logger)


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
        lambda session, logger: _execute_mux_qubits_with_session(session, qids, plan, logger),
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
        lambda session, logger: _execute_single_qubit_with_session(session, qid, plan, logger),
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
        lambda session, logger: _execute_coupling_pair_with_session(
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


MAX_PARALLEL_WORKERS_ENV = "QDASH_MAX_PARALLEL_WORKERS"
_DEFAULT_DASK_WORKERS = 16


def _resolve_max_parallel_workers() -> int:
    """Return the per-step Dask worker cap from ``QDASH_MAX_PARALLEL_WORKERS``.

    An unset or empty variable selects the default of 16 workers.

    Raises:
        ValueError: If the variable is not a base-10 integer of at least 1.
    """
    raw = os.environ.get(MAX_PARALLEL_WORKERS_ENV)
    if raw is None or raw == "":
        return _DEFAULT_DASK_WORKERS
    text = raw.strip()
    value = int(text) if text.isascii() and text.isdecimal() else 0
    if value < 1:
        msg = f"{MAX_PARALLEL_WORKERS_ENV} must be an integer of at least 1, got {raw!r}"
        raise ValueError(msg)
    return value


def _get_dask_task_runner(n_workers: int | None = None) -> Any:
    """Get DaskTaskRunner configured for multiprocess execution.

    Args:
        n_workers: Number of Dask workers (parallel processes). ``None`` uses
            ``QDASH_MAX_PARALLEL_WORKERS`` (default 16).

    Raises:
        ImportError: If prefect-dask is not installed
        ValueError: If ``QDASH_MAX_PARALLEL_WORKERS`` is invalid
    """
    if n_workers is None:
        n_workers = _resolve_max_parallel_workers()
    if not _DASK_AVAILABLE:
        msg = (
            "prefect-dask is required for multiprocess parallel execution. "
            "Install with: pip install prefect-dask"
        )
        raise ImportError(msg)
    return DaskTaskRunner(
        cluster_kwargs={"n_workers": n_workers, "threads_per_worker": 1, "processes": True}
    )


def _run_dask_flow(
    flow_fn: Callable[..., TargetResultsMap], task_count: int, *args: Any
) -> TargetResultsMap:
    """Run ``flow_fn`` as a Prefect flow on a multiprocess Dask task runner.

    The cluster gets ``min(task_count, QDASH_MAX_PARALLEL_WORKERS)`` workers, so
    a step never starts processes it has no task for. With no tasks the flow
    does not run and no cluster starts.

    The runner is built at call time so importing this module does not need
    prefect-dask. Prefect names the flow after ``flow_fn``.
    """
    if task_count < 1:
        return {}
    n_workers = min(task_count, _resolve_max_parallel_workers())
    return flow(task_runner=_get_dask_task_runner(n_workers))(flow_fn)(*args)


def _log_subprocess_failures(logger: Any, kind: str, results: TargetResultsMap) -> None:
    """Log error details from subprocesses, whose own logs do not propagate."""
    for target, target_result in results.items():
        if target_result.get("status") == "failed" and "error_details" in target_result:
            logger.error(
                "[From subprocess] Failed to calibrate %s %s:\n%s",
                kind,
                target,
                target_result["error_details"],
            )


def _gather_subprocess_results(
    logger: Any, kind: str, results: Iterable[TargetResultsMap]
) -> TargetResultsMap:
    """Merge per-process results, logging each failure the subprocess reported."""
    merged: TargetResultsMap = {}
    for result in results:
        _log_subprocess_failures(logger, kind, result)
        merged.update(result)
    return merged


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
    return _gather_subprocess_results(logger, "qubit", (f.result() for f in futures))


def _run_qubit_parallel_flow(
    qids: list[str],
    plan: StepCalls,
    worker: WorkerSpec,
) -> TargetResultsMap:
    logger = get_run_logger()
    logger.info("Running %s qubits in parallel processes", len(qids))
    futures = [calibrate_single_qubit.submit(qid=qid, plan=plan, worker=worker) for qid in qids]
    return _gather_subprocess_results(logger, "qubit", (dict([f.result()]) for f in futures))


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
    return _gather_subprocess_results(logger, "coupling", (dict([f.result()]) for f in futures))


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
    return _run_dask_flow(_run_qubit_batch_flow, 1 if qids else 0, qids, plan, worker)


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
    return _run_dask_flow(_run_mux_parallel_flow, len(mux_groups), mux_groups, plan, worker)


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
    return _run_dask_flow(_run_qubit_parallel_flow, len(qids), qids, plan, worker)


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
    return _run_dask_flow(
        _run_coupling_parallel_flow, len(coupling_qids), coupling_qids, plan, worker
    )
