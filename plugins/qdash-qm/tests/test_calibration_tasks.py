"""Qubit spectroscopy, Rabi, Ramsey, echo, and readout tasks on the offline runner.

Each test drives the task runner's steps and checks the stored outputs against the values the
fake cluster synthesized, and that data the fits cannot trust are rejected without storing
anything while the raw data and figures are kept.
"""

from __future__ import annotations

import numpy as np
import pytest
from fake_runner import (
    PULSE_AMPLITUDE,
    QUBIT_DETUNING_HZ,
    QUBIT_LINE_OFFSET_HZ,
    QUBIT_RF_HZ,
    TRUE_PI_SCALE,
    TRUE_T2_ECHO_NS,
    TRUE_T2_STAR_NS,
)
from task_helpers import StoredCalibration, execute

from qdash.plugin_sdk import FigureArtifact, PreFitRawData
from qdash_qm.tasks.measurement import ReadoutClassification
from qdash_qm.tasks.one_qubit_coarse import (
    CheckQubitSpectroscopy,
    CheckRabi,
    CheckRamsey,
    CheckT2Echo,
)

AVERAGED_TASKS = (CheckQubitSpectroscopy, CheckRabi, CheckRamsey, CheckT2Echo)


@pytest.fixture
def backend(make_backend):
    backend = make_backend()
    backend.connect()
    yield backend
    backend.disconnect()


def test_qubit_spectroscopy_stores_the_qubit_frequency_in_ghz(backend, cluster):
    _, raw, post = execute(CheckQubitSpectroscopy(), backend)

    [request] = cluster.runs
    assert request.name == "qm.qua.qubit_spectroscopy"
    assert request.points == 50
    assert request.parameters["drive_operation"] == "saturation"
    assert post.validation_error is None
    qubit = post.output_parameters["qubit_frequency"]
    assert qubit.unit == "GHz"
    assert qubit.value == pytest.approx((QUBIT_RF_HZ + QUBIT_LINE_OFFSET_HZ) / 1e9, abs=2e-5)
    assert qubit.error is not None
    assert set(post.quality_metrics) == {"r2"}
    [artifact] = raw
    assert set(artifact.axes) == {"detuning_hz", "frequency_hz"}
    np.testing.assert_allclose(
        artifact.axes["frequency_hz"], QUBIT_RF_HZ + artifact.axes["detuning_hz"]
    )


def test_rabi_stores_the_pi_scale_and_the_amplitude_it_implies(backend, cluster):
    _, raw, post = execute(CheckRabi(), backend)

    [request] = cluster.runs
    assert request.name == "qm.qua.power_rabi"
    assert request.points == 41
    assert post.validation_error is None
    outputs = post.output_parameters
    assert outputs["pi_scale"].value == pytest.approx(TRUE_PI_SCALE, rel=0.01)
    assert outputs["pi_amplitude"].value == pytest.approx(PULSE_AMPLITUDE * TRUE_PI_SCALE, rel=0.01)
    assert outputs["pi_amplitude"].unit == "a.u."
    assert outputs["rabi_amplitude"].value == pytest.approx(0.4, rel=0.05)
    for key in ("pi_scale", "pi_amplitude", "rabi_amplitude"):
        assert outputs[key].error is not None
    [artifact] = raw
    assert set(artifact.axes) == {"amplitude_scale"}


def test_rabi_rejects_a_pi_rotation_beyond_the_sweep(backend):
    # The sweep stops before the pi rotation at 0.83.
    task = CheckRabi(
        {"run": {"amplitude_range": {"value": [0.0, 0.6, 31], "value_type": "np.linspace"}}}
    )
    _, _, post = execute(task, backend)
    assert post.validation_error is not None
    assert "outside the swept amplitude scales" in post.validation_error
    assert post.output_parameters == {}
    # The fit itself held; its R² is kept with the rejected result.
    assert post.quality_metrics["r2"] > task.r2_threshold


def test_rabi_rejects_a_pi_rotation_below_the_sweep(backend):
    # The sweep starts above the pi rotation at 0.83.
    task = CheckRabi(
        {"run": {"amplitude_range": {"value": [1.0, 1.99, 41], "value_type": "np.linspace"}}}
    )
    _, _, post = execute(task, backend)
    assert post.validation_error is not None
    assert "outside the swept amplitude scales" in post.validation_error
    assert post.output_parameters == {}


def test_ramsey_recovers_the_signed_qubit_offset_and_t2_star(backend, cluster):
    _, raw, post = execute(CheckRamsey(), backend)

    [request] = cluster.runs
    assert request.name == "qm.qua.ramsey"
    assert request.points == 160
    assert post.validation_error is None
    outputs = post.output_parameters
    assert outputs["qubit_frequency"].unit == "GHz"
    assert outputs["qubit_frequency"].value == pytest.approx(
        (QUBIT_RF_HZ + QUBIT_DETUNING_HZ) / 1e9, abs=2e-6
    )
    assert outputs["ramsey_frequency"].unit == "MHz"
    assert outputs["ramsey_frequency"].value == pytest.approx(
        (250_000 - QUBIT_DETUNING_HZ) / 1e6, rel=0.02
    )
    assert outputs["t2_star"].unit == "μs"
    assert outputs["t2_star"].value == pytest.approx(TRUE_T2_STAR_NS / 1_000, rel=0.1)
    for key in ("qubit_frequency", "ramsey_frequency", "t2_star"):
        assert outputs[key].error is not None
    [artifact] = raw
    assert set(artifact.axes) == {"delay_ns", "detuning_sign"}
    [figure] = post.figures
    assert figure.plotly_json is not None
    # Both fringes and both fits.
    assert len(figure.plotly_json["data"]) == 4


def test_ramsey_rejects_a_qubit_further_from_the_drive_than_the_detuning(backend):
    # 40 kHz of virtual detuning cannot bracket a 60 kHz offset; the fringes then average to
    # the offset, not the detuning, and the sign is unknown.
    task = CheckRamsey({"run": {"detuning": 40_000}})
    _, _, post = execute(task, backend)
    assert post.validation_error is not None
    assert "do not average to the 40.0 kHz detuning" in post.validation_error
    assert post.output_parameters == {}


def test_ramsey_rejects_an_offset_just_beyond_the_detuning(backend, monkeypatch):
    # A 300 kHz offset against 250 kHz of detuning: the fringes at 50 and 550 kHz average to
    # 300 kHz, 20 % above the detuning, and would imply a 250 kHz offset instead of 300 kHz.
    monkeypatch.setattr("fake_runner.QUBIT_DETUNING_HZ", 300_000.0)
    _, _, post = execute(CheckRamsey(), backend)
    assert post.validation_error is not None
    assert "do not average to the 250.0 kHz detuning" in post.validation_error
    assert post.output_parameters == {}


def test_ramsey_rejects_an_offset_just_past_the_folding_boundary(backend, monkeypatch):
    # A 260 kHz offset against 250 kHz: the fringes at 10 and 510 kHz average to 260 kHz, inside
    # the 5 % band, yet would imply a 250 kHz offset. The slow fringe gives it away.
    monkeypatch.setattr("fake_runner.QUBIT_DETUNING_HZ", 260_000.0)
    _, _, post = execute(CheckRamsey(), backend)
    assert post.validation_error is not None
    assert "slower fringe" in post.validation_error
    assert "larger detuning" in post.validation_error
    assert post.output_parameters == {}


def test_ramsey_drives_at_the_stored_qubit_frequency(make_backend, cluster):
    backend = make_backend()
    backend.bind_calibration_data_provider(
        StoredCalibration({"0": {"qubit_frequency": {"value": 5.00006, "unit": "GHz"}}})
    )
    task = CheckRamsey()
    execute(task, backend)
    backend.disconnect()
    [request] = cluster.runs
    assert request.parameters["qubit_frequency_hz"] == pytest.approx(5.00006e9)
    assert request.parameters["readout_frequency_hz"] is None


def test_t2_echo_stores_t2_echo_in_microseconds(backend, cluster):
    _, _, post = execute(CheckT2Echo(), backend)

    [request] = cluster.runs
    assert request.name == "qm.qua.t2_echo"
    assert request.axes["delay_ns"][:2].tolist() == [32, 3_032]
    assert post.validation_error is None
    t2 = post.output_parameters["t2_echo"]
    assert t2.unit == "μs"
    assert t2.value == pytest.approx(TRUE_T2_ECHO_NS / 1_000, rel=0.05)
    assert t2.error is not None


def test_readout_classification_stores_the_assignment_fidelities(backend, cluster, tmp_path):
    _, raw, post = execute(ReadoutClassification(), backend)

    [request] = cluster.runs
    assert request.name == "qm.qua.readout_classification"
    assert request.streams == ("I_g", "Q_g", "I_e", "Q_e")
    assert post.validation_error is None
    outputs = post.output_parameters
    # Means 1.0 apart with σ = 0.2: each state errs with Φ(-2.5) ≈ 0.6 %.
    assert outputs["readout_fidelity_0"].value == pytest.approx(0.994, abs=0.01)
    assert outputs["readout_fidelity_1"].value == pytest.approx(0.994, abs=0.01)
    assert outputs["average_readout_fidelity"].value == pytest.approx(
        (outputs["readout_fidelity_0"].value + outputs["readout_fidelity_1"].value) / 2
    )
    assert outputs["readout_snr"].value == pytest.approx(5.0, rel=0.1)
    # No fit: the classification reports no R².
    assert post.quality_metrics == {}
    scatter, histogram = post.figures
    assert scatter.plotly_json is not None
    assert [trace["name"] for trace in scatter.plotly_json["data"]] == [
        "|0⟩",
        "|1⟩",
        "means",
        "threshold",
    ]
    assert histogram.plotly_json is not None
    assert histogram.plotly_json["layout"]["barmode"] == "overlay"
    [artifact] = raw
    assert isinstance(artifact, PreFitRawData)
    assert artifact.data.shape == (2, 1_000)
    assert np.iscomplexobj(artifact.data)
    assert artifact.axes["prepared_state"].tolist() == [0.0, 1.0]
    pytest.importorskip("netCDF4")
    loaded = PreFitRawData.load_netcdf(artifact.save_netcdf(tmp_path / "shots.nc"))
    np.testing.assert_allclose(loaded.data, artifact.data)


def test_readout_without_separation_is_stored_as_a_poor_fidelity(make_backend, cluster):
    cluster.behavior = "noise"
    backend = make_backend()
    _, _, post = execute(ReadoutClassification(), backend)
    backend.disconnect()
    # A readout that cannot tell the states apart is a measurement, not a failed one.
    assert post.validation_error is None
    assert post.output_parameters["average_readout_fidelity"].value < 0.6


@pytest.mark.parametrize(
    ("behavior", "message"), [("nan", "NaN or infinite"), ("flat", "coincide")]
)
def test_unusable_shots_are_rejected_but_kept(make_backend, cluster, behavior, message):
    cluster.behavior = behavior
    backend = make_backend()
    _, raw, post = execute(ReadoutClassification(), backend)
    backend.disconnect()
    assert post.validation_error is not None
    assert message in post.validation_error
    assert post.output_parameters == {}
    assert post.figures
    [artifact] = raw
    assert artifact.data.shape == (2, 1_000)


@pytest.mark.parametrize(
    ("behavior", "message"),
    [("noise", "R²="), ("nan", "NaN or infinite"), ("flat", "no variation")],
)
@pytest.mark.parametrize("task_cls", AVERAGED_TASKS)
def test_bad_averaged_data_is_rejected_but_raw_data_and_figure_are_kept(
    make_backend, cluster, task_cls, behavior, message
):
    cluster.behavior = behavior
    backend = make_backend()
    task = task_cls()
    _, raw, post = execute(task, backend)
    backend.disconnect()

    assert post.validation_error is not None
    assert message in post.validation_error
    assert "qid=0" in post.validation_error
    assert post.output_parameters == {}
    fresh = task_cls().output_parameters
    assert {k: v.value for k, v in task.output_parameters.items()} == {
        k: v.value for k, v in fresh.items()
    }
    [figure] = post.figures
    assert isinstance(figure, FigureArtifact)
    [artifact] = raw
    assert artifact.data.size == cluster.runs[0].points


@pytest.mark.parametrize("task_cls", [*AVERAGED_TASKS, ReadoutClassification])
def test_prepare_run_rejects_a_bad_relaxation_before_measuring(backend, cluster, task_cls):
    with pytest.raises(ValueError, match="relaxation_ns"):
        task_cls({"run": {"relaxation_ns": 6}}).prepare_run(backend, "0")
    assert cluster.runs == []
