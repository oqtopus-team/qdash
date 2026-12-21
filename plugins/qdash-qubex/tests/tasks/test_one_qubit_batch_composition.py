"""Qubex batch tasks expose a ``batch_strategy`` and keep their own single base class."""

from __future__ import annotations

import ast
import inspect
from pathlib import Path

import pytest

from qdash.plugin_sdk import BaseTask, BatchStrategy
from qdash_qubex.tasks._multiplexed.one_qubit import (
    LONG_SWEEP_MAX_TARGETS_PER_ACQUISITION,
    MAX_TARGETS_PER_ACQUISITION,
    OneQubitBatchRunner,
)
from qdash_qubex.tasks._runtime.batch_strategy import CallableBatchStrategy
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
from qdash_qubex.tasks.box_setup.configure import Configure, ConfigureEF
from qdash_qubex.tasks.cw.check_control_amplitude import CheckControlAmplitude
from qdash_qubex.tasks.cw.check_qubit_spectroscopy import CheckQubitSpectroscopy
from qdash_qubex.tasks.cw.check_resonator_qubit_mapping import CheckResonatorQubitMapping
from qdash_qubex.tasks.cw.check_resonator_spectroscopy import CheckResonatorSpectroscopy
from qdash_qubex.tasks.cw.check_waveform import CheckWaveform
from qdash_qubex.tasks.measurement.readout_classification import ReadoutClassification
from qdash_qubex.tasks.one_qubit_coarse.check_adaptive_chevron import CheckAdaptiveChevron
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
# Each MUX-level batch task (bring-up and setup) and its one direct base class.
MUX_BATCH_TASKS: list[tuple[type[BaseTask], type[BaseTask]]] = [
    (Configure, QubexTask),
    (ConfigureEF, Configure),
    (CheckResonatorSpectroscopy, QubexTask),
    (CheckResonatorQubitMapping, QubexTask),
    (CheckQubitSpectroscopy, QubexTask),
    (CheckControlAmplitude, QubexTask),
    (CheckAdaptiveChevron, QubexTask),
    (CheckWaveform, QubexTask),
]
_MUX_IDS = [task_class.name for task_class, _ in MUX_BATCH_TASKS]
# The legacy batch hooks the executor calls only on a task without a strategy.
_LEGACY_HOOKS = (
    "batch_run",
    "prepare_batch_inputs",
    "batch_input_parameters",
    "post_batch_run_parameters",
    "prepare_batch_mux_participants",
    "extract_batch_raw_data",
)
_NO_STRATEGY = inspect.getattr_static(BaseTask, "batch_strategy")


def _own_legacy_hooks(task_class: type[BaseTask]) -> list[str]:
    """The legacy batch hooks ``task_class`` or a Qubex base between it and BaseTask defines.

    ``QubexTask.extract_batch_raw_data`` is the fallback extraction every strategy may
    leave raw data to, so it is not a batch hook of its own.
    """
    owners = task_class.__mro__[: task_class.__mro__.index(BaseTask)]
    return [
        f"{owner.__name__}.{hook}"
        for owner in owners
        for hook in _LEGACY_HOOKS
        if hook in vars(owner) and not (owner is QubexTask and hook == "extract_batch_raw_data")
    ]


@pytest.mark.parametrize(("task_class", "base", "max_targets"), BATCH_TASKS, ids=_IDS)
def test_a_batch_task_keeps_its_single_direct_base_class(
    task_class: type[BaseTask], base: type[BaseTask], max_targets: int
) -> None:
    assert task_class.__bases__ == (base,)


@pytest.mark.parametrize(("task_class", "base", "max_targets"), BATCH_TASKS, ids=_IDS)
def test_a_one_qubit_batch_task_has_one_runner_as_its_strategy(
    task_class: type[BaseTask], base: type[BaseTask], max_targets: int
) -> None:
    task = task_class()
    strategy = task.batch_strategy

    assert task_class.supports_batch_run()
    assert isinstance(strategy, OneQubitBatchRunner)
    assert strategy.task is task
    assert task.batch_strategy is strategy
    assert task_class().batch_strategy is not strategy
    assert strategy.max_targets_per_acquisition == max_targets


@pytest.mark.parametrize(("task_class", "base", "max_targets"), BATCH_TASKS, ids=_IDS)
def test_a_one_qubit_batch_task_overrides_no_batch_hook_but_its_strategy(
    task_class: type[BaseTask], base: type[BaseTask], max_targets: int
) -> None:
    assert "batch_strategy" in vars(task_class)
    assert _own_legacy_hooks(task_class) == []
    # The runner records each qid's run parameters, so the task leaves them to BaseTask.
    assert "resolve_run_parameters" not in vars(task_class)


@pytest.mark.parametrize(("task_class", "base", "max_targets"), BATCH_TASKS, ids=_IDS)
def test_no_one_qubit_task_module_imports_input_parameter_model(
    task_class: type[BaseTask], base: type[BaseTask], max_targets: int
) -> None:
    tree = ast.parse(Path(inspect.getfile(task_class)).read_text())
    imported = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    }
    assert "InputParameterModel" not in imported


@pytest.mark.parametrize(("task_class", "base"), MUX_BATCH_TASKS, ids=_MUX_IDS)
def test_a_mux_batch_task_runs_its_batches_through_a_strategy(
    task_class: type[BaseTask], base: type[BaseTask]
) -> None:
    task = task_class()

    assert task_class.__bases__ == (base,)
    assert task_class.supports_batch_run()
    assert isinstance(task.batch_strategy, CallableBatchStrategy)
    assert task.batch_strategy is task.batch_strategy
    assert _own_legacy_hooks(task_class) == []


def test_configure_ef_inherits_configures_strategy_with_its_own_mode() -> None:
    task = ConfigureEF()

    assert "batch_strategy" not in vars(ConfigureEF)
    assert isinstance(task.batch_strategy, BatchStrategy)
    assert task.batch_strategy is not Configure().batch_strategy


@pytest.mark.parametrize("base", [QubexTask, RBTask, InterleavedRBTask])
def test_no_task_base_class_runs_batches(base: type[BaseTask]) -> None:
    assert not base.supports_batch_run()
    assert inspect.getattr_static(base, "batch_strategy") is _NO_STRATEGY
    assert _own_legacy_hooks(base) == []


@pytest.mark.parametrize(
    "task_class",
    [X90InterleavedRandomizedBenchmarkingV2, X180InterleavedRandomizedBenchmarking, CheckZX90],
)
def test_tasks_without_a_batch_keep_running_one_qid_at_a_time(task_class: type[BaseTask]) -> None:
    assert not task_class.supports_batch_run()
    assert inspect.getattr_static(task_class, "batch_strategy") is _NO_STRATEGY
    assert task_class().batch_strategy is None
