"""One-qubit batch tasks compose their batch runner and keep their own single base class."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from qdash.workflow.engine.task.types import BatchInputParametersTask
from qdash_qubex.tasks._multiplexed.one_qubit import (
    LONG_SWEEP_MAX_TARGETS_PER_ACQUISITION,
    MAX_TARGETS_PER_ACQUISITION,
    OneQubitBatchRunner,
)
from qdash_qubex.tasks.base import QubexTask
from qdash_qubex.tasks.benchmark._irb_common import InterleavedRBTask, RBTask
from qdash_qubex.tasks.benchmark.randomized_benchmarking import RandomizedBenchmarking
from qdash_qubex.tasks.benchmark.x90_interleaved_randomized_benchmarking import (
    X90InterleavedRandomizedBenchmarking,
)
from qdash_qubex.tasks.benchmark.x90_interleaved_randomized_benchmarking_v2 import (
    X90InterleavedRandomizedBenchmarkingV2,
)
from qdash_qubex.tasks.benchmark.x180_interleaved_randomized_benchmarking import (
    X180InterleavedRandomizedBenchmarking,
)
from qdash_qubex.tasks.box_setup.configure import Configure
from qdash_qubex.tasks.measurement.readout_classification import ReadoutClassification
from qdash_qubex.tasks.one_qubit_coarse.check_coarse_readout_params import (
    CheckCoarseReadoutParams,
)
from qdash_qubex.tasks.one_qubit_coarse.check_hpi_pulse import CheckHPIPulse
from qdash_qubex.tasks.one_qubit_coarse.check_optimal_readout_amplitude import (
    CheckOptimalReadoutAmplitude,
)
from qdash_qubex.tasks.one_qubit_coarse.check_optimal_readout_frequency import (
    CheckOptimalReadoutFrequency,
)
from qdash_qubex.tasks.one_qubit_coarse.check_pi_pulse import CheckPIPulse
from qdash_qubex.tasks.one_qubit_coarse.check_rabi import CheckRabi
from qdash_qubex.tasks.one_qubit_coarse.check_ramsey import CheckRamsey
from qdash_qubex.tasks.one_qubit_coarse.check_t1 import CheckT1
from qdash_qubex.tasks.one_qubit_coarse.check_t2_echo import CheckT2Echo
from qdash_qubex.tasks.one_qubit_coarse.create_hpi_pulse import CreateHPIPulse
from qdash_qubex.tasks.one_qubit_coarse.create_pi_pulse import CreatePIPulse
from qdash_qubex.tasks.one_qubit_fine.check_drag_hpi_pulse import CheckDRAGHPIPulse
from qdash_qubex.tasks.one_qubit_fine.check_drag_pi_pulse import CheckDRAGPIPulse
from qdash_qubex.tasks.one_qubit_fine.create_drag_hpi_pulse import CreateDRAGHPIPulse
from qdash_qubex.tasks.one_qubit_fine.create_drag_pi_pulse import CreateDRAGPIPulse
from qdash_qubex.tasks.two_qubit.check_zx90 import CheckZX90

if TYPE_CHECKING:
    from qdash.plugin_sdk import BaseTask

# Each one-qubit batch task, its one direct base class, and how many qubits one
# Qubex call of its batch measures at most.
BATCH_TASKS: list[tuple[type[BaseTask], type[BaseTask], int]] = [
    (CheckCoarseReadoutParams, QubexTask, MAX_TARGETS_PER_ACQUISITION),
    (CheckRabi, QubexTask, MAX_TARGETS_PER_ACQUISITION),
    (CreateHPIPulse, QubexTask, MAX_TARGETS_PER_ACQUISITION),
    (CheckHPIPulse, QubexTask, MAX_TARGETS_PER_ACQUISITION),
    (CreatePIPulse, QubexTask, MAX_TARGETS_PER_ACQUISITION),
    (CheckPIPulse, QubexTask, MAX_TARGETS_PER_ACQUISITION),
    (CreateDRAGHPIPulse, QubexTask, MAX_TARGETS_PER_ACQUISITION),
    (CheckDRAGHPIPulse, QubexTask, MAX_TARGETS_PER_ACQUISITION),
    (CreateDRAGPIPulse, QubexTask, MAX_TARGETS_PER_ACQUISITION),
    (CheckDRAGPIPulse, QubexTask, MAX_TARGETS_PER_ACQUISITION),
    (CheckT1, QubexTask, LONG_SWEEP_MAX_TARGETS_PER_ACQUISITION),
    (CheckT2Echo, QubexTask, MAX_TARGETS_PER_ACQUISITION),
    (CheckRamsey, QubexTask, LONG_SWEEP_MAX_TARGETS_PER_ACQUISITION),
    (CheckOptimalReadoutAmplitude, QubexTask, MAX_TARGETS_PER_ACQUISITION),
    (CheckOptimalReadoutFrequency, QubexTask, MAX_TARGETS_PER_ACQUISITION),
    (ReadoutClassification, QubexTask, MAX_TARGETS_PER_ACQUISITION),
    (RandomizedBenchmarking, RBTask, LONG_SWEEP_MAX_TARGETS_PER_ACQUISITION),
    (
        X90InterleavedRandomizedBenchmarking,
        InterleavedRBTask,
        LONG_SWEEP_MAX_TARGETS_PER_ACQUISITION,
    ),
]
_IDS = [task_class.name for task_class, _, _ in BATCH_TASKS]
# The hooks the executor calls on a batch task, each defined by the task itself.
_EXECUTOR_HOOKS = (
    "batch_run",
    "prepare_batch_inputs",
    "batch_input_parameters",
    "resolve_run_parameters",
    "extract_batch_raw_data",
)


@pytest.mark.parametrize(("task_class", "base", "max_targets"), BATCH_TASKS, ids=_IDS)
def test_a_batch_task_keeps_its_single_direct_base_class(
    task_class: type[BaseTask], base: type[BaseTask], max_targets: int
) -> None:
    assert task_class.__bases__ == (base,)


@pytest.mark.parametrize(("task_class", "base", "max_targets"), BATCH_TASKS, ids=_IDS)
def test_a_batch_task_defines_its_hooks_and_composes_one_runner(
    task_class: type[BaseTask], base: type[BaseTask], max_targets: int
) -> None:
    task = task_class()
    runner = getattr(task, "batch_runner", None)

    assert [hook for hook in _EXECUTOR_HOOKS if hook not in vars(task_class)] == []
    assert task_class.supports_batch_run()
    assert isinstance(task, BatchInputParametersTask)
    assert isinstance(runner, OneQubitBatchRunner)
    assert runner.task is task
    assert getattr(task, "batch_runner", None) is runner
    assert getattr(task_class(), "batch_runner", None) is not runner
    assert runner.max_targets_per_acquisition == max_targets


@pytest.mark.parametrize("base", [QubexTask, RBTask, InterleavedRBTask])
def test_no_task_base_class_runs_batches(base: type[BaseTask]) -> None:
    assert not base.supports_batch_run()
    assert not hasattr(base, "batch_runner")
    assert not hasattr(base, "batch_input_parameters")


@pytest.mark.parametrize(
    "task_class",
    [X90InterleavedRandomizedBenchmarkingV2, X180InterleavedRandomizedBenchmarking, CheckZX90],
)
def test_tasks_without_a_batch_keep_running_one_qid_at_a_time(task_class: type[BaseTask]) -> None:
    assert not task_class.supports_batch_run()
    assert not hasattr(task_class, "batch_runner")


def test_bring_up_batch_tasks_keep_their_own_batch_run() -> None:
    assert Configure.supports_batch_run()
    assert Configure.__bases__ == (QubexTask,)
    assert not hasattr(Configure, "batch_runner")
