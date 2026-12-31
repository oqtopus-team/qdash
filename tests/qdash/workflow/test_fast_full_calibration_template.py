from __future__ import annotations

import importlib
from unittest.mock import MagicMock

import pytest

from qdash.calibration import sweep
from qdash.datamodel.calibration_spec import (
    ConfigureAllStep,
    FilterByMetricStep,
    FilterByStatusStep,
    OneQubitStep,
    TwoQubitStep,
    step_id,
)
from qdash.workflow.service.spec_conversion import build_barrier_step
from qdash.workflow.service.steps import StepContext
from qdash.workflow.service.targets import MuxTargets
from tests.qdash.workflow.calibration_session_fake import (
    fake_session_class,
    install_fake_session,
)
from tests.qdash.workflow.task_call_helpers import names, settings

fast_full_module = importlib.import_module("qdash_qubex.templates.fast_full_calibration")


FakeSession = fake_session_class()


def test_fast_full_calibration_uses_shortened_one_qubit_steps(monkeypatch) -> None:
    install_fake_session(monkeypatch, fast_full_module, FakeSession)

    result = fast_full_module.fast_full_calibration(
        username="alice",
        chip_id="64Q",
        mux_ids=[0],
    )

    assert isinstance(result["targets"], MuxTargets)
    assert result["targets"].mux_ids == [0]

    steps = result["steps"]
    assert [type(step) for step in steps] == [
        ConfigureAllStep,
        OneQubitStep,
        FilterByStatusStep,
        ConfigureAllStep,
        OneQubitStep,
        FilterByMetricStep,
        TwoQubitStep,
    ]

    # The steps keep the former step ids, and the X90 filter reads the fine-tune IRB call.
    assert steps[1].step_id == "one_qubit_check"
    assert steps[2].step == "one_qubit_check"
    assert steps[4].step_id == "one_qubit_fine_tune"
    metric_filter = steps[5]
    assert metric_filter.step == "one_qubit_fine_tune"
    assert metric_filter.call_id == "X90InterleavedRandomizedBenchmarking"
    assert metric_filter.metric == "x90_gate_fidelity"
    assert steps[6].step_id == "two_qubit_calibration"
    two_qubit = result["definitions"][6]
    assert two_qubit.scheduler == "qubex-cr"
    assert two_qubit.scheduler_options == {"inverse": False}
    assert two_qubit.max_parallel_ops == 10

    one_qubit_check = steps[1]
    assert names(one_qubit_check.tasks) == [
        "CheckRabi",
        "CreateHPIPulse",
        "CheckHPIPulse",
        "CheckAdaptiveRamsey",
    ]
    assert "CheckT1" not in names(one_qubit_check.tasks)
    assert "CheckT2Echo" not in names(one_qubit_check.tasks)

    one_qubit_fine_tune = steps[4]
    assert "X90InterleavedRandomizedBenchmarking" in names(one_qubit_fine_tune.tasks)
    assert "CheckT1Average" not in names(one_qubit_fine_tune.tasks)
    assert "CheckT2EchoAverage" not in names(one_qubit_fine_tune.tasks)
    assert "Check1QGateCoherenceLimit" not in names(one_qubit_fine_tune.tasks)

    # The fast template keeps its explicit order while omitting the expensive coherence task.
    assert names(steps[6].tasks) == names(fast_full_module.FAST_2Q_TASKS)
    assert "Check2QGateCoherenceLimit" not in names(steps[6].tasks)


def test_fast_full_calibration_reconfigures_before_fine_tune(monkeypatch) -> None:
    install_fake_session(monkeypatch, fast_full_module, FakeSession)

    steps = fast_full_module.fast_full_calibration(username="alice", chip_id="64Q", mux_ids=[0, 1])[
        "steps"
    ]

    # The repeated ConfigureAll needs its own step_id for the spec to validate.
    configure_steps = [step for step in steps if isinstance(step, ConfigureAllStep)]
    assert [step_id(step) for step in configure_steps] == [
        "configure_all",
        "configure_all_before_fine_tune",
    ]
    second = steps.index(configure_steps[1])
    assert isinstance(steps[second - 1], FilterByStatusStep)
    assert isinstance(steps[second + 1], OneQubitStep)


def test_fast_full_calibration_second_configure_keeps_filtered_candidates(monkeypatch) -> None:
    install_fake_session(monkeypatch, fast_full_module, FakeSession)
    monkeypatch.setattr("qdash.workflow.service.steps.box_setup.get_run_logger", MagicMock)

    result = fast_full_module.fast_full_calibration(username="alice", chip_id="64Q", mux_ids=[0, 1])
    second_configure = result["steps"][3]
    session = MagicMock()
    session.plan_digest = None
    ctx = StepContext(candidate_qids=["0", "5"])

    ctx = build_barrier_step(second_configure).execute(session, result["targets"], ctx)

    # Every selected MUX is reconfigured, but only the filtered qubits move on.
    _, kwargs = session.execute_task.call_args
    assert kwargs["parameters"]["run"]["mux_ids"] == {"value": [0, 1]}
    assert kwargs["invocation"].step_id == "configure_all_before_fine_tune"
    assert ctx.candidate_qids == ["0", "5"]


def test_fast_full_calibration_requires_explicit_mux_ids(monkeypatch) -> None:
    install_fake_session(monkeypatch, fast_full_module, FakeSession)

    with pytest.raises(ValueError, match="mux_ids is required"):
        fast_full_module.fast_full_calibration(username="alice", chip_id="64Q")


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


def test_fast_full_calibration_sets_durations_on_every_pulse_call(monkeypatch) -> None:
    install_fake_session(monkeypatch, fast_full_module, FakeSession)

    result = fast_full_module.fast_full_calibration(username="alice", chip_id="64Q", mux_ids=[0])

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
        "CreateHPIPulse",
        "CreateHPIPulse",
        "CreatePIPulse",
        "CreateDRAGHPIPulse",
        "CreateDRAGPIPulse",
    ]
