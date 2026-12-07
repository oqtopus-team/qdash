from contextlib import nullcontext
from typing import TYPE_CHECKING, Any, cast

import plotly.graph_objects as go
import pytest

from qdash.datamodel.task import InputParameterModel as ParameterModel
from qdash.workflow.calibtasks.base import RunResult
from qdash.workflow.calibtasks.qubex.cw.check_control_amplitude import CheckControlAmplitude

if TYPE_CHECKING:
    from qdash.workflow.engine.backend.qubex import QubexBackend
else:
    QubexBackend = Any


def test_control_amplitude_uses_operational_frequency_with_legacy_fallback() -> None:
    frequency_spec = CheckControlAmplitude.input_spec["control_frequency"]

    assert frequency_spec.fallback_parameter_names == ("coarse_qubit_frequency",)
    publish_targets = CheckControlAmplitude.output_spec["coarse_qubit_frequency"].publish_targets
    assert publish_targets == ("coarse_qubit_frequency", "control_frequency")


def test_check_control_amplitude_floors_output_to_coarse_input(monkeypatch) -> None:
    task = CheckControlAmplitude()
    task.input_parameters["coarse_control_amplitude"] = ParameterModel(value=0.02, unit="a.u.")

    monkeypatch.setattr(task, "get_qubit_label", lambda _backend, _qid: "Q00")

    result = task.postprocess(
        backend=cast("QubexBackend", object()),
        execution_id="exec-1",
        run_result=RunResult(
            raw_result={
                "Q00": {
                    "estimated_amplitude": 0.008,
                    "rabi_rate": 0.012,
                    "f0": 4.321,
                    "r2": 0.98,
                    "fig": go.Figure(),
                }
            }
        ),
        qid="0",
    )

    assert "control_amplitude" not in result.output_parameters
    assert result.output_parameters["coarse_control_amplitude"].value == 0.02


def test_check_control_amplitude_updates_refined_coarse_seed(monkeypatch) -> None:
    task = CheckControlAmplitude()
    task.input_parameters["coarse_control_amplitude"] = ParameterModel(value=0.02, unit="a.u.")

    monkeypatch.setattr(task, "get_qubit_label", lambda _backend, _qid: "Q00")

    result = task.postprocess(
        backend=cast("QubexBackend", object()),
        execution_id="exec-1",
        run_result=RunResult(
            raw_result={
                "Q00": {
                    "estimated_amplitude": 0.035,
                    "rabi_rate": 0.012,
                    "f0": 4.321,
                    "r2": 0.98,
                    "fig": go.Figure(),
                }
            }
        ),
        qid="0",
    )

    assert "control_amplitude" not in result.output_parameters
    assert result.output_parameters["coarse_control_amplitude"].value == 0.035


def test_check_control_amplitude_caps_refined_coarse_seed(monkeypatch) -> None:
    task = CheckControlAmplitude()
    task.input_parameters["coarse_control_amplitude"] = ParameterModel(value=0.02, unit="a.u.")

    monkeypatch.setattr(task, "get_qubit_label", lambda _backend, _qid: "Q00")

    result = task.postprocess(
        backend=cast("QubexBackend", object()),
        execution_id="exec-1",
        run_result=RunResult(
            raw_result={
                "Q00": {
                    "estimated_amplitude": 1.2,
                    "rabi_rate": 0.012,
                    "f0": 4.321,
                    "r2": 0.98,
                    "fig": go.Figure(),
                }
            }
        ),
        qid="0",
    )

    assert "control_amplitude" not in result.output_parameters
    assert result.output_parameters["coarse_control_amplitude"].value == 1.0


def test_check_control_amplitude_propagates_spectroscopy_coarse_values_when_fit_is_missing(
    monkeypatch,
) -> None:
    task = CheckControlAmplitude()
    task.input_parameters["control_frequency"] = ParameterModel(value=4.25, unit="GHz")
    task.input_parameters["coarse_control_amplitude"] = ParameterModel(value=0.02, unit="a.u.")

    monkeypatch.setattr(task, "get_qubit_label", lambda _backend, _qid: "Q00")

    result = task.postprocess(
        backend=cast("QubexBackend", object()),
        execution_id="exec-1",
        run_result=RunResult(raw_result={"Q00": {"estimated_amplitude": None, "fig": go.Figure()}}),
        qid="0",
    )

    assert result.validation_error is None
    assert "control_amplitude" not in result.output_parameters
    assert result.output_parameters["coarse_control_amplitude"].value == 0.02
    assert result.output_parameters["coarse_qubit_frequency"].value == 4.25


@pytest.mark.parametrize("simultaneous_drive", [None, True, False])
def test_check_control_amplitude_run_uses_coarse_control_amplitude_without_extra_uplift(
    monkeypatch,
    simultaneous_drive,
) -> None:
    task = CheckControlAmplitude()
    task.input_parameters["control_frequency"] = ParameterModel(value=4.25, unit="GHz")
    task.input_parameters["readout_frequency"] = ParameterModel(value=6.1, unit="GHz")
    task.input_parameters["readout_amplitude"] = ParameterModel(value=0.031, unit="a.u.")
    task.input_parameters["coarse_control_amplitude"] = ParameterModel(value=0.07, unit="a.u.")

    if simultaneous_drive is not None:
        task.run_parameters["simultaneous_drive"].value = simultaneous_drive

    captured: dict[str, object] = {}

    class _DummyExperiment:
        def measure_qubit_resonance(self, label: str, **kwargs):
            captured["label"] = label
            captured.update(kwargs)
            return {}

        def modified_frequencies(self, _frequencies: dict[str, float]):
            return nullcontext()

    monkeypatch.setattr(task, "get_experiment", lambda _backend: _DummyExperiment())
    monkeypatch.setattr(task, "get_qubit_label", lambda _backend, _qid: "Q00")
    monkeypatch.setattr(task, "get_resonator_label", lambda _backend, _qid: "RQ00")
    monkeypatch.setattr(task, "save_calibration", lambda _backend: None)

    task.run(backend=cast("QubexBackend", object()), qid="0")

    assert captured["label"] == "Q00"
    assert captured["control_amplitude"] == 0.07
    assert captured["readout_amplitude"] == 0.031

    assert captured["simultaneous_drive"] is (
        True if simultaneous_drive is None else simultaneous_drive
    )


def _postprocess_fit(
    monkeypatch, *, estimated_amplitude: float | None, f0: float | None
) -> tuple[CheckControlAmplitude, Any]:
    task = CheckControlAmplitude()
    task.input_parameters["control_frequency"] = ParameterModel(value=4.25, unit="GHz")
    task.input_parameters["coarse_control_amplitude"] = ParameterModel(value=0.02, unit="a.u.")
    monkeypatch.setattr(task, "get_qubit_label", lambda _backend, _qid: "Q00")
    result = task.postprocess(
        backend=cast("QubexBackend", object()),
        execution_id="exec-1",
        run_result=RunResult(
            raw_result={
                "Q00": {
                    "estimated_amplitude": estimated_amplitude,
                    "rabi_rate": 0.012,
                    "f0": f0,
                    "r2": 0.98,
                    "fig": go.Figure(),
                }
            }
        ),
        qid="0",
    )
    return task, result


class TestQualityWarnings:
    def test_a_saturated_amplitude_is_accepted_with_a_warning(self, monkeypatch) -> None:
        _, result = _postprocess_fit(monkeypatch, estimated_amplitude=1.2, f0=4.25)

        assert result.validation_error is None
        assert result.output_parameters["coarse_control_amplitude"].value == 1.0
        assert [(w.code, w.message) for w in result.warnings] == [
            ("amplitude_saturated", "coarse_control_amplitude=1 (>= 0.99)")
        ]

    def test_a_fit_at_the_sweep_edge_is_accepted_with_a_warning(self, monkeypatch) -> None:
        task = CheckControlAmplitude()
        sweep = task._build_frequency_range(4.25)
        low, high = float(sweep[0]), float(sweep[-1])

        _, result = _postprocess_fit(monkeypatch, estimated_amplitude=0.035, f0=low + 0.002)

        [warning] = result.warnings
        assert warning.code == "frequency_near_window_edge"
        assert warning.message == (
            f"coarse_qubit_frequency={low + 0.002:.6g} GHz is 2.0 MHz from the sweep "
            f"[{low:.6g}, {high:.6g}] GHz"
        )

    def test_a_clean_fit_has_no_warnings(self, monkeypatch) -> None:
        _, result = _postprocess_fit(monkeypatch, estimated_amplitude=0.035, f0=4.251)

        assert result.warnings == []

    def test_a_missing_fit_checks_only_the_propagated_amplitude(self, monkeypatch) -> None:
        _, result = _postprocess_fit(monkeypatch, estimated_amplitude=None, f0=None)

        assert result.output_parameters["coarse_control_amplitude"].value == 0.02
        assert result.warnings == []
