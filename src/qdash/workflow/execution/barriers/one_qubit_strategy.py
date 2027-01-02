"""Calibration strategies of the one-qubit steps the step runtime runs as barriers.

The scheduler (:mod:`qdash.workflow.planning`, :mod:`qdash.workflow.execution`) runs every
one-qubit step but those in a hardware mode (``HARDWARE_BATCH_MODES``: ``parallel_batch``,
``simultaneous_spectroscopy``). Those batch the hardware themselves, and each mode maps to one
strategy here. :mod:`qdash.datamodel.one_qubit_execution_mode` defines the modes.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from prefect import get_run_logger
from typing_extensions import override

from qdash.workflow.execution.barriers.call_runner import run_batch_calls
from qdash.workflow.execution.barriers.mux_execution import (
    check_parallel_batch_plan,
    check_simultaneous_spectroscopy_plan,
)
from qdash.workflow.execution.barriers.one_qubit_layout import OneQubitScheduler
from qdash.workflow.execution.barriers.parallel_tasks import run_mux_chunks_parallel
from qdash.workflow.execution.dask_cluster import resolve_max_parallel_workers
from qdash.workflow.execution.failure_reports import compact_stage_failure_reports
from qdash.workflow.execution.memory_logging import log_memory_usage

if TYPE_CHECKING:
    from qdash.datamodel.one_qubit_execution_mode import OneQubitExecutionMode
    from qdash.datamodel.task_call import StepCalls
    from qdash.workflow.execution.barriers.one_qubit_layout.types import (
        MuxBatchScheduleResult,
        ParallelBatchScheduleResult,
    )
    from qdash.workflow.execution.barriers.step_runtime import StepRuntime
    from qdash.workflow.execution.call_types import StageResultsMap
    from qdash.workflow.execution.settings import WorkerSpec


@dataclass
class OneQubitConfig:
    """Configuration for 1-qubit calibration.

    ``plan`` holds the step's normalized calls, its step_id and failure policy.
    The strategy decides only where and when targets run; every target runs the
    plan's calls in order.
    """

    mux_ids: list[int]
    exclude_qids: list[str]
    plan: StepCalls
    qids: list[str] | None = None  # Explicit qubit IDs (overrides mux_ids if set)
    simultaneous_spectroscopy_schedule_mode: str = "local_index"
    # Standalone (non-multiplexed) qubits to calibrate besides the MUX members.
    # They run after the MUX stages, one at a time.
    standalone_qids: list[str] = field(default_factory=list)
    # parallel_batch only: the most worker processes; None uses QDASH_MAX_PARALLEL_WORKERS.
    max_parallel_workers: int | None = None

    def __post_init__(self) -> None:
        if self.max_parallel_workers is not None and (
            isinstance(self.max_parallel_workers, bool)
            or not isinstance(self.max_parallel_workers, int)
            or self.max_parallel_workers < 1
        ):
            msg = (
                "max_parallel_workers must be an integer of at least 1, "
                f"got {self.max_parallel_workers!r}"
            )
            raise ValueError(msg)

    @property
    def tasks(self) -> list[str]:
        """Task names in call order, with repeats."""
        return self.plan.task_names()


class OneQubitStrategy(ABC):
    """Abstract base class for 1-qubit calibration strategies."""

    @abstractmethod
    def execute(
        self,
        session: StepRuntime,
        config: OneQubitConfig,
    ) -> StageResultsMap:
        """Execute the 1-qubit calibration strategy.

        Args:
            session: Step runtime with username, chip_id, etc.
            config: Configuration for the calibration

        Returns:
            Target results by stage key
        """
        ...

    def _scheduler(self, session: StepRuntime) -> OneQubitScheduler:
        """One-qubit scheduler on the chip wiring and the session's pinned MUX mapping."""
        return OneQubitScheduler(
            chip_id=session.chip_id,
            mux_mapping=session.mux_mapping,
            backend_name=session.backend_name,
        )


def resolve_parallel_batch_workers(max_parallel_workers: int | None, logger: Any) -> int:
    """The worker count ``parallel_batch`` packs its chunks for.

    ``None`` uses ``QDASH_MAX_PARALLEL_WORKERS``. A larger requested value is
    capped by it, because the server sizes that limit to its memory.
    """
    server_cap = resolve_max_parallel_workers()
    if max_parallel_workers is None:
        return server_cap
    if max_parallel_workers > server_cap:
        logger.warning(
            "max_parallel_workers=%s exceeds QDASH_MAX_PARALLEL_WORKERS=%s; using %s",
            max_parallel_workers,
            server_cap,
            server_cap,
        )
        return server_cap
    return max_parallel_workers


class OneQubitParallelBatchStrategy(OneQubitStrategy):
    """``parallel_batch``: box-atomic MUX chunks, each call batched over a chunk.

    Every call's task must provide a ``batch_runner``; the plan is checked before
    any hardware work and never falls back to single-target runs. The scheduler
    splits MUXes into port-level stages, groups the MUXes of a stage that share
    a box into blocks, and packs the blocks into at most
    ``max_parallel_workers`` chunks. Each chunk runs in its own worker process
    and runs each call once: a MUX-level task over its MUX representatives, a
    qubit-level task over the running qubits of every MUX.

    Faults stay local: a chunk whose process fails fails only its own qubits,
    and a batch that raises over several MUXes retries each MUX on its own, so
    only the broken MUX fails.

    Execution pattern (9 MUXes on 7 boxes, 3 workers)::

        Stage 0: [MUX 6, 9, 10] | [MUX 8, 16, 22] | [MUX 15, 21, 27]   (3 processes)
    """

    @override
    def execute(
        self,
        session: StepRuntime,
        config: OneQubitConfig,
    ) -> StageResultsMap:
        """Check the plan, pack the chunks, and run each stage's chunks in parallel."""
        logger = get_run_logger()
        check_parallel_batch_plan(session, config.plan)
        workers = resolve_parallel_batch_workers(config.max_parallel_workers, logger)
        schedule = self._scheduler(session).generate_parallel_batch_from_mux(
            mux_ids=config.mux_ids,
            max_workers=workers,
            exclude_qids=config.exclude_qids,
            standalone_qids=config.standalone_qids,
            allowed_qids=config.qids,
        )
        if not schedule.stages:
            return {}
        logger.info(
            "parallel_batch schedule: %s stages, %s chunks, %s workers",
            len(schedule.stages),
            sum(len(stage.chunks) for stage in schedule.stages),
            workers,
        )
        all_results = OneQubitStageRunner(session).execute_parallel_batch_schedule(
            schedule, plan=config.plan, worker=session.worker_spec()
        )
        session.record_stage_result("1q_parallel_batch", all_results)
        return all_results


class OneQubitSimultaneousSpectroscopyStrategy(OneQubitStrategy):
    """Experimental 4-step local-index strategy for simultaneous spectroscopy."""

    @override
    def execute(
        self,
        session: StepRuntime,
        config: OneQubitConfig,
    ) -> StageResultsMap:
        """Execute local-index spectroscopy steps as hardware-aware batches."""
        scheduler = self._scheduler(session)
        schedule = scheduler.generate_simultaneous_spectroscopy_batches_from_mux(
            mux_ids=config.mux_ids,
            exclude_qids=config.exclude_qids,
            mode=config.simultaneous_spectroscopy_schedule_mode,
            standalone_qids=config.standalone_qids,
        )

        runner = OneQubitStageRunner(session)
        all_qids = runner.collect_simultaneous_qids(schedule, config.qids)
        if not all_qids:
            return {}

        # Reject what the batch path cannot run before any batch measures.
        runner.preflight_batch(config.plan)
        all_results = runner.execute_simultaneous_spectroscopy_schedule(
            schedule,
            plan=config.plan,
            allowed_qids=config.qids,
        )

        session.record_stage_result("experimental_simultaneous_spectroscopy", all_results)
        return all_results


ONE_QUBIT_STRATEGIES: dict[OneQubitExecutionMode, type[OneQubitStrategy]] = {
    "simultaneous_spectroscopy": OneQubitSimultaneousSpectroscopyStrategy,
    "parallel_batch": OneQubitParallelBatchStrategy,
}


def get_one_qubit_strategy(execution_mode: str) -> OneQubitStrategy:
    """The strategy of a hardware execution mode.

    Raises:
        ValueError: ``execution_mode`` is not ``parallel_batch`` or
            ``simultaneous_spectroscopy``.
    """
    for mode, strategy in ONE_QUBIT_STRATEGIES.items():
        if mode == execution_mode:
            return strategy()
    valid = ", ".join(ONE_QUBIT_STRATEGIES)
    msg = f"execution_mode {execution_mode!r} has no barrier strategy. Valid modes: {valid}"
    raise ValueError(msg)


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

        Steps run the same check in their own preflight; this repeats it for
        callers that reach the strategy directly.
        """
        check_simultaneous_spectroscopy_plan(self.session, plan)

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
                open_session=self.session.worker_session_opener,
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
