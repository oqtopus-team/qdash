"""Fixed EF and FH chevron measurement, validation, and calibration write-back."""

from __future__ import annotations

import math
from contextlib import nullcontext
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import MagicMock, create_autospec, patch

import numpy as np
import plotly.graph_objects as go
import pytest
from qubex.contrib.experiment import (
    estimate_ef_frequency_from_chevron,
    estimate_fh_frequency_from_chevron,
)
from qubex.experiment.models.calibration_note import CalibrationNote
from qubex.experiment.models.result import Result

from qdash.datamodel.task import TaskStatusModel
from qdash.plugin_sdk import CalibrationNoteCapability, ParamsUpdater, RunResult
from qdash.repository.calibration_state import CalibrationTarget, InMemoryCalibrationStateStore
from qdash.workflow.calibtasks.instances import generate_task_instances
from qdash.workflow.execution.task.results.result_saver import ResultSaver
from qdash.workflow.execution.task.runner import TaskRunner
from qdash_qubex.backend.capabilities import QubexCalibrationNotes
from qdash_qubex.tasks.one_qubit_fine import check_ef_chevron, check_fh_chevron

if TYPE_CHECKING:
    from pathlib import Path

    from qdash_qubex.tasks.base import QubexTask


@pytest.fixture(params=["ef", "fh"])
def transition(request: pytest.FixtureRequest) -> str:
    return str(request.param)


@pytest.fixture
def task(transition: str) -> QubexTask:
    name = f"Check{transition.upper()}Chevron"
    instance = cast("QubexTask", generate_task_instances([name], {name: {}}, "qubex")[name])
    values = {
        "control_frequency": 5.001,
        "control_amplitude": 0.12,
        "hpi_amplitude": 0.1,
        "hpi_duration": 32,
        "readout_frequency": 6.1,
        "readout_amplitude": 0.031,
    }
    if transition == "fh":
        values.update(control_frequency_ef=4.72, ef_pi_amplitude=0.08, ef_pi_duration=32)
    for name, value in values.items():
        instance.input_parameters[name].value = value
    return instance


@pytest.fixture
def experiment(tmp_path: Path) -> MagicMock:
    exp = MagicMock()
    exp.get_qubit_label.return_value = "Q00"
    exp.ctx.resolve_ge_label.return_value = "Q00"
    exp.ctx.resolve_ef_label.return_value = "Q00-ef"
    exp.ctx.resolve_fh_label.return_value = "Q00-fh"
    exp.ctx.resolve_read_label.return_value = "R00"
    exp.params.control_amplitude = {"Q00": 0.1}
    exp.params.readout_amplitude = {"Q00": 0.02}
    exp.calib_note = CalibrationNote("chip-1", file_path=tmp_path / "calibration.json")
    exp.targets = {"Q00": object(), "Q00-ef": object(), "Q00-fh": object()}
    exp.quantum_system.get_qubit.return_value = SimpleNamespace(
        control_frequency_ef_value=4.72, control_frequency_fh_value=4.44
    )
    exp.modified_frequencies.return_value = nullcontext()
    return exp


def _result(transition: str, frequency: float, *, center: float, ratio: float = 8.5) -> Result:
    label = f"Q00-{transition}"
    return Result(
        data={
            "results": {label: {"frequency_used": center}},
            "detuning_range": np.array([-0.025, 0.0, 0.05]),
            "resonant_frequencies": {label: frequency},
            "peak_background_rms_ratios": {label: ratio},
        },
        figures={f"{label}_measurement": go.Figure(), f"{label}_transform": go.Figure()},
    )


@pytest.mark.parametrize("mode", ["configured", "fallback", "explicit"])
def test_run_uses_fixed_estimator_and_records_drive(
    task: QubexTask,
    transition: str,
    experiment: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
) -> None:
    backend: Any = SimpleNamespace(get_instance=lambda: experiment)
    module, estimator, center, fallback, divisor = (
        (check_ef_chevron, estimate_ef_frequency_from_chevron, 4.72, 5.001 * 18 / 19, 2)
        if transition == "ef"
        else (check_fh_chevron, estimate_fh_frequency_from_chevron, 4.44, 2 * 4.72 - 5.001, 3)
    )
    amplitude = 0.12 / math.sqrt(divisor)
    if mode == "explicit":
        center += 0.01
        amplitude = 0.17
        task.run_parameters["center_frequency"].value = center
        task.run_parameters["drive_amplitude"].value = amplitude
    elif mode == "fallback":
        setattr(
            experiment.quantum_system.get_qubit.return_value,
            f"control_frequency_{transition}_value",
            None,
        )
        center = fallback
    raw_result = _result(transition, center, center=center)
    estimate = create_autospec(estimator, return_value=raw_result)
    monkeypatch.setattr(module, estimator.__name__, estimate)

    result = task.run(backend, "0")

    overrides = {"Q00": 5.001, "R00": 6.1}
    if transition == "fh":
        overrides["Q00-ef"] = 4.72
    experiment.modified_frequencies.assert_called_once_with(overrides)
    kwargs = estimate.call_args.kwargs
    assert estimate.call_count == 1
    assert kwargs["targets"] == ["Q00"]
    assert kwargs["frequencies"] == {"Q00": pytest.approx(center)}
    assert kwargs["amplitudes"] == {"Q00": pytest.approx(amplitude)}
    np.testing.assert_allclose(kwargs["detuning_range"], np.linspace(-0.05, 0.05, 41))
    np.testing.assert_array_equal(kwargs["time_range"], np.arange(0, 257, 8))
    assert task.run_parameters["center_frequency"].value == pytest.approx(center)
    assert task.run_parameters["drive_amplitude"].value == pytest.approx(amplitude)
    assert result.raw_result is raw_result


@pytest.mark.parametrize(
    ("parameter", "value"),
    [
        ("drive_amplitude", 0.0),
        ("drive_amplitude", 1.01),
        ("center_frequency", float("inf")),
        ("detuning_range", (0.05, -0.05, 41)),
        ("time_range", (0, 0, 1)),
        ("shots", 0),
        ("interval", float("nan")),
    ],
)
def test_invalid_settings_stop_before_the_sweep(
    task: QubexTask, experiment: MagicMock, parameter: str, value: Any
) -> None:
    backend: Any = SimpleNamespace(get_instance=lambda: experiment)
    task.run_parameters[parameter].value = value

    with pytest.raises(ValueError, match=parameter):
        task.run(backend, "0")
    experiment.measurement_service.sweep_parameter.assert_not_called()


@pytest.mark.parametrize("overrides", [{}, {"shots": 128}])
def test_cannot_replay_a_snapshot_without_fixed_drive_parameters(
    task: QubexTask, experiment: MagicMock, overrides: dict[str, int]
) -> None:
    backend: Any = SimpleNamespace(get_instance=lambda: experiment)
    task.run_overrides = overrides
    snapshot_loader = MagicMock()
    snapshot_loader.get_snapshot.return_value = ({}, {"shots": {"value": 256}})
    state = MagicMock()
    task_runner = TaskRunner(
        state=state,
        calib_dir="/tmp/calib",
        execution_id="exec-1",
        task_manager_id="tm-1",
        snapshot_loader=snapshot_loader,
    )

    with pytest.raises(ValueError, match="needs a fixed-chevron snapshot"):
        task_runner.execute_task(task, backend, "0")

    state.put_run_parameters.assert_not_called()
    experiment.modified_frequencies.assert_not_called()


def test_measurement_failure_restores_session_inputs(
    task: QubexTask,
    transition: str,
    experiment: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend: Any = SimpleNamespace(get_instance=lambda: experiment)
    note = experiment.calib_note
    prior_hpi = {"target": "Q00", "duration": 16, "amplitude": 0.03, "tau": 0.0}
    note.update_hpi_param("Q00", prior_hpi)
    prior_hpi = dict(note.get_hpi_param("Q00"))

    def fail_measurement(**_kwargs: Any) -> None:
        assert note.get_hpi_param("Q00")["duration"] == 32
        if transition == "fh":
            assert note.get_pi_param("Q00-ef")["amplitude"] == 0.08
        assert experiment.params.control_amplitude["Q00"] == 0.12
        assert experiment.params.readout_amplitude["Q00"] == 0.031
        raise RuntimeError("measurement failed")

    module = check_ef_chevron if transition == "ef" else check_fh_chevron
    monkeypatch.setattr(module, f"estimate_{transition}_frequency_from_chevron", fail_measurement)
    with pytest.raises(RuntimeError, match="measurement failed"):
        task.run(backend, "0")
    assert note.get_hpi_param("Q00") == prior_hpi
    assert note.get_pi_param("Q00-ef") is None
    assert experiment.params.control_amplitude == {"Q00": 0.1}
    assert experiment.params.readout_amplitude == {"Q00": 0.02}


@pytest.mark.parametrize(
    ("offset", "ratio", "error"),
    [
        (0, 4.99, "peak/background"),
        (-0.03, 8.5, "outside the measured sweep"),
        (0.06, 8.5, "outside the measured sweep"),
    ],
)
def test_rejection_keeps_both_figures(
    task: QubexTask,
    transition: str,
    experiment: MagicMock,
    offset: float,
    ratio: float,
    error: str,
) -> None:
    backend: Any = SimpleNamespace(get_instance=lambda: experiment)
    center = 4.72 if transition == "ef" else 4.44
    measurement = _result(transition, center + offset, center=center, ratio=ratio)

    result = task.postprocess(backend, "0", RunResult(raw_result=measurement))

    assert result.validation_error is not None and error in result.validation_error
    figures = measurement.figures
    assert figures is not None
    assert result.figures == list(figures.values())
    assert "charging_energy" not in result.output_parameters


@pytest.mark.parametrize("writeback", [False, True])
def test_accepted_results_support_optional_calibration_writeback(
    task: QubexTask,
    transition: str,
    experiment: MagicMock,
    writeback: bool,
) -> None:
    backend = MagicMock()
    # The mock serves as its own parameter export; the real note policy skips these tasks.
    notes = QubexCalibrationNotes(backend=backend)
    backend.get_capability.side_effect = lambda capability_type: (
        notes if capability_type is CalibrationNoteCapability else backend
    )
    backend.name = "qubex"
    backend.get_instance.return_value = experiment
    task.input_parameters["control_frequency"].value = 5.034015383307447
    if transition == "fh":
        task.input_parameters["control_frequency_ef"].value = 4.790137608156511
    frequency = 4.790137608156511 if transition == "ef" else 4.51613726529097
    # An estimate at the measured upper endpoint is accepted.
    measurement = _result(transition, frequency, center=frequency - 0.05)
    result = task.postprocess(backend, "0", RunResult(raw_result=measurement))
    assert result.validation_error is None
    assert result.output_parameters[f"{transition}_frequency"].value == frequency
    if transition == "ef":
        assert result.output_parameters["qubit_anharmonicity"].unit == "MHz"
    else:
        assert result.output_parameters["charging_energy"].value == pytest.approx(0.24, abs=1e-5)

    state = MagicMock()
    state.get_task.return_value = SimpleNamespace(
        output_parameters=result.output_parameters,
        native_export=None,
        status=TaskStatusModel.RUNNING,
    )
    execution: Any = SimpleNamespace(execution_id="exec-1", chip_id="chip-1", project_id="p1")
    target = CalibrationTarget("p1", "chip-1", "0", "qubit")
    store = InMemoryCalibrationStateStore()
    store.seed(target, {})
    saver = ResultSaver(
        state,
        "alice",
        "/tmp/calib",
        "tm-1",
        update_calibration_parameters=writeback,
        calibration_state=store,
    )
    exporter = MagicMock(spec=ParamsUpdater)
    exporter.update.return_value = set()
    with patch.object(backend, "create_params_updater", return_value=exporter) as updater:
        saver.save(task, execution, "0", backend)

    backend.update_note.assert_not_called()
    saved = store.read_parameters(target)
    assert saved is not None
    if writeback:
        assert saved[f"control_frequency_{transition}"]["value"] == frequency
        updater.return_value.update.assert_called_once()
    else:
        assert saved == {}
        updater.assert_not_called()
