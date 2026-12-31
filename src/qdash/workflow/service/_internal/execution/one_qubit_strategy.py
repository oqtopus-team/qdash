"""Calibration strategies of the one-qubit steps the step runtime runs as barriers.

The scheduler (:mod:`qdash.workflow.planning`, :mod:`qdash.workflow.execution`) runs
most one-qubit steps itself. Two kinds stay with the step runtime and run here: a
``BringUp`` step with a MUX-level task, in any of its execution modes (the scheduler does
not fan a MUX-level result out to the members yet), and a ``OneQubit`` or ``BringUp`` step
in a hardware mode (``parallel_batch``, ``simultaneous_spectroscopy``), which batches the
hardware itself.

Each one-qubit execution mode maps to one strategy here. The mode names and the
difference between rounds and MUX parallelism are defined in
:mod:`qdash.datamodel.one_qubit_execution_mode`. Every strategy keeps
the scheduler's hardware stage constraints; the strategies differ only in how
targets wait for each other, and every target runs the step's full call list.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from prefect import get_run_logger
from typing_extensions import override

from qdash.datamodel.one_qubit_execution_mode import (
    OneQubitExecutionMode,
    validate_one_qubit_execution_mode,
)
from qdash.workflow.execution import OneQubitScheduler
from qdash.workflow.service._internal.execution.dask_runner import resolve_max_parallel_workers
from qdash.workflow.service._internal.execution.mux_execution import check_parallel_batch_plan
from qdash.workflow.service._internal.execution.one_qubit_stage_runner import (
    OneQubitStageRunner,
    filter_qids,
)
from qdash.workflow.service._internal.execution.parallel_tasks import (
    calibrate_mux_qubits_in_session,
    run_qubit_calibrations_parallel,
)

if TYPE_CHECKING:
    from qdash.datamodel.task_call import StepCalls
    from qdash.workflow.service._internal.runtime_protocol import StepRuntime
    from qdash.workflow.service._internal.types import StageResultsMap, TargetResultsMap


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


class OneQubitParallelByMuxStrategy(OneQubitStrategy):
    """``parallel_by_mux``: MUXes in parallel, the qubits of each MUX in turn.

    Runs the scheduler's stages (waves of MUXes that share no physical module)
    in order, and the MUX groups of a stage in parallel with qubits within each
    group running sequentially. MUXes do not wait for each other between
    qubits: with MUX0 = {Q0, Q1} and MUX1 = {Q4, Q5}, Q1 may start as soon as
    Q0 finishes while Q4 is still running (illustrative; the scheduler decides
    grouping and order).

    Execution pattern:
        Stage 0 (e.g. Box_MIXED):
            [MUX0 qubits] parallel with [MUX5 qubits] parallel with ...
        Stage 1 (e.g. Box_MIXED):
            [MUX1 qubits] parallel with [MUX4 qubits] parallel with ...
    """

    @override
    def execute(
        self,
        session: StepRuntime,
        config: OneQubitConfig,
    ) -> StageResultsMap:
        """Run the MUX groups of each stage in parallel, stages one after another."""
        scheduler = self._scheduler(session)
        schedule = scheduler.generate_from_mux(
            mux_ids=config.mux_ids,
            exclude_qids=config.exclude_qids,
            standalone_qids=config.standalone_qids,
        )

        runner = OneQubitStageRunner(session)
        # No worker lease or stage record when filtering leaves no qubit to run.
        if not runner.collect_mux_group_qids(schedule, config.qids):
            return {}

        # Workers borrow the Execution owned by the calibration step.
        all_results = runner.execute_parallel_by_mux_schedule(
            schedule,
            plan=config.plan,
            worker=session.worker_spec(),
            allowed_qids=config.qids,
        )

        # Record all box results within the current step Execution
        session.record_stage_result("1q_parallel_by_mux", all_results)

        return all_results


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


class OneQubitParallelByRoundStrategy(OneQubitStrategy):
    """``parallel_by_round``: rounds of qubits from different MUXes.

    The scheduler selects rounds (``OneQubitRoundScheduleResult.rounds``).
    A round is a set of qubits from different MUXes; each qubit of the round
    runs the step's full call list, and the next round starts only after every
    qubit of the round has finished. A round is not a per-task barrier and does
    not synchronize pulse timing. The order within a MUX follows the
    checkerboard ordering strategy.

    With MUX0 = {Q0, Q1} and MUX1 = {Q4, Q5}, Q0 and Q4 both finish before Q1
    and Q5 start (illustrative; the scheduler decides the rounds).

    Execution pattern:
        Round 1: [Q0, Q8, Q16, ...] all in parallel (different MUXes, same position)
        Round 2: [Q1, Q9, Q17, ...] all in parallel
        ...
    """

    @override
    def execute(
        self,
        session: StepRuntime,
        config: OneQubitConfig,
    ) -> StageResultsMap:
        """Execute the rounds one after another, the qubits of a round in parallel."""
        logger = get_run_logger()

        scheduler = self._scheduler(session)
        schedule = scheduler.generate_rounds_from_mux(
            mux_ids=config.mux_ids,
            exclude_qids=config.exclude_qids,
            use_checkerboard=True,
            standalone_qids=config.standalone_qids,
        )

        logger.info("parallel_by_round schedule: %s rounds", schedule.total_rounds)

        rounds = [
            (round_.box_type, filtered_qids)
            for round_ in schedule.rounds
            if (filtered_qids := filter_qids(round_.parallel_qids, config.qids))
        ]
        if not rounds:
            return {}

        # Workers borrow the Execution owned by the calibration step.
        worker = session.worker_spec()

        all_results: StageResultsMap = {}
        for box_type, qids in rounds:
            round_results = run_qubit_calibrations_parallel(
                qids=qids,
                plan=config.plan,
                worker=worker,
            )
            # Rounds of one box type share its stage key.
            all_results.setdefault(f"Box_{box_type}", {}).update(round_results)

        # Record all rounds within the current step Execution
        session.record_stage_result("1q_parallel_by_round", all_results)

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


class OneQubitSequentialStrategy(OneQubitStrategy):
    """``sequential``: one MUX at a time and one qubit at a time within a MUX.

    Executes all MUXes one by one, completely sequentially.
    Useful for debugging or when hardware constraints require no parallelism.

    Execution pattern:
        [MUX0 qubits] -> [MUX1 qubits] -> [MUX2 qubits] -> ...
    """

    @override
    def execute(
        self,
        session: StepRuntime,
        config: OneQubitConfig,
    ) -> StageResultsMap:
        """Run the MUX groups one after another in the parent session."""
        scheduler = self._scheduler(session)
        schedule = scheduler.generate_from_mux(
            mux_ids=config.mux_ids,
            exclude_qids=config.exclude_qids,
            standalone_qids=config.standalone_qids,
        )

        # Each element is the qids of one MUX, in schedule order
        all_mux_groups = [
            filtered_group
            for stage_info in schedule.stages
            for group in stage_info.parallel_groups
            if (filtered_group := filter_qids(group, config.qids))
        ]
        if not all_mux_groups:
            return {}

        # Execute MUX groups one by one in the parent session
        all_results: TargetResultsMap = {}
        for mux_group in all_mux_groups:
            all_results.update(
                calibrate_mux_qubits_in_session(session=session, qids=mux_group, plan=config.plan)
            )

        session.record_stage_result("1q_sequential", all_results)

        return {"sequential": all_results}


ONE_QUBIT_STRATEGIES: dict[OneQubitExecutionMode, type[OneQubitStrategy]] = {
    "parallel_by_round": OneQubitParallelByRoundStrategy,
    "parallel_by_mux": OneQubitParallelByMuxStrategy,
    "simultaneous_spectroscopy": OneQubitSimultaneousSpectroscopyStrategy,
    "sequential": OneQubitSequentialStrategy,
    "parallel_batch": OneQubitParallelBatchStrategy,
}


def get_one_qubit_strategy(execution_mode: str) -> OneQubitStrategy:
    """Get the 1-qubit calibration strategy of an execution mode.

    Args:
        execution_mode: ``parallel_by_round``, ``parallel_by_mux``, ``sequential``,
            ``simultaneous_spectroscopy`` or ``parallel_batch``.

    Returns:
        Strategy instance

    Raises:
        ValueError: If execution_mode is not one of these values
    """
    return ONE_QUBIT_STRATEGIES[validate_one_qubit_execution_mode(execution_mode)]()
