"""Offline tests for the two-stage Ramsey task."""

from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest
from qubex.analysis import FitResult, FitStatus
from qubex.experiment.models.experiment_result import SweepData
from qubex.experiment.models.rabi_param import RabiParam
from qxpulse import FlatTop

from qdash.plugin_sdk import InputParameterModel, PreFitRawData
from qdash_qubex.tasks import CheckAdaptiveRamsey
from qdash_qubex.tasks.one_qubit_coarse import check_adaptive_ramsey

LABEL = "Q00"


@pytest.fixture
def setup_ramsey():
    task = CheckAdaptiveRamsey()
    task.input_parameters["control_frequency"] = InputParameterModel(value=5.0, unit="GHz")
    task.input_parameters["readout_amplitude"] = InputParameterModel(value=0.2)
    hpi = FlatTop(duration=32, amplitude=0.25, tau=12)
    rabi = RabiParam(
        target=LABEL,
        amplitude=1.0,
        frequency=0.01,
        phase=0.0,
        offset=0.0,
        noise=0.0,
        angle=0.0,
        distance=0.0,
        r2=1.0,
        reference_phase=0.0,
    )
    exp = SimpleNamespace(
        get_qubit_label=Mock(return_value=LABEL),
        get_hpi_pulse=Mock(return_value=hpi),
        validate_rabi_params=Mock(),
        measurement=SimpleNamespace(sampling_period=4.0),
        params=SimpleNamespace(readout_amplitude={LABEL: 0.1}),
    )

    def acquire(**kwargs):
        (label,) = kwargs["frequencies"]
        assert exp.params.readout_amplitude[label] == 0.2
        delays = kwargs["sweep_range"]
        is_coarse = delays[-1] == 10_000
        frequency, phase, tau = (
            (0.0009, np.pi / 2, 18_000)
            if is_coarse
            else (
                0.00021,
                -np.pi / 2,
                32_000,
            )
        )
        signal = np.exp(-delays / tau) * np.cos(2 * np.pi * frequency * delays + phase)
        data = SweepData(target=label, data=1j * signal, sweep_range=delays, rabi_param=rabi)
        return SimpleNamespace(data={label: data})

    exp.sweep_parameter = Mock(side_effect=acquire)
    return task, exp, Mock(get_instance=Mock(return_value=exp))


def test_refines_the_reference_and_keeps_both_sweeps(setup_ramsey):
    task, exp, backend = setup_ramsey

    run = task.run(backend, "0")
    result = task.postprocess(backend, "run-id", run, "0")

    coarse, fine = (call.kwargs for call in exp.sweep_parameter.call_args_list)
    np.testing.assert_array_equal(coarse["sweep_range"], np.arange(0, 10_001, 100))
    np.testing.assert_array_equal(fine["sweep_range"], np.arange(0, 50_001, 500))
    for sweep in (coarse, fine):
        assert sweep["n_shots"] == 1024
        assert sweep["shot_interval"] == 153_600
        assert sweep["plot"] is False
        schedule = sweep["sequence"](500)
        x90, delay, y90 = schedule.get_sequence(LABEL).flattened_elements
        assert delay.duration == 500
        np.testing.assert_allclose(y90.values, -1j * x90.values, atol=1e-12)
    assert coarse["frequencies"][LABEL] == pytest.approx(5.001)
    assert fine["frequencies"][LABEL] == pytest.approx(5.0021, abs=1e-8)
    assert exp.params.readout_amplitude == {LABEL: 0.1}
    assert result.validation_error is None
    assert not result.warnings
    assert result.output_parameters["qubit_frequency"].value == pytest.approx(5.00189, abs=1e-8)
    assert result.output_parameters["ramsey_frequency"].value == pytest.approx(0.21)
    assert result.output_parameters["t2_star"].value == pytest.approx(32.0)
    assert result.quality_metrics["r2"] == pytest.approx(1.0)
    assert [len(figure.data) for figure in result.figures] == [2, 2]
    assert "Fine Ramsey · selected" in result.figures[-1].layout.title.text
    raw_coarse, raw_fine = task.extract_raw_data(run)
    np.testing.assert_array_equal(raw_coarse.axes["delay_ns"], coarse["sweep_range"])
    np.testing.assert_array_equal(raw_fine.axes["delay_ns"], fine["sweep_range"])


@pytest.mark.parametrize("fine_failure", [None, "empty", "partial"])
def test_batch_uses_each_qubits_reference_and_keeps_its_sweeps(
    setup_ramsey, monkeypatch, fine_failure
):
    task, exp, backend = setup_ramsey
    exp.get_qubit_label.side_effect = lambda qid: f"Q{qid:02d}"
    exp.params.readout_amplitude["Q04"] = 0.3
    backend.ensure_mux_mapping_compatible = None
    backend.config = {"project_id": "project", "chip_id": "chip"}
    control_frequencies = {"0": 5.0, "4": 5.02}

    def stored_calibration(qid):
        values = {"control_frequency": control_frequencies[qid], "readout_amplitude": 0.2}
        return {
            name: {"value": values.get(name, 1.0), "unit": spec.unit}
            for name, spec in task.input_spec.items()
        }

    backend.get_qubit_calibration_data.side_effect = stored_calibration
    monkeypatch.setattr(task, "prepare_run", Mock())
    runner = task.batch_runner
    qids = list(control_frequencies)

    if fine_failure is not None:
        acquire = exp.sweep_parameter.side_effect

        def drop_fine_sweep(**kwargs):
            if exp.sweep_parameter.call_count != 2:
                return acquire(**kwargs)
            if fine_failure == "empty":
                return SimpleNamespace(data={})
            result = acquire(**kwargs)
            result.data[LABEL].data = np.delete(result.data[LABEL].data, 10)
            return result

        exp.sweep_parameter.side_effect = drop_fine_sweep

    batch = runner.run(backend, qids)

    drives = [call.kwargs["frequencies"] for call in exp.sweep_parameter.call_args_list]
    assert drives == [
        {"Q00": pytest.approx(5.001)},
        {"Q00": pytest.approx(5.0021)},
        {"Q04": pytest.approx(5.021)},
        {"Q04": pytest.approx(5.0221)},
    ]
    artifacts = runner.extract_raw_data(backend, batch, qids)
    assert artifacts is not None
    assert {qid: [item.target for item in data] for qid, data in artifacts.items()} == {
        "0": ["Q00"] if fine_failure == "empty" else ["Q00", "Q00"],
        "4": ["Q04", "Q04"],
    }
    for qid, coarse_frequency in control_frequencies.items():
        result = runner.postprocess(backend, "run-id", batch, qid)
        assert result is not None
        if qid == "0" and fine_failure is not None:
            assert result.validation_error is not None
            assert "Fine Ramsey" in result.validation_error
            assert all(parameter.value is None for parameter in result.output_parameters.values())
            assert len(result.figures) == 1
            assert "selected" not in result.figures[0].layout.title.text
            continue
        assert result.validation_error is None
        assert result.output_parameters["qubit_frequency"].value == pytest.approx(
            coarse_frequency + 0.00189
        )
        assert len(result.figures) == 2
    if fine_failure == "partial":
        assert artifacts["0"][-1].source_type == "qubex.adaptive_ramsey.fine.incomplete"
        assert artifacts["0"][-1].axes == {}
    assert exp.params.readout_amplitude == {"Q00": 0.1, "Q04": 0.3}


@pytest.mark.parametrize("failure", ["failed", "exception", "low_r2", "nonfinite"])
def test_rejected_fine_sweep_leaves_coarse_result_and_both_figures(
    setup_ramsey, monkeypatch, failure
):
    task, _, backend = setup_ramsey
    coarse_fit = FitResult(
        FitStatus.SUCCESS, data={"f": 0.0009, "phi": 1.0, "tau": 15_000, "r2": 0.98}
    )
    fine_outcome = {
        "failed": FitResult(FitStatus.ERROR, message="Did not converge"),
        "exception": ValueError("Bad initial fit parameters"),
        "low_r2": FitResult(
            FitStatus.SUCCESS, data={"f": 0.0002, "phi": -1.0, "tau": 30_000, "r2": 0.7}
        ),
        "nonfinite": FitResult(
            FitStatus.SUCCESS, data={"f": np.nan, "phi": -1.0, "tau": 30_000, "r2": 0.9}
        ),
    }
    monkeypatch.setattr(
        check_adaptive_ramsey.fitting,
        "fit_ramsey",
        Mock(side_effect=[coarse_fit, fine_outcome[failure]]),
    )

    run = task.run(backend, "0")
    result = task.postprocess(backend, "run-id", run, "0")

    assert result.validation_error is None
    assert result.output_parameters["qubit_frequency"].value == pytest.approx(5.0019)
    assert result.output_parameters["ramsey_frequency"].value == pytest.approx(0.9)
    assert result.output_parameters["t2_star"].value == pytest.approx(15.0)
    assert result.quality_metrics == {"r2": 0.98}
    assert [warning.code for warning in result.warnings] == ["fine_ramsey_fallback"]
    assert "Fine Ramsey · rejected" in result.figures[-1].layout.title.text
    assert len(result.figures[-1].data[0].y) == 101
    assert len(task.extract_raw_data(run)) == 2


def test_failed_coarse_fit_keeps_data_and_skips_the_fine_sweep(setup_ramsey, monkeypatch):
    task, exp, backend = setup_ramsey
    monkeypatch.setattr(
        check_adaptive_ramsey.fitting,
        "fit_ramsey",
        Mock(return_value=FitResult(FitStatus.ERROR, message="Did not converge")),
    )

    run = task.run(backend, "0")
    result = task.postprocess(backend, "run-id", run, "0")

    exp.sweep_parameter.assert_called_once()
    assert result.validation_error and "Did not converge" in result.validation_error
    assert all(parameter.value is None for parameter in result.output_parameters.values())
    assert len(result.figures) == 1
    assert len(result.figures[0].data[0].y) == 101
    assert len(task.extract_raw_data(run)) == 1


def test_missing_uncertainty_does_not_reject_a_valid_fit(setup_ramsey, monkeypatch):
    task, _, backend = setup_ramsey
    fit = FitResult(
        FitStatus.SUCCESS,
        data={
            "f": 0.0002,
            "phi": -1.0,
            "tau": 30_000,
            "r2": 0.9,
            "f_err": 0.00001,
            "tau_err": None,
        },
    )
    monkeypatch.setattr(check_adaptive_ramsey.fitting, "fit_ramsey", Mock(return_value=fit))

    run = task.run(backend, "0")
    result = task.postprocess(backend, "run-id", run, "0")

    assert result.validation_error is None
    assert not result.warnings
    assert result.output_parameters["ramsey_frequency"].error == pytest.approx(0.01)
    assert result.output_parameters["t2_star"].error is None


@pytest.mark.parametrize(
    ("failure", "message"),
    [
        ("empty", "returned no data"),
        ("missing_point", "one IQ value for each delay"),
    ],
)
def test_incomplete_fine_acquisition_fails_without_losing_coarse_data(
    setup_ramsey, failure, message, tmp_path
):
    task, exp, backend = setup_ramsey
    acquire = exp.sweep_parameter.side_effect
    partial_iq = None

    def fail_on_fine_sweep(**kwargs):
        nonlocal partial_iq
        if exp.sweep_parameter.call_count == 1:
            return acquire(**kwargs)
        if failure == "empty":
            return SimpleNamespace(data={})
        result = acquire(**kwargs)
        partial_iq = np.delete(result.data[LABEL].data, 10)
        result.data[LABEL].data = partial_iq
        return result

    exp.sweep_parameter.side_effect = fail_on_fine_sweep

    run = task.run(backend, "0")
    result = task.postprocess(backend, "run-id", run, "0")

    assert result.validation_error is not None
    assert message in result.validation_error
    assert all(parameter.value is None for parameter in result.output_parameters.values())
    assert len(result.figures) == 1
    artifacts = task.extract_raw_data(run)
    assert "delay_ns" in artifacts[0].axes
    if failure == "missing_point":
        assert len(artifacts) == 2
        partial = PreFitRawData.load_netcdf(artifacts[1].save_netcdf(tmp_path / "partial.nc"))
        assert partial.source_type == "qubex.adaptive_ramsey.fine.incomplete"
        assert partial.axes == {}
        np.testing.assert_array_equal(partial.data, partial_iq)
    else:
        assert len(artifacts) == 1
    assert exp.sweep_parameter.call_count == 2
    assert exp.params.readout_amplitude == {LABEL: 0.1}


def test_incomplete_acquisition_keeps_failure_reason_if_artifact_building_fails(
    setup_ramsey, monkeypatch
):
    task, exp, backend = setup_ramsey
    acquire = exp.sweep_parameter.side_effect

    def drop_capture(**kwargs):
        result = acquire(**kwargs)
        result.data[LABEL].data = result.data[LABEL].data[:-1]
        return result

    exp.sweep_parameter.side_effect = drop_capture
    make_artifact = Mock(side_effect=ValueError("Cannot encode IQ"))
    monkeypatch.setattr(check_adaptive_ramsey, "scan_raw_data", make_artifact)

    run = task.run(backend, "0")
    exp.sweep_parameter.assert_called_once()
    make_artifact.assert_not_called()
    with pytest.raises(ValueError, match="Cannot encode IQ"):
        task.extract_raw_data(run)
    result = task.postprocess(backend, "run-id", run, "0")

    assert result.validation_error is not None
    assert "Coarse Ramsey on Q00 requires one IQ value for each delay" in result.validation_error
    assert not result.figures


def test_empty_coarse_acquisition_fails_without_starting_fine_sweep(setup_ramsey):
    task, exp, backend = setup_ramsey
    exp.sweep_parameter.side_effect = None
    exp.sweep_parameter.return_value = SimpleNamespace(data={})

    run = task.run(backend, "0")
    result = task.postprocess(backend, "run-id", run, "0")

    exp.sweep_parameter.assert_called_once()
    assert result.validation_error == "Coarse Ramsey returned no data for Q00"
    assert not result.figures
    assert not task.extract_raw_data(run)


def test_fine_hardware_error_propagates_and_restores_readout_amplitude(setup_ramsey):
    task, exp, backend = setup_ramsey
    acquire = exp.sweep_parameter.side_effect

    def fail_on_fine_sweep(**kwargs):
        if exp.sweep_parameter.call_count == 2:
            raise RuntimeError("Acquisition failed")
        return acquire(**kwargs)

    exp.sweep_parameter.side_effect = fail_on_fine_sweep

    with pytest.raises(RuntimeError, match="Acquisition failed"):
        task.run(backend, "0")

    assert exp.sweep_parameter.call_count == 2
    assert exp.params.readout_amplitude == {LABEL: 0.1}
