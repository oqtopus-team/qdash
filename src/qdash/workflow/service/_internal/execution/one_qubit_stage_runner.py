"""Execution helpers for one-qubit schedules within an existing session."""

from __future__ import annotations

from typing import TYPE_CHECKING

from prefect import get_run_logger

from qdash.workflow.service._internal.execution.call_runner import run_batch_calls
from qdash.workflow.service._internal.execution.failure_reports import compact_stage_failure_reports
from qdash.workflow.service._internal.execution.mux_execution import (
    batch_capable_tasks,
    check_simultaneous_spectroscopy_plan,
)
from qdash.workflow.service._internal.execution.parallel_tasks import (
    run_mux_calibrations_parallel,
    run_mux_chunks_parallel,
)
from qdash.workflow.service._internal.memory_logging import (
    log_memory_usage,
    optional_run_logger,
)

if TYPE_CHECKING:
    from qdash.datamodel.task_call import StepCalls
    from qdash.workflow.engine.scheduler.one_qubit_types import (
        MuxBatchScheduleResult,
        OneQubitScheduleResult,
        ParallelBatchScheduleResult,
    )
    from qdash.workflow.service._internal.runtime_protocol import StepRuntime
    from qdash.workflow.service._internal.settings import WorkerSpec
    from qdash.workflow.service._internal.types import StageResultsMap


__all__ = ["OneQubitStageRunner", "batch_capable_tasks", "filter_qids"]


def filter_qids(qids: list[str], allowed_qids: list[str] | None) -> list[str]:
    """``qids`` restricted to ``allowed_qids``, in order; ``None`` allows every qid."""
    if allowed_qids is None:
        return qids
    allowed_set = set(allowed_qids)
    return [qid for qid in qids if qid in allowed_set]


class OneQubitStageRunner:
    """Run one-qubit schedules without owning the execution lifecycle."""

    def __init__(self, session: StepRuntime) -> None:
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
        """Raise before any hardware work when ``simultaneous_spectroscopy`` cannot run ``plan``.

        Steps run the same check in their pipeline preflight; this repeats it for
        callers that reach the strategy directly.
        """
        check_simultaneous_spectroscopy_plan(self.session, plan)

    def execute_parallel_by_mux_schedule(
        self,
        schedule: OneQubitScheduleResult,
        *,
        plan: StepCalls,
        worker: WorkerSpec,
        allowed_qids: list[str] | None = None,
    ) -> StageResultsMap:
        """Run a ``parallel_by_mux`` schedule under the current parent execution.

        The MUX groups of a stage run in parallel; stages run one after another
        in schedule order. Results of stages with one box type share the
        ``Box_<type>`` key.
        """
        logger = optional_run_logger()
        all_results: StageResultsMap = {}
        for index, stage_info in enumerate(schedule.stages, 1):
            parallel_groups = [
                filter_qids(group, allowed_qids) for group in stage_info.parallel_groups
            ]
            parallel_groups = [group for group in parallel_groups if group]
            if not parallel_groups:
                continue
            context = {
                "mode": "parallel_by_mux",
                "stage": f"{index}/{len(schedule.stages)}",
                "box_type": stage_info.box_type,
                "groups": len(parallel_groups),
            }
            log_memory_usage(logger, "stage_start", **context)
            mux_results = run_mux_calibrations_parallel(
                mux_groups=parallel_groups,
                plan=plan,
                worker=worker,
            )
            log_memory_usage(logger, "stage_end", **context)
            all_results.setdefault(f"Box_{stage_info.box_type}", {}).update(mux_results)
        return all_results

    def execute_parallel_batch_schedule(
        self,
        schedule: ParallelBatchScheduleResult,
        *,
        plan: StepCalls,
        worker: WorkerSpec,
    ) -> StageResultsMap:
        """Run a ``parallel_batch`` schedule under the current parent execution.

        Stages run one after another; the chunks of a stage run in parallel,
        one worker process and session each (see ``execute_mux_chunk_with_session``).
        A chunk whose task raises an ordinary error fails only its own qubits; a
        lost worker process or an error that left the hardware state unknown
        aborts the stage (see ``_chunk_result``). Results of
        stages with one box type share the ``Box_<type>`` key, and repeated failure
        text is referenced within one byte budget (see ``compact_stage_failure_reports``).
        """
        logger = get_run_logger()
        all_results: StageResultsMap = {}
        for index, stage in enumerate(schedule.stages, 1):
            chunks = [chunk for chunk in stage.chunks if chunk.parallel_groups]
            if not chunks:
                continue
            logger.info(
                "parallel_batch stage %s/%s (%s): %s chunks on up to %s workers",
                index,
                len(schedule.stages),
                stage.box_type,
                len(chunks),
                schedule.max_workers,
            )
            for chunk_index, chunk in enumerate(chunks, 1):
                logger.info(
                    "  chunk %s: MUXes %s, boxes %s",
                    chunk_index,
                    chunk.mux_ids,
                    chunk.boxes,
                )
            context = {
                "mode": "parallel_batch",
                "stage": f"{index}/{len(schedule.stages)}",
                "box_type": stage.box_type,
                "chunks": len(chunks),
            }
            log_memory_usage(logger, "stage_start", **context)
            stage_results = run_mux_chunks_parallel(
                mux_chunks=[chunk.parallel_groups for chunk in chunks],
                plan=plan,
                worker=worker,
            )
            log_memory_usage(logger, "stage_end", **context)
            all_results.setdefault(f"Box_{stage.box_type}", {}).update(stage_results)
        # Chunks compact their own reports; one budget bounds the whole step result.
        return compact_stage_failure_reports(all_results)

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
