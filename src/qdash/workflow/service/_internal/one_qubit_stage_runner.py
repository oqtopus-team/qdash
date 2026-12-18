"""Execution helpers for one-qubit schedules within an existing session."""

from __future__ import annotations

from typing import TYPE_CHECKING

from prefect import get_run_logger

from qdash.workflow.service._internal.call_runner import (
    batch_preflight_problems,
    run_batch_calls,
)
from qdash.workflow.service._internal.mux_execution import batch_capable_tasks
from qdash.workflow.service._internal.scheduling_tasks import (
    run_mux_calibrations_parallel,
    run_mux_chunks_parallel,
)

if TYPE_CHECKING:
    from qdash.datamodel.task_call import StepCalls
    from qdash.workflow.engine.scheduler.one_qubit_types import (
        MuxBatchScheduleResult,
        OneQubitScheduleResult,
    )
    from qdash.workflow.service._internal.runtime import ExecutionRuntime
    from qdash.workflow.service._internal.settings import WorkerSpec
    from qdash.workflow.service._internal.types import StageResultsMap


def filter_qids(qids: list[str], allowed_qids: list[str] | None) -> list[str]:
    """``qids`` restricted to ``allowed_qids``, in order; ``None`` allows every qid."""
    if allowed_qids is None:
        return qids
    allowed_set = set(allowed_qids)
    return [qid for qid in qids if qid in allowed_set]


def chunk_mux_groups(mux_groups: list[list[str]], chunk_size: int) -> list[list[list[str]]]:
    """Split MUX groups into consecutive chunks of at most ``chunk_size`` groups.

    Raises:
        ValueError: If ``chunk_size`` is less than 1.
    """
    if chunk_size < 1:
        msg = f"chunk_size must be at least 1, got {chunk_size}"
        raise ValueError(msg)
    return [mux_groups[i : i + chunk_size] for i in range(0, len(mux_groups), chunk_size)]


class OneQubitStageRunner:
    """Run one-qubit schedules without owning the execution lifecycle."""

    def __init__(self, session: ExecutionRuntime) -> None:
        self.session = session

    def collect_mux_group_qids(
        self, schedule: OneQubitScheduleResult, allowed_qids: list[str] | None = None
    ) -> list[str]:
        """Collect qids from the MUX groups of a one-qubit schedule."""
        qids: list[str] = []
        for stage_info in schedule.stages:
            for group in stage_info.parallel_groups:
                qids.extend(filter_qids(group, allowed_qids))
        return list(dict.fromkeys(qids))

    def collect_simultaneous_qids(
        self, schedule: MuxBatchScheduleResult, allowed_qids: list[str] | None = None
    ) -> list[str]:
        """Collect qids from a simultaneous spectroscopy plan."""
        qids: list[str] = []
        for step in schedule.steps:
            qids.extend(filter_qids(step.parallel_qids, allowed_qids))
        return list(dict.fromkeys(qids))

    def preflight_batch(self, plan: StepCalls) -> None:
        """Raise before any hardware work when the batch path cannot run ``plan``."""
        problems = batch_preflight_problems(
            plan,
            self.session.task_parameters,
            batch_capable_tasks(self.session.backend_name),
        )
        if problems:
            raise ValueError(
                "simultaneous_spectroscopy cannot run this step: " + "; ".join(problems)
            )

    def execute_parallel_by_mux_schedule(
        self,
        schedule: OneQubitScheduleResult,
        *,
        plan: StepCalls,
        worker: WorkerSpec,
        allowed_qids: list[str] | None = None,
        mux_chunk_size: int = 1,
    ) -> StageResultsMap:
        """Run a ``parallel_by_mux`` schedule under the current parent execution.

        The MUX groups of a stage run in parallel; stages run one after another
        in schedule order. Results of stages with one box type share the
        ``Box_<type>`` key.

        With ``mux_chunk_size`` above 1, a stage's MUX groups are split into
        chunks of at most that many MUXes in schedule order, and each chunk runs
        in one worker process (see ``execute_mux_chunk_with_session``), so a
        stage starts one process per chunk instead of one per MUX.
        """
        all_results: StageResultsMap = {}
        for stage_info in schedule.stages:
            parallel_groups = [
                filter_qids(group, allowed_qids) for group in stage_info.parallel_groups
            ]
            parallel_groups = [group for group in parallel_groups if group]
            if not parallel_groups:
                continue
            if mux_chunk_size > 1:
                mux_results = run_mux_chunks_parallel(
                    mux_chunks=chunk_mux_groups(parallel_groups, mux_chunk_size),
                    plan=plan,
                    worker=worker,
                )
            else:
                mux_results = run_mux_calibrations_parallel(
                    mux_groups=parallel_groups,
                    plan=plan,
                    worker=worker,
                )
            all_results.setdefault(f"Box_{stage_info.box_type}", {}).update(mux_results)
        return all_results

    def execute_simultaneous_spectroscopy_schedule(
        self,
        schedule: MuxBatchScheduleResult,
        *,
        plan: StepCalls,
        allowed_qids: list[str] | None = None,
    ) -> StageResultsMap:
        """Run simultaneous spectroscopy batches in this runner's session.

        Every call runs once per schedule step over that step's qubits, so each
        call is a barrier for its batch; schedule steps run one after another.
        """
        logger = get_run_logger()
        all_results: StageResultsMap = {}
        for step in schedule.steps:
            step_qids = filter_qids(step.parallel_qids, allowed_qids)
            if not step_qids:
                continue
            logger.info(
                "Running simultaneous spectroscopy step %s with %s qids",
                step.step_index,
                len(step_qids),
            )
            all_results[f"step_{step.step_index}"] = run_batch_calls(
                self.session, step_qids, plan, logger
            )
        return all_results
