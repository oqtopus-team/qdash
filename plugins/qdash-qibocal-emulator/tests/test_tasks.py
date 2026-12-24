"""The four Qibocal tasks, run in order on the fake emulator like a calibration flow."""

from __future__ import annotations

import math
from types import MappingProxyType

import fake_emulator
import plotly.graph_objects as go
import pytest

from qdash.plugin_sdk import BaseTask
from qdash_qibocal_emulator.tasks.base import QibocalEmulatorTask
from qdash_qibocal_emulator.tasks.one_qubit_coarse import (
    CheckQubitSpectroscopy,
    CheckRabi,
    CheckResonatorSpectroscopy,
    CheckT1,
)
from qdash_qibocal_emulator.tasks.registry import ALL_TASKS, ONE_QUBIT_COARSE_TASKS

QID = "0"
CHAIN = (CheckResonatorSpectroscopy, CheckQubitSpectroscopy, CheckRabi, CheckT1)


def execute(task_class, backend, store, qid=QID, params=None):
    """Run one task the way TaskExecutor does and publish its outputs to the store."""
    task = task_class(params)
    task.resolve_inputs(backend, qid)
    task.prepare_run(backend, qid)
    run_result = task.run(backend, qid)
    result = task.postprocess(backend, qid, run_result)
    if result.validation_error is None:
        store.publish(qid, result.output_parameters)
    return task, result


def test_importing_the_tasks_registers_them_under_the_qibocal_emulator_backend():
    registered = BaseTask.registry["qibocal_emulator"]
    for task_class in CHAIN:
        assert registered[task_class.name] is task_class
        assert task_class.backend == "qibocal_emulator"
    assert "" not in registered
    assert QibocalEmulatorTask not in registered.values()


def test_the_registry_lists_every_registered_task_by_category():
    assert ONE_QUBIT_COARSE_TASKS == CHAIN
    assert ALL_TASKS == CHAIN
    assert set(BaseTask.registry["qibocal_emulator"].values()) == set(ALL_TASKS)
    for task_class in ONE_QUBIT_COARSE_TASKS:
        assert task_class.__module__.startswith("qdash_qibocal_emulator.tasks.one_qubit_coarse.")


def test_initial_parameters_chain_to_t1(make_backend, sessions, store):
    backend = make_backend()

    resonator_task, resonator = execute(CheckResonatorSpectroscopy, backend, store)
    assert resonator.validation_error is None
    readout = resonator.output_parameters["readout_frequency"]
    assert readout.value == pytest.approx(7.25)
    assert readout.unit == "GHz"
    # QDash attaches the execution id; accept() leaves the task's declared outputs unchanged.
    assert resonator_task.output_parameters["readout_frequency"].execution_id == ""
    session = sessions[0]
    name, targets, parameters = session.runs[-1]
    assert (name, targets) == ("resonator_spectroscopy", [0])
    assert parameters["frequency"] == ("center", pytest.approx(20e6), pytest.approx(0.2e6))
    assert parameters["amplitude"] == 0.1
    # The first task depends on nothing stored, so nothing is applied to the platform.
    assert session.applied == []

    qubit_task, qubit = execute(CheckQubitSpectroscopy, backend, store)
    assert qubit.validation_error is None
    assert qubit_task.input_parameters["readout_frequency"].value == pytest.approx(7.25)
    assert session.applied[-1] == (0, {"readout_frequency": pytest.approx(7.25e9)})
    assert qubit.output_parameters["qubit_frequency"].value == pytest.approx(5.1)
    assert qubit.output_parameters["qubit_frequency"].unit == "GHz"

    _, rabi = execute(CheckRabi, backend, store)
    assert rabi.validation_error is None
    assert session.applied[-1] == (
        0,
        {"qubit_frequency": pytest.approx(5.1e9), "readout_frequency": pytest.approx(7.25e9)},
    )
    assert rabi.output_parameters["pi_amplitude"].value == pytest.approx(0.2)
    assert rabi.output_parameters["pi_duration"].value == pytest.approx(40.0)
    assert rabi.output_parameters["pi_duration"].unit == "ns"
    assert session.runs[-1][2] | {"nshots": 1024} == {
        "min_amp": 0.0,
        "max_amp": 0.5,
        "step_amp": 0.01,
        "pulse_length": 40.0,
        "nshots": 1024,
    }

    t1_task, t1 = execute(CheckT1, backend, store)
    assert t1.validation_error is None
    assert set(t1_task.input_parameters) == {
        "qubit_frequency",
        "readout_frequency",
        "pi_amplitude",
        "pi_duration",
    }
    assert session.applied[-1] == (
        0,
        {
            "qubit_frequency": pytest.approx(5.1e9),
            "readout_frequency": pytest.approx(7.25e9),
            "pi_amplitude": pytest.approx(0.2),
            "pi_duration": pytest.approx(40.0),
        },
    )
    assert t1.output_parameters["t1"].value == pytest.approx(fake_emulator.T1_NS / 1e3)
    assert t1.output_parameters["t1"].error == pytest.approx(fake_emulator.T1_ERR_NS / 1e3)
    assert t1.output_parameters["t1"].unit == "μs"

    for result in (resonator, qubit, rabi, t1):
        assert len(result.figures) == 1
        assert isinstance(result.figures[0], go.Figure)
        assert [trace.name for trace in result.figures[0].data] == ["signal", "fit"]
        signal_trace, fit_trace = result.figures[0].data
        # The fit is drawn in the data's own coordinates.
        assert list(fit_trace.x) == pytest.approx(list(signal_trace.x))
        assert list(fit_trace.y) == pytest.approx(list(signal_trace.y), abs=1e-6)
    # The T1 figure overlays the fitted decay on the measured signal, in μs.
    t1_figure = t1.figures[0]
    assert [trace.name for trace in t1_figure.data] == ["signal", "fit"]
    assert t1_figure.data[0].x[1] == pytest.approx(4.016)


def test_stored_inputs_convert_to_the_declared_unit(make_backend, sessions, store):
    store.data[QID] = {"readout_frequency": {"value": 7250.0, "unit": "MHz", "error": 1.0}}
    task, result = execute(CheckQubitSpectroscopy, make_backend(), store)
    resolved = task.input_parameters["readout_frequency"]
    assert resolved.value == pytest.approx(7.25)
    assert resolved.error == pytest.approx(0.001)
    assert resolved.unit == "GHz"
    assert result.validation_error is None


def test_a_missing_required_input_fails_resolve_inputs(make_backend, store):
    task = CheckRabi()
    store.data[QID] = {"readout_frequency": {"value": 7.25, "unit": "GHz"}}
    with pytest.raises(ValueError, match="'qubit_frequency' was not found"):
        task.resolve_inputs(make_backend(), QID)


def test_an_incompatible_stored_unit_fails_resolve_inputs(make_backend, store):
    store.data[QID] = {"readout_frequency": {"value": 7.25, "unit": "ns"}}
    with pytest.raises(ValueError, match="does not convert"):
        CheckQubitSpectroscopy().resolve_inputs(make_backend(), QID)


def test_a_snapshot_keeps_its_inputs(make_backend, store):
    task = CheckQubitSpectroscopy()
    task.input_parameters["readout_frequency"].value = 7.3
    task.input_parameters_from_snapshot = True
    task.resolve_inputs(make_backend(), QID)
    assert task.input_parameters["readout_frequency"].value == 7.3


def test_run_overrides_reach_the_protocol_in_qibocal_units(make_backend, sessions, store):
    backend = make_backend()
    execute(
        CheckResonatorSpectroscopy,
        backend,
        store,
        params={"run": {"frequency_range": [7.2, 7.3, 0.001], "shots": 64}},
    )
    parameters = sessions[0].runs[-1][2]
    assert parameters["frequency"] == pytest.approx((7.2e9, 7.3e9, 1e6))
    assert parameters["nshots"] == 64


@pytest.mark.parametrize(
    ("task_class", "run"),
    [
        (CheckResonatorSpectroscopy, {"frequency_range": [7.2, math.inf, 0.001]}),
        (CheckQubitSpectroscopy, {"frequency_range": [5.0, 5.2, math.nan]}),
        (CheckRabi, {"amplitude_range": [0.0, math.inf, 0.01]}),
        (CheckT1, {"delay_range": [0, math.inf, 1_000]}),
    ],
)
def test_prepare_run_fails_fast_on_invalid_run_parameters(
    task_class, run, make_backend, sessions, store
):
    store.data[QID] = {
        "readout_frequency": {"value": 7.25, "error": None, "unit": "GHz"},
        "qubit_frequency": {"value": 5.1, "error": None, "unit": "GHz"},
        "pi_amplitude": {"value": 0.2, "error": None, "unit": "a.u."},
        "pi_duration": {"value": 40.0, "error": None, "unit": "ns"},
    }
    backend = make_backend()
    task = task_class({"run": run})
    task.resolve_inputs(backend, QID)

    with pytest.raises(ValueError, match="has a non-finite bound"):
        task.prepare_run(backend, QID)

    assert all(session.applied == [] for session in sessions)
    assert all(session.runs == [] for session in sessions)


@pytest.mark.parametrize("value_type", ["np.linspace", "np.logspace", "list"])
def test_a_sweep_without_a_step_is_refused_instead_of_sent_as_one(value_type):
    task = CheckT1({"run": {"delay_range": {"value": [16, 200_000, 51], "value_type": value_type}}})

    with pytest.raises(ValueError, match="needs a \\[start, stop, step\\] sweep"):
        task.build_request()


def test_a_range_sweep_is_accepted():
    task = CheckT1({"run": {"delay_range": {"value": [16, 2_016, 100], "value_type": "range"}}})

    parameters = task.build_request().parameters

    assert parameters["delay_before_readout_step"] == 100


@pytest.mark.parametrize("bounds", [[16, 2_000, 0.5], [16.5, 2_000, 100]])
def test_t1_refuses_fractional_delay_bounds_instead_of_truncating_them(bounds):
    task = CheckT1({"run": {"delay_range": bounds}})

    with pytest.raises(ValueError, match="needs whole-number bounds"):
        task.build_request()


@pytest.mark.parametrize("step", [0, -100])
def test_a_sweep_needs_a_positive_step(step):
    task = CheckT1({"run": {"delay_range": [16, 2_000, step]}})

    with pytest.raises(ValueError, match="needs a positive step"):
        task.build_request()


def test_a_snapshot_without_the_sweep_falls_back_to_its_declared_default():
    task = CheckT1()
    del task.run_parameters["delay_range"]

    parameters = task.build_request().parameters

    assert CheckT1.run_spec["delay_range"].default == (16, 200_000, 4_000)
    assert (
        parameters["delay_before_readout_start"],
        parameters["delay_before_readout_end"],
        parameters["delay_before_readout_step"],
    ) == (16, 200_000, 4_000)


@pytest.mark.parametrize("bounds", [[16, 2_000, True], [False, 2_000, 100], [True, 2_000, 100]])
@pytest.mark.parametrize("recorded_as_model", [True, False])
def test_a_snapshot_with_a_boolean_bound_is_refused_before_replay(bounds, recorded_as_model):
    recorded = {"value": bounds, "value_type": "np.arange"} if recorded_as_model else bounds

    with pytest.raises(ValueError, match="has a boolean bound"):
        CheckT1().validate_run_snapshot({"delay_range": recorded, "shots": {"value": 64}})


@pytest.mark.parametrize(
    ("recorded", "message"),
    [
        ({"value": [16, 2_000, 51], "value_type": "np.linspace"}, "sweep"),
        ({"value": [16, math.inf, 100], "value_type": "np.arange"}, "non-finite bound"),
        ({"value": [16, 2_000, 0], "value_type": "np.arange"}, "positive step"),
    ],
)
def test_a_snapshot_with_an_unusable_sweep_is_refused_before_replay(recorded, message):
    with pytest.raises(ValueError, match=message):
        CheckT1().validate_run_snapshot({"delay_range": recorded})


@pytest.mark.parametrize(
    "snapshot",
    [
        {},
        {"shots": {"value": 64}},
        {"delay_range": {"value": [16, 2_000, 100], "value_type": "np.arange"}},
        {"delay_range": [16, 2_000, 100]},
        {"frequency_range": {"value": None, "value_type": "np.arange"}},
    ],
)
def test_a_replayable_snapshot_is_accepted(snapshot):
    CheckT1().validate_run_snapshot(snapshot)
    CheckQubitSpectroscopy().validate_run_snapshot(snapshot)


def test_build_request_names_the_protocol_and_keeps_its_parameters_read_only():
    request = CheckRabi({"run": {"shots": 64}}).build_request()

    assert request.protocol == CheckRabi.protocol
    assert request.parameters["nshots"] == 64
    assert isinstance(request.parameters, MappingProxyType)


@pytest.mark.parametrize("task_class", CHAIN)
def test_a_failed_fit_keeps_the_figure_and_rejects_the_result(
    task_class, make_backend, sessions, store
):
    store.data[QID] = {
        "readout_frequency": {"value": 7.25, "unit": "GHz"},
        "qubit_frequency": {"value": 5.1, "unit": "GHz"},
        "pi_amplitude": {"value": 0.2, "unit": "a.u."},
        "pi_duration": {"value": 40.0, "unit": "ns"},
    }
    backend = make_backend()
    backend.connect()
    sessions[0].fail_fit = True
    _, result = execute(task_class, backend, store)
    assert result.validation_error is not None
    assert "fit failed" in result.validation_error
    assert result.output_parameters == {}
    assert len(result.figures) == 1


def test_rabi_falls_back_to_the_iq_magnitude_without_a_drawable_fit(make_backend, sessions, store):
    store.data[QID] = {
        "readout_frequency": {"value": 7.25, "unit": "GHz"},
        "qubit_frequency": {"value": 5.1, "unit": "GHz"},
    }
    backend = make_backend()
    backend.connect()
    sessions[0].malformed_rabi_fit = True
    _, result = execute(CheckRabi, backend, store)
    assert result.validation_error is None
    figure = result.figures[0]
    assert [trace.name for trace in figure.data] == ["signal"]
    assert figure.layout.yaxis.title.text == "Signal magnitude (a.u.)"


@pytest.mark.parametrize("container", ["none", "absent"])
@pytest.mark.parametrize("task_class", CHAIN)
def test_missing_fitted_parameters_drop_only_the_fit_curve(
    task_class, container, make_backend, sessions, store
):
    store.data[QID] = {
        "readout_frequency": {"value": 7.25, "unit": "GHz"},
        "qubit_frequency": {"value": 5.1, "unit": "GHz"},
        "pi_amplitude": {"value": 0.2, "unit": "a.u."},
        "pi_duration": {"value": 40.0, "unit": "ns"},
    }
    backend = make_backend()
    backend.connect()
    sessions[0].fitted_parameters_container = container
    _, result = execute(task_class, backend, store)
    assert result.validation_error is None
    assert result.output_parameters
    figure = result.figures[0]
    assert [trace.name for trace in figure.data] == ["signal"]
    if task_class is CheckRabi:
        assert figure.layout.yaxis.title.text == "Signal magnitude (a.u.)"


def test_tasks_reject_another_backend():
    with pytest.raises(TypeError, match="need a QibocalEmulatorBackend"):
        CheckResonatorSpectroscopy().run(object(), QID)  # ty: ignore[invalid-argument-type]


def test_batch_run_is_not_supported():
    assert not CheckT1.supports_batch_run()


@pytest.mark.parametrize(
    ("task_class", "axis"),
    [
        (CheckResonatorSpectroscopy, "frequency_hz"),
        (CheckQubitSpectroscopy, "frequency_hz"),
        (CheckRabi, "amplitude_au"),
        (CheckT1, "delay_ns"),
    ],
)
def test_each_task_exports_its_acquired_data_before_the_fit(make_backend, store, task_class, axis):
    backend = make_backend()
    store.data[QID] = {
        "readout_frequency": {"value": 7.25, "error": None, "unit": "GHz"},
        "qubit_frequency": {"value": 5.1, "error": None, "unit": "GHz"},
        "pi_amplitude": {"value": 0.2, "error": None, "unit": "a.u."},
        "pi_duration": {"value": 40.0, "error": None, "unit": "ns"},
    }
    task = task_class()
    task.resolve_inputs(backend, QID)
    task.prepare_run(backend, QID)

    (raw,) = task.extract_raw_data(backend, QID, task.run(backend, QID))

    assert raw.target == "0"
    assert raw.source_type == f"qibocal.{task_class.protocol}"
    assert raw.data.dtype.kind == "c"
    assert set(raw.axes) == {axis}
    assert raw.data.shape == raw.axes[axis].shape
    assert raw.data.size > 1


def test_a_run_without_one_recorded_target_exports_no_raw_data(make_backend):
    from qdash.plugin_sdk import RunResult
    from qdash_qibocal_emulator.backend import ProtocolOutput

    output = ProtocolOutput(results=None, data=None)

    run_result = RunResult(raw_result=output)

    assert CheckRabi().extract_raw_data(make_backend(), QID, run_result) == []


def test_polar_complex_inverts_qibocal_phase_without_swapping_i_and_q():
    import numpy as np

    from qdash_qibocal_emulator.tasks.base import iq_magnitude, polar_complex

    i = np.array([3.0, -1.5, 0.0])
    q = np.array([4.0, 2.0, -2.5])
    # qibocal.result.phase measures the angle from the Q axis: arctan2(I, Q).
    phase = np.unwrap(np.arctan2(i, q))

    signal = polar_complex(iq_magnitude(i, q), phase)

    np.testing.assert_allclose(signal.real, i, atol=1e-12)
    np.testing.assert_allclose(signal.imag, q, atol=1e-12)
    assert signal[0] == pytest.approx(3 + 4j)
