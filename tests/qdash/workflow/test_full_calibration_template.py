from __future__ import annotations

import importlib

import pytest

from qdash.calibration import sweep
from qdash.datamodel.calibration_spec import (
    ConfigureAllStep,
    FilterByMetricStep,
    FilterByStatusStep,
    OneQubitStep,
    TwoQubitStep,
)
from tests.qdash.workflow.calibration_session_fake import (
    fake_session_class,
    install_fake_session,
)
from tests.qdash.workflow.task_call_helpers import names, settings

full_module = importlib.import_module("qdash_qubex.templates.full_calibration")


FakeSession = fake_session_class()


def test_full_calibration_passes_template_task_lists(monkeypatch) -> None:
    install_fake_session(monkeypatch, full_module, FakeSession)

    result = full_module.full_calibration(username="alice", chip_id="64Q", mux_ids=[0])

    steps = result["steps"]
    assert [type(step) for step in steps] == [
        ConfigureAllStep,
        OneQubitStep,
        FilterByStatusStep,
        OneQubitStep,
        FilterByMetricStep,
        TwoQubitStep,
    ]
    # The steps keep the former step ids, and the X90 filter reads the fine-tune IRB call.
    assert steps[1].step_id == "one_qubit_check"
    assert steps[2].step == "one_qubit_check"
    assert steps[3].step_id == "one_qubit_fine_tune"
    metric_filter = steps[4]
    assert metric_filter.step == "one_qubit_fine_tune"
    assert metric_filter.call_id == "X90InterleavedRandomizedBenchmarking"
    assert metric_filter.metric == "x90_gate_fidelity"
    assert steps[5].step_id == "two_qubit_calibration"
    assert names(steps[1].tasks) == names(full_module.FULL_1Q_CHECK_TASKS)
    assert names(steps[3].tasks) == names(full_module.FULL_1Q_FINE_TUNE_TASKS)
    assert names(steps[5].tasks) == names(full_module.FULL_2Q_TASKS)
    # The qubex-cr planner selects the pairs, in the direction and cap the template passes.
    two_qubit = result["definitions"][5]
    assert two_qubit.target_planner == "qubex-cr"
    assert two_qubit.target_planner_options == {"inverse": False}
    assert two_qubit.max_parallel_ops == 10


def test_full_calibration_forwards_the_cr_direction_and_cap(monkeypatch) -> None:
    install_fake_session(monkeypatch, full_module, FakeSession)

    result = full_module.full_calibration(
        username="alice", chip_id="64Q", mux_ids=[0], inverse=True, max_parallel_ops=4
    )

    two_qubit = result["definitions"][-1]
    assert two_qubit.target_planner_options == {"inverse": True}
    assert two_qubit.max_parallel_ops == 4
    assert result["steps"][-1].max_parallel_ops == 4


def test_full_calibration_requires_explicit_mux_ids(monkeypatch) -> None:
    install_fake_session(monkeypatch, full_module, FakeSession)

    with pytest.raises(ValueError, match="mux_ids is required"):
        full_module.full_calibration(username="alice", chip_id="64Q")


PULSE_SETTINGS = {
    "CreateHPIPulse": {"hpi_duration": 32, "interval": 256 * 1024},
    "CreatePIPulse": {"pi_duration": 32, "interval": 256 * 1024},
    "CreateDRAGHPIPulse": {"drag_hpi_duration": 16, "interval": 384 * 1024},
    "CreateDRAGPIPulse": {"drag_pi_duration": 24, "interval": 384 * 1024},
}
BENCHMARK_SETTINGS = {
    "RandomizedBenchmarking": {"n_trials": 30, "shots": 1024, "interval": 512 * 1024},
    "X90InterleavedRandomizedBenchmarking": {"n_trials": 30, "shots": 1024, "interval": 512 * 1024},
    "ZX90InterleavedRandomizedBenchmarking": {
        "n_trials": 30,
        "shots": 1024,
        "interval": 512 * 1024,
    },
}
MEASUREMENT_INTERVALS = {
    "CheckBellState": 384 * 1024,
    "CheckBellStateTomography": 512 * 1024,
    "CheckDRAGHPIPulse": 384 * 1024,
    "CheckDRAGPIPulse": 384 * 1024,
    "CheckHPIPulse": 384 * 1024,
    "CheckPIPulse": 384 * 1024,
    "CheckRabi": 256 * 1024,
    "CheckZX90": 384 * 1024,
}


def test_full_calibration_sets_durations_on_every_pulse_call(monkeypatch) -> None:
    install_fake_session(monkeypatch, full_module, FakeSession)

    result = full_module.full_calibration(username="alice", chip_id="64Q", mux_ids=[0])

    assert "task_parameters" not in result["kwargs"]
    assert result["kwargs"]["default_run_parameters"] == {
        "readout_duration": 1024,
        "interval": 256 * 1024,
    }
    expected_runs = (
        PULSE_SETTINGS
        | BENCHMARK_SETTINGS
        | {name: {"interval": interval} for name, interval in MEASUREMENT_INTERVALS.items()}
    )
    expected_runs["ReadoutClassification"] = {"shots": 16384, "interval": 512 * 1024}
    expected_settings = {name: settings(run=run) for name, run in expected_runs.items()}
    expected_settings["CheckAdaptiveRamsey"] = settings(
        run={
            "coarse_time_range": sweep.arange(0, 10_001, 100),
            "coarse_detuning": 0.001,
            "fine_time_range": sweep.arange(0, 50_001, 500),
            "fine_detuning": 0.0002,
            "interval": 384 * 1024,
        }
    )
    for name in ("CheckT1", "CheckT2Echo", "CheckT1Average", "CheckT2EchoAverage"):
        expected_settings[name] = settings(
            run={"interval": 384 * 1024, "time_range": sweep.logspace(2, 6, 41)}
        )
    expected_settings["CheckCrossResonance"] = settings(
        run={
            "adiabatic_safe_factor": 0.80,
            "max_amplitude": 1.0,
            "max_time_range": 8192,
            "interval": 384 * 1024,
        }
    )
    expected_settings["CreateZX90"] = settings(
        run={"adiabatic_safe_factor": 0.85, "interval": 384 * 1024}
    )
    pulse_calls = []
    for step in result["steps"]:
        for call in getattr(step, "tasks", None) or ():
            expected = expected_settings.get(call.name, settings())
            assert call.effective_settings({}) == expected, call.resolved_call_id
            if call.name in PULSE_SETTINGS:
                pulse_calls.append(call.resolved_call_id)
    assert pulse_calls == [
        "hpi_create_first",
        "hpi_create_second",
        "CreateHPIPulse",
        "CreatePIPulse",
        "CreateDRAGHPIPulse",
        "CreateDRAGPIPulse",
    ]
