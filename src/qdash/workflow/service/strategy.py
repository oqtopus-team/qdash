"""Calibration strategy classes for one-qubit calibration steps.

Each one-qubit execution mode maps to one strategy here. The mode names and the
difference between rounds and MUX parallelism are defined in
:mod:`qdash.datamodel.one_qubit_execution_mode`. Every strategy keeps
the scheduler's hardware stage constraints; the strategies differ only in how
targets wait for each other, and every target runs the step's full call list.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from prefect import get_run_logger
from typing_extensions import override

from qdash.datamodel.one_qubit_execution_mode import (
    OneQubitExecutionMode,
    validate_one_qubit_execution_mode,
)
from qdash.workflow.engine import OneQubitScheduler
from qdash.workflow.engine.backend.qubex.paths import get_qubex_paths
from qdash.workflow.service._internal.scheduling_tasks import (
    calibrate_mux_qubits as _calibrate_mux_qubits,
)
from qdash.workflow.service._internal.scheduling_tasks import (
    run_mux_calibrations_parallel,
    run_qubit_calibrations_parallel,
)

if TYPE_CHECKING:
    from qdash.datamodel.task_call import StepCalls
    from qdash.workflow.service._internal.runtime import ExecutionRuntime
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

    @property
    def tasks(self) -> list[str]:
        """Task names in call order, with repeats."""
        return self.plan.task_names()


class OneQubitStrategy(ABC):
    """Abstract base class for 1-qubit calibration strategies."""

    @abstractmethod
    def execute(
        self,
        session: ExecutionRuntime,
        config: OneQubitConfig,
    ) -> StageResultsMap:
        """Execute the 1-qubit calibration strategy.

        Args:
            session: ExecutionRuntime instance with username, chip_id, etc.
            config: Configuration for the calibration

        Returns:
            Target results by stage key
        """
        ...

    def _get_wiring_config_path(self, chip_id: str) -> str:
        """Get the wiring config path for a chip."""
        return str(get_qubex_paths().wiring_yaml(chip_id))

    def _scheduler(self, session: ExecutionRuntime) -> OneQubitScheduler:
        """One-qubit scheduler on the chip wiring and the session's pinned MUX mapping."""
        return OneQubitScheduler(
            chip_id=session.chip_id,
            wiring_config_path=self._get_wiring_config_path(session.chip_id),
            mux_mapping=session.mux_mapping,
        )

    def _filter_qids(self, qids: list[str], allowed_qids: list[str] | None) -> list[str]:
        """Filter qids to only include those in allowed_qids.

        Args:
            qids: List of qubit IDs to filter
            allowed_qids: List of allowed qubit IDs (None means no filtering)

        Returns:
            Filtered list of qubit IDs
        """
        if allowed_qids is None:
            return qids
        allowed_set = set(allowed_qids)
        return [qid for qid in qids if qid in allowed_set]


class OneQubitParallelByMuxStrategy(OneQubitStrategy):
    """``parallel_by_mux``: MUXes in parallel, the qubits of each MUX in turn.

    Groups qubits by Box type (A/B/MIXED) and executes MUX groups in parallel
    with qubits within each group running sequentially. MUXes do not wait for
    each other between qubits: with MUX0 = {Q0, Q1} and MUX1 = {Q4, Q5}, Q1 may
    start as soon as Q0 finishes while Q4 is still running (illustrative; the
    scheduler decides grouping and order).

    Execution pattern:
        Box_A:
            [MUX0 qubits] parallel with [MUX4 qubits] parallel with ...
        Box_MIXED:
            [MUX1 qubits] parallel with [MUX2 qubits] parallel with ...
    """

    @override
    def execute(
        self,
        session: ExecutionRuntime,
        config: OneQubitConfig,
    ) -> StageResultsMap:
        """Run the MUX groups of each stage in parallel, stages one after another."""
        scheduler = self._scheduler(session)
        schedule = scheduler.generate_from_mux(
            mux_ids=config.mux_ids,
            exclude_qids=config.exclude_qids,
            standalone_qids=config.standalone_qids,
        )

        # Stages of one box type run back to back under one stage key; this also
        # joins MIXED stages that the scheduler split by Box B module sharing.
        # Box types keep the order of their first stage in the schedule.
        box_sequential_groups: dict[str, list[list[list[str]]]] = {}
        for stage_info in schedule.stages:
            sequential_groups = box_sequential_groups.setdefault(stage_info.box_type, [])
            filtered_groups = [
                self._filter_qids(group, config.qids) for group in stage_info.parallel_groups
            ]
            if parallel_groups := [group for group in filtered_groups if group]:
                sequential_groups.append(parallel_groups)
        box_sequential_groups = {
            box_type: sequential_groups
            for box_type, sequential_groups in box_sequential_groups.items()
            if sequential_groups
        }

        if not box_sequential_groups:
            return {}

        # Workers borrow the Execution owned by the pipeline step.
        worker = session.worker_spec()

        all_results: StageResultsMap = {}
        for box_type, sequential_groups in box_sequential_groups.items():
            stage_results: TargetResultsMap = {}
            for parallel_groups in sequential_groups:
                stage_results.update(
                    run_mux_calibrations_parallel(
                        mux_groups=parallel_groups,
                        plan=config.plan,
                        worker=worker,
                    )
                )
            all_results[f"Box_{box_type}"] = stage_results

        # Record all box results within the current step Execution
        session.record_stage_result("1q_parallel_by_mux", all_results)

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
        session: ExecutionRuntime,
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
            if (filtered_qids := self._filter_qids(round_.parallel_qids, config.qids))
        ]
        if not rounds:
            return {}

        # Workers borrow the Execution owned by the pipeline step.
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
        session: ExecutionRuntime,
        config: OneQubitConfig,
    ) -> StageResultsMap:
        """Execute local-index spectroscopy steps as hardware-aware batches."""
        from qdash.workflow.service.one_qubit_stage_runner import OneQubitStageRunner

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
        session: ExecutionRuntime,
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
            if (filtered_group := self._filter_qids(group, config.qids))
        ]
        if not all_mux_groups:
            return {}

        # Execute MUX groups one by one in the parent session
        all_results: TargetResultsMap = {}
        for mux_group in all_mux_groups:
            all_results.update(_calibrate_mux_qubits(qids=mux_group, plan=config.plan))

        session.record_stage_result("1q_sequential", all_results)

        return {"sequential": all_results}


ONE_QUBIT_STRATEGIES: dict[OneQubitExecutionMode, type[OneQubitStrategy]] = {
    "parallel_by_round": OneQubitParallelByRoundStrategy,
    "parallel_by_mux": OneQubitParallelByMuxStrategy,
    "simultaneous_spectroscopy": OneQubitSimultaneousSpectroscopyStrategy,
    "sequential": OneQubitSequentialStrategy,
}


def get_one_qubit_strategy(execution_mode: str) -> OneQubitStrategy:
    """Get the 1-qubit calibration strategy of an execution mode.

    Args:
        execution_mode: ``parallel_by_round``, ``parallel_by_mux``, ``sequential``
            or ``simultaneous_spectroscopy``.

    Returns:
        Strategy instance

    Raises:
        ValueError: If execution_mode is not one of these values
    """
    return ONE_QUBIT_STRATEGIES[validate_one_qubit_execution_mode(execution_mode)]()
