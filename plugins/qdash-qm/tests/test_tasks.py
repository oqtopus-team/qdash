"""The QM tasks run, save raw data before postprocessing, and reject untrustworthy fits."""

from __future__ import annotations

import math

import numpy as np
import pytest
from fake_runner import RESONANCE_OFFSET_HZ, RESONATOR_RF_HZ, TRUE_T1_NS

from qdash.plugin_sdk import FigureArtifact, PreFitRawData, RunResult
from qdash_qm.backend import QuaProgramRequest
from qdash_qm.backend.config import QuamStateError
from qdash_qm.tasks import ALL_TASKS, ONE_QUBIT_COARSE_TASKS, CheckResonatorSpectroscopy, CheckT1


def execute(task, backend, qid="0"):
    """Drive the steps the QDash executor calls for one qid."""
    task.preprocess(backend, qid)
    task.prepare_run(backend, qid)
    run = task.run(backend, qid)
    raw = task.extract_raw_data(run)
    post = task.postprocess(backend, "exec-1", run, qid)
    return run, raw, post


@pytest.fixture
def backend(make_backend):
    backend = make_backend()
    backend.connect()
    yield backend
    backend.disconnect()


def test_check_t1_fits_and_stores_t1_in_microseconds(backend, cluster):
    _, _, post = execute(CheckT1(), backend)

    [request] = cluster.runs
    assert isinstance(request, QuaProgramRequest)
    assert request.name == "qm.qua.t1"
    assert request.qubit == "q0"
    assert request.axes["delay_ns"][:2].tolist() == [16, 4_016]
    assert request.parameters["n_avg"] == 500
    # Nothing is stored for qid 0, so the QuAM readout frequency is kept.
    assert request.parameters["readout_frequency_hz"] is None
    assert post.validation_error is None
    t1 = post.output_parameters["t1"]
    assert t1.unit == "μs"
    assert t1.value == pytest.approx(TRUE_T1_NS / 1_000, rel=0.05)
    assert t1.error is not None
    assert 0 < t1.error < 1
    assert t1.execution_id == "exec-1"
    [figure] = post.figures
    assert isinstance(figure, FigureArtifact)
    assert figure.plotly_json is not None
    assert len(figure.plotly_json["data"]) == 2


def test_check_resonator_spectroscopy_stores_the_resonance_in_ghz(backend, cluster):
    _, raw, post = execute(CheckResonatorSpectroscopy(), backend, qid="1")

    [request] = cluster.runs
    assert request.name == "qm.qua.resonator_spectroscopy"
    assert request.qubit == "q1"
    assert request.points == 100
    assert post.validation_error is None
    readout = post.output_parameters["readout_frequency"]
    assert readout.unit == "GHz"
    assert readout.value == pytest.approx((RESONATOR_RF_HZ + RESONANCE_OFFSET_HZ) / 1e9, abs=2e-5)
    [artifact] = raw
    assert artifact.source_type == "qm.qua.resonator_spectroscopy"
    assert set(artifact.axes) == {"detuning_hz", "frequency_hz"}
    np.testing.assert_allclose(
        artifact.axes["frequency_hz"], RESONATOR_RF_HZ + artifact.axes["detuning_hz"]
    )


def test_raw_data_is_complex_iq_with_its_sweep_and_writes_to_netcdf(backend, tmp_path):
    pytest.importorskip("netCDF4")
    run, raw, _ = execute(CheckT1(), backend)
    [artifact] = raw
    assert isinstance(artifact, PreFitRawData)
    assert artifact.target == "q0"
    assert artifact.source_type == "qm.qua.t1"
    assert np.iscomplexobj(artifact.data)
    np.testing.assert_array_equal(
        artifact.axes["delay_ns"], run.raw_result.request.axes["delay_ns"]
    )
    path = artifact.save_netcdf(tmp_path / "t1.nc")
    loaded = PreFitRawData.load_netcdf(path)
    np.testing.assert_allclose(loaded.data, artifact.data)


@pytest.mark.parametrize(
    ("behavior", "message"),
    [
        ("noise", "R²="),
        ("nan", "NaN or infinite"),
        ("flat", "no variation"),
    ],
)
@pytest.mark.parametrize("task_cls", [CheckT1, CheckResonatorSpectroscopy])
def test_bad_data_is_rejected_but_raw_data_and_figure_are_kept(
    make_backend, cluster, tmp_path, task_cls, behavior, message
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
    # Nothing was written to the task's outputs: they keep their declared defaults.
    fresh = task_cls().output_parameters
    assert {k: v.value for k, v in task.output_parameters.items()} == {
        k: v.value for k, v in fresh.items()
    }
    [figure] = post.figures
    assert isinstance(figure, FigureArtifact)
    # The raw data were extracted before postprocessing and still serialize.
    [artifact] = raw
    if importlib_has_netcdf():
        assert artifact.save_netcdf(tmp_path / "raw.nc").stat().st_size > 0


def importlib_has_netcdf() -> bool:
    import importlib.util

    return importlib.util.find_spec("netCDF4") is not None


def test_a_rejected_figure_has_no_nan_in_its_json(make_backend, cluster):
    cluster.behavior = "nan"
    backend = make_backend()
    _, _, post = execute(CheckT1(), backend)
    backend.disconnect()
    [figure] = post.figures
    assert figure.plotly_json is not None
    ys = figure.plotly_json["data"][0]["y"]
    assert None in ys
    assert all(y is None or math.isfinite(y) for y in ys)


def test_a_decay_longer_than_the_search_range_is_rejected(backend):
    task = CheckT1()
    # Only 3 short delays: the 40 μs decay looks linear, so tau runs to its upper bound.
    task.run_parameters["delay_range"].value = (16, 400, 96)
    _, _, post = execute(task, backend)
    assert post.validation_error is not None
    assert "edge of the sweep" in post.validation_error or "R²=" in post.validation_error


def test_raw_data_survives_a_failing_postprocess(backend, monkeypatch):
    task = CheckT1()
    task.preprocess(backend, "0")
    run = task.run(backend, "0")
    raw = task.extract_raw_data(run)

    def broken(*args, **kwargs):
        raise RuntimeError("figure renderer crashed")

    monkeypatch.setattr("qdash_qm.tasks.one_qubit_coarse.check_t1.fit_figure", broken)
    with pytest.raises(RuntimeError, match="figure renderer crashed"):
        task.postprocess(backend, "exec", run, "0")
    [artifact] = raw
    assert artifact.data.size == run.raw_result.request.points


def test_run_parameter_overrides_shape_the_program(backend, cluster):
    task = CheckT1(
        {
            "run": {
                "delay_range": {"value": [16, 80_016, 2_000], "value_type": "np.arange"},
                "n_avg": 50,
            }
        }
    )
    execute(task, backend)
    [request] = cluster.runs
    assert request.axes["delay_ns"][-1] == 78_016
    assert request.parameters["n_avg"] == 50


def test_an_explicit_list_sweep_is_taken_point_by_point(backend, cluster):
    task = CheckT1(
        {"run": {"delay_range": {"value": [16, 20_000, 60_000, 160_000], "value_type": "list"}}}
    )
    execute(task, backend)
    assert cluster.runs[0].axes["delay_ns"].tolist() == [16, 20_000, 60_000, 160_000]


@pytest.mark.parametrize(
    ("run", "message"),
    [
        ({"delay_range": {"value": [10, 100, 10], "value_type": "np.arange"}}, "multiples of 4"),
        ({"n_avg": 0}, "n_avg must be a positive integer"),
        ({"relaxation_ns": 6}, "relaxation_ns"),
        ({"delay_range": {"value": [400, 16, -96], "value_type": "list"}}, "strictly increasing"),
        ({"delay_range": {"value": [16], "value_type": "list"}}, "at least two points"),
    ],
)
def test_prepare_run_rejects_invalid_run_parameters_before_measuring(
    backend, cluster, run, message
):
    task = CheckT1({"run": run})
    with pytest.raises(ValueError, match=message):
        task.prepare_run(backend, "0")
    assert cluster.runs == []


def test_prepare_run_rejects_a_qid_without_a_quam_qubit(backend, cluster):
    with pytest.raises(QuamStateError, match="qid '7' has no QuAM qubit"):
        CheckT1().prepare_run(backend, "7")
    assert cluster.runs == []


def test_tasks_refuse_other_backends_and_results():
    class Other:
        pass

    with pytest.raises(TypeError, match="QM tasks need a QMBackend"):
        CheckT1().run(Other(), "0")  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match="Expected a QuaProgramResult"):
        CheckT1().extract_raw_data(RunResult(raw_result={"I": []}))


def test_a_controller_fault_propagates_from_run(make_backend, cluster):
    cluster.behavior = "error"
    backend = make_backend()
    with pytest.raises(RuntimeError, match="controller fault"):
        CheckT1().run(backend, "0")
    backend.disconnect()


def test_the_registry_lists_the_tasks_in_bring_up_order():
    assert (CheckResonatorSpectroscopy, CheckT1) == ONE_QUBIT_COARSE_TASKS
    assert ALL_TASKS == ONE_QUBIT_COARSE_TASKS


def test_check_t1_reads_the_stored_readout_frequency_as_an_optional_input(make_backend, cluster):
    backend = make_backend()
    backend.bind_calibration_data_provider(
        StoredCalibration({"0": {"readout_frequency": {"value": 7_100.5, "unit": "MHz"}}})
    )
    task = CheckT1()
    _, _, post = execute(task, backend)
    backend.disconnect()

    readout = task.input_parameters["readout_frequency"]
    assert readout.value == pytest.approx(7.1005)
    assert readout.unit == "GHz"
    [request] = cluster.runs
    assert request.parameters["readout_frequency_hz"] == pytest.approx(7.1005e9)
    assert post.validation_error is None


def test_check_t1_runs_without_a_stored_readout_frequency(make_backend, cluster):
    backend = make_backend()
    backend.bind_calibration_data_provider(StoredCalibration({}))
    task = CheckT1()
    _, _, post = execute(task, backend)
    backend.disconnect()
    assert task.input_parameters["readout_frequency"].value is None
    assert post.validation_error is None


def test_check_t1_refuses_a_non_finite_stored_readout_frequency(make_backend, cluster):
    backend = make_backend()
    backend.bind_calibration_data_provider(
        StoredCalibration({"0": {"readout_frequency": {"value": math.nan, "unit": "GHz"}}})
    )
    # The SDK refuses a stored NaN while resolving it; it never becomes a readout frequency.
    with pytest.raises(ValueError, match="must be finite"):
        CheckT1().preprocess(backend, "0")
    backend.disconnect()
    assert cluster.runs == []


def test_resonator_spectroscopy_needs_no_stored_calibration(make_backend, cluster):
    backend = make_backend()
    backend.bind_calibration_data_provider(StoredCalibration({}))
    assert CheckResonatorSpectroscopy.input_spec == {}
    _, _, post = execute(CheckResonatorSpectroscopy(), backend)
    backend.disconnect()
    assert post.validation_error is None


class StoredCalibration:
    """Stored calibration of each qid, shaped like QubitDocument.data."""

    def __init__(self, data: dict[str, dict[str, dict[str, object]]]) -> None:
        self.data = data

    def get_qubit_calibration_data(self, qid: str) -> dict[str, dict[str, object]]:
        return self.data.get(qid, {})

    def get_coupling_calibration_data(self, qid: str) -> dict[str, dict[str, object]]:
        return {}
