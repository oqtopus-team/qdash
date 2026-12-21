"""Every task on the dummy mode (replay) and the hardware mode (fake live Cluster).

The dummy mode serves the shipped synthetic replay data after running the schedule on a
dummy Cluster; the outputs are the model's values and the result says it is replay. The
hardware mode answers from FakeLab, whose true values differ, and carries no replay marks.
"""

from __future__ import annotations

import numpy as np
import pytest
from fake_qblox import (
    LIVE_PI_AMPLITUDE,
    LIVE_QUBIT_OFFSET_HZ,
    LIVE_READOUT_OFFSET_HZ,
    LIVE_T1_NS,
)
from task_helpers import StoredCalibration, execute

from qdash.plugin_sdk import FigureArtifact, PreFitRawData
from qdash_qblox.backend import ReplayMismatchError
from qdash_qblox.replay_fixtures import MODELS
from qdash_qblox.tasks import (
    ALL_TASKS,
    CheckQubitSpectroscopy,
    CheckRabi,
    CheckRamsey,
    CheckResonatorSpectroscopy,
    CheckT1,
)

Q0 = MODELS["q0"]
F01_HZ = 5.1e9
READOUT_HZ = 7.6e9


@pytest.fixture
def dummy(make_backend):
    backend = make_backend("dummy")
    backend.bind_calibration_data_provider(StoredCalibration())
    backend.connect()
    yield backend
    backend.disconnect()


@pytest.fixture
def live(make_backend):
    backend = make_backend("hardware")
    backend.bind_calibration_data_provider(StoredCalibration())
    backend.connect()
    yield backend
    backend.disconnect()


@pytest.mark.parametrize("task_cls", ALL_TASKS)
def test_dummy_results_are_labeled_replay_everywhere(dummy, fake_qblox, task_cls):
    _, raw, post = execute(task_cls(), dummy)

    assert post.validation_error is None, post.validation_error
    assert post.output_parameters
    [artifact] = raw
    assert isinstance(artifact, PreFitRawData)
    assert artifact.source_type.endswith(":replay")
    [figure] = post.figures
    assert isinstance(figure, FigureArtifact)
    assert figure.plotly_json["layout"]["title"]["text"].startswith("[REPLAY]")
    codes = [w.code for w in post.warnings]
    assert codes[0] == "replay_data"
    assert "not a physical measurement" in post.warnings[0].message
    # The schedule ran on the dummy Cluster before the replay was served.
    [agent] = fake_qblox.FakeHardwareAgent.instances
    assert agent.create_dummy_connections is True
    assert len(agent.runs) == 1


@pytest.mark.parametrize("task_cls", ALL_TASKS)
def test_hardware_results_are_live_with_no_replay_marks(live, fake_qblox, task_cls):
    _, raw, post = execute(task_cls(), live)

    assert post.validation_error is None, post.validation_error
    assert raw[0].source_type.endswith(":live")
    assert post.warnings == []
    assert not post.figures[0].plotly_json["layout"]["title"]["text"].startswith("[REPLAY]")
    [agent] = fake_qblox.FakeHardwareAgent.instances
    assert agent.create_dummy_connections is False


def test_dummy_outputs_are_the_replay_model_values(dummy):
    resonator = execute(CheckResonatorSpectroscopy(), dummy)[2].output_parameters
    qubit = execute(CheckQubitSpectroscopy(), dummy)[2].output_parameters
    rabi = execute(CheckRabi(), dummy)[2].output_parameters
    t1 = execute(CheckT1(), dummy)[2].output_parameters

    assert resonator["readout_frequency"].unit == "GHz"
    assert resonator["readout_frequency"].value == pytest.approx(
        (READOUT_HZ + Q0.readout_offset_hz) / 1e9, abs=2e-5
    )
    assert qubit["qubit_frequency"].value == pytest.approx(
        (F01_HZ + Q0.qubit_offset_hz) / 1e9, abs=2e-5
    )
    assert rabi["pi_amplitude"].value == pytest.approx(Q0.pi_amplitude, rel=0.02)
    assert t1["t1"].unit == "μs"
    assert t1["t1"].value == pytest.approx(Q0.t1_ns / 1e3, rel=0.1)


def test_hardware_outputs_follow_the_live_cluster(live):
    resonator = execute(CheckResonatorSpectroscopy(), live)[2].output_parameters
    qubit = execute(CheckQubitSpectroscopy(), live)[2].output_parameters
    rabi = execute(CheckRabi(), live)[2].output_parameters
    t1 = execute(CheckT1(), live)[2].output_parameters

    assert resonator["readout_frequency"].value == pytest.approx(
        (READOUT_HZ + LIVE_READOUT_OFFSET_HZ) / 1e9, abs=2e-5
    )
    assert qubit["qubit_frequency"].value == pytest.approx(
        (F01_HZ + LIVE_QUBIT_OFFSET_HZ) / 1e9, abs=2e-5
    )
    assert rabi["pi_amplitude"].value == pytest.approx(LIVE_PI_AMPLITUDE, rel=0.02)
    assert t1["t1"].value == pytest.approx(LIVE_T1_NS / 1e3, rel=0.1)


def test_a_changed_sweep_in_dummy_mode_is_refused_not_replayed(dummy, fake_qblox):
    task = CheckT1(
        {"run": {"delay_range": {"value": [16, 100_016, 4_000], "value_type": "np.arange"}}}
    )
    with pytest.raises(ReplayMismatchError, match="delay_ns"):
        execute(task, dummy)
    # The mismatch is found before anything runs on the dummy Cluster.
    [agent] = fake_qblox.FakeHardwareAgent.instances
    assert agent.runs == []


def test_a_changed_setting_in_dummy_mode_is_refused(dummy):
    task = CheckRamsey({"run": {"detuning": {"value": 400_000.0, "value_type": "float"}}})
    with pytest.raises(ReplayMismatchError, match="detuning_hz"):
        execute(task, dummy)


def test_the_same_changed_sweep_runs_live_in_hardware_mode(live):
    task = CheckT1(
        {"run": {"delay_range": {"value": [16, 300_016, 6_000], "value_type": "np.arange"}}}
    )
    _, _, post = execute(task, live)
    assert post.validation_error is None
    assert post.output_parameters["t1"].value == pytest.approx(LIVE_T1_NS / 1e3, rel=0.1)


def test_replay_at_other_inputs_warns_that_replay_ignores_them(make_backend):
    backend = make_backend("dummy")
    backend.bind_calibration_data_provider(
        StoredCalibration({"0": {"readout_frequency": {"value": 7.6123, "unit": "GHz"}}})
    )
    _, _, post = execute(CheckT1(), backend)
    assert [w.code for w in post.warnings] == ["replay_data", "replay_inputs_differ"]
    assert "readout_frequency_hz" in post.warnings[1].message


def test_schedules_are_native_averaged_sweeps(live, fake_qblox):
    backend = live
    backend.bind_calibration_data_provider(
        StoredCalibration(
            {
                "0": {
                    "qubit_frequency": {"value": 5.1007, "unit": "GHz"},
                    "readout_frequency": {"value": 7.5996, "unit": "GHz"},
                }
            }
        )
    )
    execute(CheckRamsey(), backend)
    [agent] = fake_qblox.FakeHardwareAgent.instances
    schedule = agent.runs[0]["schedule"]
    assert schedule.name == "qblox.ramsey"
    assert schedule.repetitions == 1024
    assert schedule.sweep.dtype.name == "TIME"
    assert schedule.sweep.num == 200
    assert schedule.sweep.start == pytest.approx(16e-9)
    assert schedule.top_clocks() == {
        "q0.01": pytest.approx(5.1007e9 + 500e3),
        "q0.ro": pytest.approx(7.5996e9),
    }
    assert [op.kind for depth, op in schedule.operations if depth == 2] == [
        "Reset",
        "X90",
        "IdlePulse",
        "X90",
        "Measure",
    ]
    [measure] = schedule.ops("Measure")
    assert measure.args == ("q0",)
    assert measure.kwargs["acq_label"] == "S_21"
    assert set(measure.kwargs["coords"]) == {"delay"}


def test_qubit_spectroscopy_plays_a_square_pulse_on_the_drive_port(live, fake_qblox):
    execute(CheckQubitSpectroscopy(), live)
    schedule = fake_qblox.FakeHardwareAgent.instances[0].runs[0]["schedule"]
    [pulse] = schedule.ops("SquarePulse")
    assert pulse.kwargs["port"] == "q0:mw"
    assert pulse.kwargs["clock"] == "q0.01"
    assert pulse.kwargs["amplitude"] == 0.02
    assert pulse.kwargs["duration"] == pytest.approx(4e-6)
    assert schedule.sweep.start == pytest.approx(F01_HZ - 5e6)


def test_rabi_sweeps_amp180_of_the_x_gate(live, fake_qblox):
    execute(CheckRabi(), live)
    schedule = fake_qblox.FakeHardwareAgent.instances[0].runs[0]["schedule"]
    [x] = schedule.ops("X")
    assert x.args == ("q0",)
    assert x.kwargs["amp180"].domain == schedule.sweep


@pytest.mark.parametrize(
    ("task", "message"),
    [
        (
            CheckRabi(
                {"run": {"amplitude_range": {"value": [0.0, 1.5, 11], "value_type": "np.linspace"}}}
            ),
            "full scale",
        ),
        (
            CheckT1({"run": {"delay_range": {"value": [16, 1000, 6], "value_type": "np.arange"}}}),
            "4 ns",
        ),
        (CheckT1({"run": {"repetitions": {"value": 0, "value_type": "int"}}}), "positive"),
        (CheckRamsey({"run": {"detuning": {"value": 9e6, "value_type": "float"}}}), "Nyquist"),
        (
            CheckQubitSpectroscopy(
                {"run": {"spec_duration_ns": {"value": 10, "value_type": "int"}}}
            ),
            "multiple",
        ),
    ],
)
def test_invalid_run_parameters_fail_before_anything_runs(live, fake_qblox, task, message):
    with pytest.raises(ValueError, match=message):
        task.prepare_run(live, "0")
    assert fake_qblox.FakeHardwareAgent.instances[0].runs == []


def test_rabi_rejects_a_pi_rotation_beyond_the_sweep(live):
    task = CheckRabi(
        {"run": {"amplitude_range": {"value": [0.0, 0.1, 41], "value_type": "np.linspace"}}}
    )
    _, raw, post = execute(task, live)
    assert post.validation_error is not None
    assert post.output_parameters == {}
    assert raw and post.figures


def test_non_finite_live_data_are_rejected_not_coerced(live, fake_qblox, monkeypatch):
    def broken(self, schedule, element):
        return np.full(schedule.sweep.num, np.nan + 0j)

    monkeypatch.setattr(fake_qblox.FakeLab, "signal", broken)
    _, _, post = execute(CheckT1(), live)
    assert post.validation_error is not None
    assert post.output_parameters == {}
