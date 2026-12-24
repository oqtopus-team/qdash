"""The tasks run in both modes, keep provenance, use stored inputs, and reject bad fits."""

from __future__ import annotations

import numpy as np
import pytest
from helpers import StoredCalibration, execute

from qdash.plugin_sdk import FigureArtifact, PreFitRawData
from qdash_laboneq.backend import ExperimentRequest, LabOneQConfigError
from qdash_laboneq.backend.replay import (
    PI_AMPLITUDE_SCALE,
    QUBIT_OFFSET_HZ,
    RESONATOR_OFFSET_HZ,
    SyntheticResponse,
)
from qdash_laboneq.tasks.one_qubit_coarse import (
    CheckRabi,
    CheckRamsey,
    CheckResonatorSpectroscopy,
    CheckT1,
)
from qdash_laboneq.tasks.registry import ALL_TASKS


@pytest.fixture
def emulated(make_backend):
    backend = make_backend("emulation")
    yield backend
    backend.disconnect()


@pytest.fixture
def hardware(make_backend):
    backend = make_backend("hardware")
    yield backend
    backend.disconnect()


def test_the_tasks_run_in_bring_up_order() -> None:
    assert [task.name for task in ALL_TASKS] == [
        "CheckResonatorSpectroscopy",
        "CheckQubitSpectroscopy",
        "CheckRabi",
        "CheckT1",
        "CheckRamsey",
    ]


def test_emulated_results_recover_the_model_and_are_tagged(emulated) -> None:
    values = {}
    for task_cls in ALL_TASKS:
        _run, raw, post = execute(task_cls(), emulated)
        assert post.validation_error is None, post.validation_error
        assert [w.code for w in post.warnings] == ["emulated_data"]
        assert "deterministic model" in post.warnings[0].message
        assert raw[0].source_type.endswith(".emulation_synthetic")
        [figure] = post.figures
        assert isinstance(figure, FigureArtifact)
        assert figure.plotly_json is not None
        assert "[emulation: synthetic data]" in figure.plotly_json["layout"]["title"]["text"]
        values.update({k: v.value for k, v in post.output_parameters.items()})
        assert post.quality_metrics["r2"] > task_cls.r2_threshold
    assert values["readout_frequency"] == pytest.approx(
        (7.1e9 + RESONATOR_OFFSET_HZ) / 1e9, abs=2e-5
    )
    assert values["qubit_frequency"] == pytest.approx((5.0e9 + QUBIT_OFFSET_HZ) / 1e9, abs=2e-5)
    assert values["pi_amplitude"] == pytest.approx(0.5 * PI_AMPLITUDE_SCALE, rel=0.02)
    assert values["hpi_amplitude"] == pytest.approx(0.25 * PI_AMPLITUDE_SCALE, rel=0.03)
    assert values["t1"] == pytest.approx(40, rel=0.05)
    assert values["t2_star"] == pytest.approx(15, rel=0.1)
    assert values["ramsey_frequency"] == pytest.approx(1.0 - QUBIT_OFFSET_HZ / 1e6, rel=0.01)


def test_hardware_results_carry_no_emulation_tag(hardware, lab) -> None:
    for task_cls in ALL_TASKS:
        run, raw, post = execute(task_cls(), hardware)
        assert post.validation_error is None, post.validation_error
        assert post.warnings == []
        assert run.raw_result.origin == "hardware"
        assert all(artifact.source_type.endswith(".hardware") for artifact in raw)
        title = post.figures[0].plotly_json["layout"]["title"]["text"]
        assert "emulation" not in title
    assert t1_of(hardware) == pytest.approx(25, rel=0.05)
    assert all(connect["do_emulation"] is False for connect in lab.connects)


def t1_of(backend) -> float:
    _, _, post = execute(CheckT1(), backend)
    value = post.output_parameters["t1"].value
    assert isinstance(value, float)
    return value


def test_raw_data_hold_the_complex_result_and_calibration_traces(emulated, tmp_path) -> None:
    run, raw, _ = execute(CheckRabi(), emulated, qid="1")
    result, traces = raw
    assert isinstance(result, PreFitRawData)
    assert result.target == "q1"
    assert result.source_type == "laboneq.amplitude_rabi.emulation_synthetic"
    assert np.iscomplexobj(result.data)
    np.testing.assert_array_equal(result.axes["amplitude"], run.raw_result.request.sweep)
    assert traces.source_type == "laboneq.amplitude_rabi.cal_traces[e,g].emulation_synthetic"
    assert traces.data.shape == (2,)
    pytest.importorskip("netCDF4")
    loaded = PreFitRawData.load_netcdf(result.save_netcdf(tmp_path / "rabi.nc"))
    np.testing.assert_allclose(loaded.data, result.data)


def test_stored_values_override_the_baseline_for_one_experiment_only(make_backend, lab) -> None:
    backend = make_backend("hardware")
    backend.bind_calibration_data_provider(
        StoredCalibration(
            {
                "0": {
                    "readout_frequency": {"value": 7.0997, "unit": "GHz"},
                    "qubit_frequency": {"value": 5.00015, "unit": "GHz"},
                    "pi_amplitude": {"value": 0.42, "unit": "a.u."},
                }
            }
        )
    )
    run, _, _ = execute(CheckT1(), backend)
    request = run.raw_result.request
    assert request.temporary_parameters == {
        "readout_resonator_frequency": pytest.approx(7.0997e9),
        "resonance_frequency_ge": pytest.approx(5.00015e9),
        "ge_drive_amplitude_pi": 0.42,
    }
    [experiment] = lab.experiments
    assert experiment.qubit.parameters.ge_drive_amplitude_pi == 0.42
    # The baseline the backend loaded is unchanged.
    assert backend.baseline("q0").parameters["ge_drive_amplitude_pi"] == 0.5
    backend.disconnect()


def test_a_stored_input_that_overflows_in_native_units_is_refused(make_backend, lab) -> None:
    backend = make_backend("hardware")
    backend.bind_calibration_data_provider(
        StoredCalibration({"0": {"qubit_frequency": {"value": 1e308, "unit": "GHz"}}})
    )
    task = CheckRabi()
    task.resolve_inputs(backend, "0")
    with pytest.raises(ValueError, match="out of range"):
        task.prepare_run(backend, "0")
    assert lab.experiments == []
    backend.disconnect()


def test_ramsey_refines_the_frequency_around_the_stored_drive(make_backend) -> None:
    backend = make_backend("emulation")
    true_frequency = 5.0e9 + QUBIT_OFFSET_HZ
    backend.bind_calibration_data_provider(
        StoredCalibration(
            {"0": {"qubit_frequency": {"value": true_frequency / 1e9, "unit": "GHz"}}}
        )
    )
    _, _, post = execute(CheckRamsey(), backend)
    assert post.validation_error is None
    assert post.output_parameters["ramsey_frequency"].value == pytest.approx(1.0, rel=0.01)
    assert post.output_parameters["qubit_frequency"].value == pytest.approx(
        true_frequency / 1e9, abs=2e-5
    )
    backend.disconnect()


@pytest.mark.parametrize(
    ("task_cls", "run_parameter", "value", "message"),
    [
        (CheckRabi, "amplitude_range", (0.0, 1.5, 11), "within \\[0, 1\\]"),
        (CheckT1, "delay_range", (-100, 1_000, 11), "must not be negative"),
        (CheckRamsey, "detuning", 50e6, "Nyquist"),
        (CheckRamsey, "count", 0, "positive integer"),
        (CheckResonatorSpectroscopy, "detuning_range", (5, 6, 1), "two increasing points"),
    ],
)
def test_invalid_run_parameters_fail_before_the_setup_is_claimed(
    emulated, lab, task_cls, run_parameter, value, message
) -> None:
    task = task_cls()
    task.run_parameters[run_parameter].value = value
    task.resolve_inputs(emulated, "0")
    with pytest.raises(ValueError, match=message):
        task.prepare_run(emulated, "0")
    assert lab.experiments == []


def test_ramsey_refuses_a_detuning_the_fringe_fit_cannot_resolve(emulated, lab) -> None:
    from qdash_laboneq.analysis.fitting import oscillation_frequency_range

    # A short first step would allow 62.5 MHz by the smallest step, but the fit searches only
    # up to the Nyquist frequency of the mean step: 525 kHz on this grid.
    delays: list[float] = [0, 8, *range(1_000, 20_001, 1_000)]
    _, highest = oscillation_frequency_range(np.asarray(delays) * 1e-9)
    assert highest == pytest.approx(525e3)
    task = CheckRamsey()
    task.run_parameters["delay_range"].value_type = "list"
    task.run_parameters["delay_range"].value = delays
    task.run_parameters["detuning"].value = 1.4e6
    task.resolve_inputs(emulated, "0")
    with pytest.raises(ValueError, match="Nyquist frequency of the mean delay step"):
        task.prepare_run(emulated, "0")
    task.run_parameters["detuning"].value = 400e3
    task.prepare_run(emulated, "0")
    assert lab.experiments == []


def test_an_unknown_qubit_fails_in_prepare_run(emulated) -> None:
    with pytest.raises(LabOneQConfigError, match="qubit_map"):
        CheckT1().prepare_run(emulated, "9")


def test_the_tasks_refuse_another_backend() -> None:
    with pytest.raises(TypeError, match="need a LabOneQBackend"):
        CheckT1().laboneq_backend(object())  # ty: ignore[invalid-argument-type]


@pytest.mark.parametrize(
    ("behavior", "message"),
    [("noise", "R²="), ("nan", "NaN or infinite"), ("flat", "no variation")],
)
@pytest.mark.parametrize("task_cls", [CheckT1, CheckResonatorSpectroscopy, CheckRabi])
def test_bad_data_are_rejected_but_raw_data_figures_and_provenance_are_kept(
    make_backend, monkeypatch, task_cls, behavior, message
) -> None:
    original = SyntheticResponse._signal

    def broken(self, request: ExperimentRequest, element) -> np.ndarray:
        clean = original(self, request, element)
        rng = np.random.default_rng(1)
        if behavior == "noise":
            return rng.normal(0.0, 1.0, clean.size) + 1j * rng.normal(0.0, 1.0, clean.size)
        if behavior == "flat":
            return np.full(clean.size, 0.5 + 0.5j)
        clean = clean.copy()
        clean[clean.size // 2] = np.nan
        return clean

    monkeypatch.setattr(SyntheticResponse, "_signal", broken)
    if behavior == "flat":
        monkeypatch.setattr("qdash_laboneq.backend.replay.NOISE", 0.0)
    backend = make_backend("emulation")
    task = task_cls()
    _, raw, post = execute(task, backend)
    backend.disconnect()

    assert post.validation_error is not None
    assert message in post.validation_error
    assert "qid=0" in post.validation_error
    assert post.output_parameters == {}
    if behavior == "noise":
        assert post.quality_metrics["r2"] <= task.r2_threshold
    assert [w.code for w in post.warnings] == ["emulated_data"]
    assert isinstance(post.figures[0], FigureArtifact)
    assert raw and raw[0].source_type.endswith(".emulation_synthetic")
