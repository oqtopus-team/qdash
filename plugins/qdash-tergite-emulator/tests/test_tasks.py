"""The five Tergite tasks, run in order on the fake session like a calibration flow."""

from __future__ import annotations

import math
import threading
from typing import Any

import fake_session
import numpy as np
import pytest

from qdash.plugin_sdk import BaseTask, FigureArtifact, PreFitRawData
from qdash_tergite_emulator.tasks.base import TergiteEmulatorTask
from qdash_tergite_emulator.tasks.one_qubit_coarse import (
    CheckQubitSpectroscopy,
    CheckRabi,
    CheckRamsey,
    CheckResonatorSpectroscopy,
    CheckT1,
)
from qdash_tergite_emulator.tasks.registry import ALL_TASKS, ONE_QUBIT_COARSE_TASKS

QID = "0"
CHAIN = (CheckResonatorSpectroscopy, CheckQubitSpectroscopy, CheckRabi, CheckRamsey, CheckT1)


def execute(task_class, backend, store, qid=QID):
    """Run one task the way TaskExecutor does and publish its outputs to the store."""
    task = task_class()
    task.resolve_inputs(backend, qid)
    task.prepare_run(backend, qid)
    run_result = task.run(backend, qid)
    raw_data = task.extract_raw_data(backend, qid, run_result)
    result = task.postprocess(backend, qid, run_result)
    if result.validation_error is None:
        store.publish(qid, result.output_parameters)
    return task, raw_data, result


def run_chain(backend, store, qid=QID):
    results = {}
    for task_class in CHAIN:
        _, _, result = execute(task_class, backend, store, qid)
        assert result.validation_error is None, (task_class.name, result.validation_error)
        results[task_class.name] = result
    return results


def test_importing_the_tasks_registers_them_under_the_tergite_emulator_backend():
    registered = BaseTask.registry["tergite_emulator"]
    for task_class in CHAIN:
        assert registered[task_class.name] is task_class
        assert task_class.backend == "tergite_emulator"
    assert "" not in registered
    assert TergiteEmulatorTask not in registered.values()


def test_the_registry_lists_every_registered_task_by_category():
    assert ONE_QUBIT_COARSE_TASKS == CHAIN
    assert ALL_TASKS == CHAIN
    assert set(BaseTask.registry["tergite_emulator"].values()) == set(ALL_TASKS)
    for task_class in ONE_QUBIT_COARSE_TASKS:
        assert task_class.__module__.startswith("qdash_tergite_emulator.tasks.one_qubit_coarse.")


def test_each_task_runs_its_tergite_node():
    assert {task.name: task.node for task in CHAIN} == {
        "CheckResonatorSpectroscopy": "resonator_spectroscopy",
        "CheckQubitSpectroscopy": "qubit_01_spectroscopy",
        "CheckRabi": "rabi_oscillations",
        "CheckRamsey": "ramsey_correction",
        "CheckT1": "t1",
    }


def test_the_chain_propagates_parameters_in_qdash_units(make_backend, sessions, store):
    backend = make_backend()

    resonator_task, _, resonator = execute(CheckResonatorSpectroscopy, backend, store)
    readout = resonator.output_parameters["readout_frequency"]
    assert resonator.validation_error is None
    assert readout.value == pytest.approx(6.15)
    assert readout.unit == "GHz"
    assert readout.error == 0.0
    # QDash attaches the execution id; accept() leaves the task's declared outputs unchanged.
    assert resonator_task.output_parameters["readout_frequency"].execution_id == ""
    session = sessions[0]
    # The first task resolves nothing, and its empty inputs still replace the qubit's state.
    assert session.applied == [("q00", {})]
    assert session.runs[-1][:2] == ("resonator_spectroscopy", "q00")

    qubit_task, _, qubit = execute(CheckQubitSpectroscopy, backend, store)
    assert qubit_task.input_parameters["readout_frequency"].value == pytest.approx(6.15)
    assert session.applied[-1] == ("q00", {"clock_freqs:readout": pytest.approx(6.15e9)})
    assert qubit.output_parameters["qubit_frequency"].value == pytest.approx(4.44)
    assert qubit.output_parameters["qubit_frequency"].unit == "GHz"

    _, _, rabi = execute(CheckRabi, backend, store)
    assert session.applied[-1] == (
        "q00",
        {"clock_freqs:readout": pytest.approx(6.15e9), "clock_freqs:f01": pytest.approx(4.44e9)},
    )
    assert rabi.output_parameters["pi_amplitude"].value == pytest.approx(0.5)
    assert rabi.output_parameters["pi_amplitude"].error == pytest.approx(0.01)
    assert rabi.output_parameters["pi_duration"].value == pytest.approx(28.0)
    assert rabi.output_parameters["pi_duration"].unit == "ns"
    # Tergite reports no error for the fixed pulse duration.
    assert rabi.output_parameters["pi_duration"].error is None

    _, _, ramsey = execute(CheckRamsey, backend, store)
    assert session.applied[-1] == (
        "q00",
        {
            "clock_freqs:readout": pytest.approx(6.15e9),
            "clock_freqs:f01": pytest.approx(4.44e9),
            "rxy:amp180": pytest.approx(0.5),
            "rxy:duration": pytest.approx(28e-9),
        },
    )
    refined = ramsey.output_parameters["qubit_frequency"].value
    assert refined == pytest.approx(4.44 + fake_session.RAMSEY_SHIFT_HZ / 1e9)
    assert store.data[QID]["qubit_frequency"]["value"] == refined

    t1_task, _, t1 = execute(CheckT1, backend, store)
    # CheckT1 runs with the qubit frequency CheckRamsey refined.
    assert t1_task.input_parameters["qubit_frequency"].value == pytest.approx(refined)
    assert session.applied[-1][1]["clock_freqs:f01"] == pytest.approx(refined * 1e9)
    assert t1.output_parameters["t1"].value == pytest.approx(60.0)
    assert t1.output_parameters["t1"].unit == "μs"
    assert t1.output_parameters["t1"].error == pytest.approx(0.5)


def test_inputs_stored_in_other_units_are_converted(make_backend, sessions, store):
    store.data[QID] = {
        "readout_frequency": {"value": 6150.0, "unit": "MHz"},
        "qubit_frequency": {"value": 4440.0, "unit": "MHz"},
        "pi_amplitude": {"value": 0.5, "unit": "a.u."},
        "pi_duration": {"value": 0.028, "unit": "us"},
    }
    task, _, result = execute(CheckT1, make_backend(), store)
    assert result.validation_error is None
    assert task.input_parameters["readout_frequency"].value == pytest.approx(6.15)
    assert task.input_parameters["pi_duration"].value == pytest.approx(28.0)
    assert sessions[0].applied[-1][1] == {
        "clock_freqs:readout": pytest.approx(6.15e9),
        "clock_freqs:f01": pytest.approx(4.44e9),
        "rxy:amp180": pytest.approx(0.5),
        "rxy:duration": pytest.approx(28e-9),
    }


@pytest.mark.parametrize("task_class", CHAIN)
def test_every_task_returns_a_png_and_plotly_figure(make_backend, store, task_class):
    backend = make_backend()
    for upstream in CHAIN[: CHAIN.index(task_class)]:
        execute(upstream, backend, store)
    _, _, result = execute(task_class, backend, store)

    [figure] = result.figures
    assert isinstance(figure, FigureArtifact)
    assert figure.png_bytes == fake_session.PNG
    plotly = figure.plotly_json
    assert plotly is not None
    assert plotly["layout"]["title"]["text"].startswith(f"{task_class.name} {QID} (q00")
    assert plotly["data"]
    for trace in plotly["data"]:
        assert trace["type"] == "scatter"
        assert len(trace["x"]) == len(trace["y"]) > 1
        assert all(isinstance(v, float) and math.isfinite(v) for v in trace["y"])


def test_the_figure_draws_every_row_of_a_2d_sweep(make_backend, store):
    backend = make_backend()
    for task_class in CHAIN[:4]:
        execute(task_class, backend, store)
    _, _, t1 = execute(CheckT1, backend, store)
    traces = t1.figures[0].plotly_json["data"]
    assert len(traces) == 5
    assert traces[0]["name"] == "T1_repetitions=0"
    assert t1.figures[0].plotly_json["layout"]["xaxis"]["title"]["text"] == "delays (μs)"
    assert traces[0]["x"][-1] == pytest.approx(360.008)


def test_the_figure_marks_the_fitted_value(make_backend, store):
    _, _, resonator = execute(CheckResonatorSpectroscopy, make_backend(), store)
    layout = resonator.figures[0].plotly_json["layout"]
    assert layout["xaxis"]["title"]["text"] == "ro_frequencies (GHz)"
    assert layout["shapes"][0]["x0"] == pytest.approx(6.15)
    assert layout["annotations"][0]["text"] == "readout_frequency"


def test_without_saved_plots_the_figure_is_plotly_only(make_backend, store):
    _, _, result = execute(CheckResonatorSpectroscopy, make_backend(save_plot=False), store)
    [figure] = result.figures
    assert figure.png_bytes is None
    assert figure.plotly_json is not None


@pytest.mark.parametrize(
    ("task_class", "axes"),
    [
        (CheckResonatorSpectroscopy, {"ro_frequencies": (91,)}),
        (CheckT1, {"T1_repetitions": (5,), "delays": (30,)}),
    ],
)
def test_raw_data_keeps_the_complex_s21_and_its_sweeps(make_backend, store, task_class, axes):
    backend = make_backend()
    for upstream in CHAIN[: CHAIN.index(task_class)]:
        execute(upstream, backend, store)
    _, raw_data, _ = execute(task_class, backend, store)

    [raw] = raw_data
    assert isinstance(raw, PreFitRawData)
    assert raw.target == "q00"
    assert raw.source_type == f"tergite_tuner.{task_class.node}"
    assert np.iscomplexobj(raw.data)
    assert raw.data.shape == tuple(size for shape in axes.values() for size in shape)
    assert {name: values.shape for name, values in raw.axes.items()} == axes


def test_raw_data_saves_as_netcdf(make_backend, store, tmp_path):
    pytest.importorskip("netCDF4")
    _, raw_data, _ = execute(CheckResonatorSpectroscopy, make_backend(), store)
    path = tmp_path / "raw.nc"
    raw_data[0].save_netcdf(path)
    loaded = PreFitRawData.load_netcdf(path)
    np.testing.assert_allclose(loaded.data, raw_data[0].data)
    np.testing.assert_allclose(loaded.axes["ro_frequencies"], raw_data[0].axes["ro_frequencies"])


@pytest.mark.parametrize(
    ("task_class", "missing"),
    [
        (CheckQubitSpectroscopy, "'readout_frequency'"),
        (CheckRabi, "'readout_frequency', 'qubit_frequency'"),
        (CheckT1, "'readout_frequency', 'qubit_frequency', 'pi_amplitude', 'pi_duration'"),
    ],
)
def test_a_task_without_its_upstream_calibration_fails_before_running(
    make_backend, sessions, store, task_class, missing
):
    task = task_class()
    with pytest.raises(ValueError, match=f"Required input parameter {missing} was not found"):
        task.resolve_inputs(make_backend(), QID)
    assert sessions == []


def test_stored_inputs_survive_a_missing_required_input(make_backend, sessions, store):
    # QDash applies input overrides after a failed resolve_inputs; an override may supply only
    # qubit_frequency, so the stored readout_frequency must already be resolved.
    store.data[QID] = {"readout_frequency": {"value": 6150.0, "unit": "MHz", "task_id": "t-1"}}
    task = CheckRabi()
    with pytest.raises(ValueError, match="Required input parameter 'qubit_frequency' was not"):
        task.resolve_inputs(make_backend(), QID)
    readout = task.input_parameters["readout_frequency"]
    assert readout.value == pytest.approx(6.15)
    assert readout.unit == "GHz"
    assert readout.task_id == "t-1"
    assert task.input_parameters["qubit_frequency"].value is None

    # With the override in place, the task runs on both values.
    task.input_parameters["qubit_frequency"].value = 4.44
    backend = make_backend()
    task.prepare_run(backend, QID)
    task.run(backend, QID)
    assert sessions[-1].runs[-1][2] == {
        "rxy:duration": pytest.approx(28e-9),
        "clock_freqs:readout": pytest.approx(6.15e9),
        "clock_freqs:f01": pytest.approx(4.44e9),
    }


def test_prepare_run_validates_without_applying(make_backend, sessions):
    backend = make_backend()
    backend.connect()
    task = CheckQubitSpectroscopy()
    task.input_parameters["readout_frequency"].value = 6.15
    task.prepare_run(backend, QID)
    assert sessions[0].applied == []

    task.input_parameters["readout_frequency"].value = math.nan
    with pytest.raises(ValueError, match="must be finite"):
        task.prepare_run(backend, QID)


def test_concurrent_tasks_on_one_qubit_run_with_their_own_inputs(make_backend, sessions):
    backend = make_backend()
    backend.connect()
    sessions[0].delay = 0.01
    readouts = {"a": 6.15, "b": 6.25}
    tasks = {}
    for label, readout in readouts.items():
        tasks[label] = CheckQubitSpectroscopy()
        tasks[label].input_parameters["readout_frequency"].value = readout
    # Both tasks prepare before either runs: the interleaving where applying in prepare_run
    # would let the second task's inputs replace the first's.
    prepared = threading.Barrier(len(tasks))
    outputs: dict[str, Any] = {}
    errors: list[Exception] = []

    def run(label: str) -> None:
        try:
            tasks[label].prepare_run(backend, QID)
            prepared.wait()
            outputs[label] = tasks[label].run(backend, QID).raw_result
        except Exception as e:
            errors.append(e)

    threads = [threading.Thread(target=run, args=(label,)) for label in tasks]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    for label, readout in readouts.items():
        assert outputs[label].transmon_result["clock_freqs:readout"] == pytest.approx(readout * 1e9)
    assert sorted(run[2]["clock_freqs:readout"] for run in sessions[0].runs) == pytest.approx(
        [6.15e9, 6.25e9]
    )
    assert sessions[0].tracker.max_active == 1


def test_rabi_rejects_a_result_without_the_pulse_duration(make_backend, sessions, store):
    # The runtime adds Tergite's default duration when nothing set it; without one, the
    # Rabi result cannot record pi_duration and is rejected.
    backend = make_backend()
    for task_class in CHAIN[:2]:
        execute(task_class, backend, store)
    sessions[0].device_rxy_duration = None
    _, _, rabi = execute(CheckRabi, backend, store)
    assert "stored no rxy:duration" in rabi.validation_error


def test_a_node_that_cannot_compile_raises(make_backend):
    backend = make_backend()
    task = CheckRabi()
    # Skipping resolve_inputs leaves no applied readout or qubit frequency, as Tergite would see.
    task.prepare_run(backend, QID)
    with pytest.raises(ValueError, match="undefined"):
        task.run(backend, QID)


@pytest.mark.parametrize("status", ["not_calibrated", None])
def test_a_node_that_did_not_calibrate_rejects_the_result(make_backend, sessions, store, status):
    backend = make_backend()
    backend.connect()
    sessions[0].status = status
    _, raw_data, result = execute(CheckResonatorSpectroscopy, backend, store)

    expected = status or "no calibration status"
    assert result.validation_error == (
        f"CheckResonatorSpectroscopy failed for qid=0: Tergite node resonator_spectroscopy "
        f"reported {expected} for q00"
    )
    assert result.output_parameters == {}
    # The figure and raw data are still kept for inspection.
    assert isinstance(result.figures[0], FigureArtifact)
    assert raw_data
    assert QID not in store.data


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"clock_freqs:readout": None}, "stored no clock_freqs:readout"),
        ({"clock_freqs:readout": math.nan}, "stored clock_freqs:readout=nan"),
        ({"clock_freqs:readout": math.inf}, "stored clock_freqs:readout=inf"),
        ({"clock_freqs:readout": True}, "stored clock_freqs:readout=True"),
        ({"clock_freqs:readout": -6.1e9}, "non-positive clock_freqs:readout"),
        ({"clock_freqs:readout": 0.0}, "non-positive clock_freqs:readout"),
    ],
)
def test_an_unusable_fit_rejects_the_result(make_backend, sessions, store, override, message):
    backend = make_backend()
    backend.connect()
    sessions[0].overrides = override
    _, _, result = execute(CheckResonatorSpectroscopy, backend, store)
    assert result.validation_error is not None
    assert message in result.validation_error
    assert result.output_parameters == {}


def test_an_unusable_t1_rejects_the_result(make_backend, sessions, store):
    backend = make_backend()
    run_chain(backend, store)
    sessions[0].overrides = {"t1_time": math.nan}
    _, _, result = execute(CheckT1, backend, store)
    assert "stored t1_time=nan" in result.validation_error
    # The rejected run leaves the earlier T1 in place.
    assert store.data[QID]["t1"]["value"] == pytest.approx(60.0)


def test_a_non_finite_fit_error_is_dropped(make_backend, sessions, store):
    backend = make_backend()
    backend.connect()
    sessions[0].overrides = {"clock_freqs:readout_error": math.nan}
    _, _, result = execute(CheckResonatorSpectroscopy, backend, store)
    assert result.validation_error is None
    assert result.output_parameters["readout_frequency"].error is None


def test_qubits_are_calibrated_independently(make_backend, sessions, store):
    backend = make_backend()
    run_chain(backend, store, qid="0")
    run_chain(backend, store, qid="6")
    targets = {target for _, target, _ in sessions[0].runs}
    assert targets == {"q00", "q06"}
    assert store.data["6"]["t1"]["value"] == pytest.approx(60.0)


def test_tasks_refuse_another_backend():
    class Other:
        pass

    with pytest.raises(TypeError, match="need a TergiteEmulatorBackend"):
        CheckResonatorSpectroscopy().run(Other(), QID)  # ty: ignore[invalid-argument-type]


def test_batch_execution_is_not_supported():
    assert CheckT1().batch_runner is None
    assert not CheckT1.supports_batch_run()
