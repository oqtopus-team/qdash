from contextlib import nullcontext
from typing import TYPE_CHECKING, Any, cast

import numpy as np
import plotly.graph_objects as go
import pytest

from qdash.plugin_sdk import InputParameterModel as ParameterModel
from qdash.plugin_sdk import RunResult
from qdash_qubex.tasks.cw._control_amplitude import fit as control_amplitude_fit
from qdash_qubex.tasks.cw.check_control_amplitude import (
    CheckControlAmplitude,
    retry_amplitudes,
)

if TYPE_CHECKING:
    from qdash_qubex.backend import QubexBackend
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
        qid="0",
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
    )

    assert "control_amplitude" not in result.output_parameters
    assert result.output_parameters["coarse_control_amplitude"].value == 0.02


def test_check_control_amplitude_updates_refined_coarse_seed(monkeypatch) -> None:
    task = CheckControlAmplitude()
    task.input_parameters["coarse_control_amplitude"] = ParameterModel(value=0.02, unit="a.u.")

    monkeypatch.setattr(task, "get_qubit_label", lambda _backend, _qid: "Q00")

    result = task.postprocess(
        backend=cast("QubexBackend", object()),
        qid="0",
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
    )

    assert "control_amplitude" not in result.output_parameters
    assert result.output_parameters["coarse_control_amplitude"].value == 0.035


def test_check_control_amplitude_caps_refined_coarse_seed(monkeypatch) -> None:
    task = CheckControlAmplitude()
    task.input_parameters["coarse_control_amplitude"] = ParameterModel(value=0.02, unit="a.u.")

    monkeypatch.setattr(task, "get_qubit_label", lambda _backend, _qid: "Q00")

    result = task.postprocess(
        backend=cast("QubexBackend", object()),
        qid="0",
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
        qid="0",
        run_result=RunResult(raw_result={"Q00": {"estimated_amplitude": None, "fig": go.Figure()}}),
    )

    assert result.validation_error is None
    assert "control_amplitude" not in result.output_parameters
    assert result.output_parameters["coarse_control_amplitude"].value == 0.02
    assert result.output_parameters["coarse_qubit_frequency"].value == 4.25


GOOD_FIT = {"estimated_amplitude": 0.05, "rabi_rate": 0.012, "f0": 4.251, "r2": 0.98}


class _ScriptedExperiment:
    """Returns one scripted ``measure_qubit_resonance`` result per call, in order."""

    readout_duration = 1024.0

    def __init__(self, responses: list[dict[str, Any]]) -> None:
        self.responses = responses
        self.calls: list[dict[str, Any]] = []

    def measure_qubit_resonance(self, label: str, **kwargs: Any) -> dict[str, Any]:
        self.calls.append({"label": label, **kwargs})
        return dict(self.responses[min(len(self.calls), len(self.responses)) - 1])

    def modified_frequencies(self, _frequencies: dict[str, float]) -> Any:
        return nullcontext()


def _amplitude_task(monkeypatch, exp: _ScriptedExperiment) -> CheckControlAmplitude:
    task = CheckControlAmplitude()
    task.input_parameters["control_frequency"] = ParameterModel(value=4.25, unit="GHz")
    task.input_parameters["readout_frequency"] = ParameterModel(value=6.1, unit="GHz")
    task.input_parameters["readout_amplitude"] = ParameterModel(value=0.031, unit="a.u.")
    task.input_parameters["coarse_control_amplitude"] = ParameterModel(value=0.07, unit="a.u.")
    monkeypatch.setattr(task, "get_experiment", lambda _backend: exp)
    monkeypatch.setattr(task, "get_qubit_label", lambda _backend, _qid: "Q00")
    monkeypatch.setattr(task, "get_resonator_label", lambda _backend, _qid: "RQ00")
    monkeypatch.setattr(task, "save_calibration", lambda _backend: None)
    return task


def _run_and_postprocess(task: CheckControlAmplitude) -> tuple[dict[str, Any], Any]:
    backend = cast("QubexBackend", object())
    run_result = task.run(backend=backend, qid="0")
    return run_result.raw_result["Q00"], task.postprocess(backend, "0", run_result)


@pytest.mark.parametrize("simultaneous_drive", [None, True, False])
def test_check_control_amplitude_run_uses_coarse_control_amplitude_without_extra_uplift(
    monkeypatch,
    simultaneous_drive,
) -> None:
    exp = _ScriptedExperiment([GOOD_FIT])
    task = _amplitude_task(monkeypatch, exp)
    if simultaneous_drive is not None:
        task.run_parameters["simultaneous_drive"].value = simultaneous_drive

    task.run(backend=cast("QubexBackend", object()), qid="0")

    [captured] = exp.calls
    assert captured["label"] == "Q00"
    assert captured["control_amplitude"] == 0.07
    assert captured["readout_amplitude"] == 0.031
    assert captured["n_shots"] == 8192
    assert captured["simultaneous_drive"] is (
        True if simultaneous_drive is None else simultaneous_drive
    )


def test_retry_amplitudes_cap_at_the_drive_ceiling_and_skip_repeats() -> None:
    assert retry_amplitudes(0.07, [10.0, 20.0]) == pytest.approx([0.07, 0.07 * 10**0.5, 0.7])
    assert retry_amplitudes(0.5, [10.0, 20.0]) == [0.5, 1.0]
    assert retry_amplitudes(1.0, [10.0, 20.0]) == [1.0]
    assert retry_amplitudes(0.07, []) == [0.07]


def test_retry_amplitudes_saturate_huge_offsets_without_overflow() -> None:
    assert retry_amplitudes(0.005, [10000.0]) == [0.005, 1.0]
    assert retry_amplitudes(0.005, [10.0, 10000.0]) == pytest.approx([0.005, 0.005 * 10**0.5, 1.0])


class TestAdaptiveRetry:
    def test_an_accepted_first_attempt_stops_immediately(self, monkeypatch) -> None:
        exp = _ScriptedExperiment([GOOD_FIT])

        raw, result = _run_and_postprocess(_amplitude_task(monkeypatch, exp))

        assert len(exp.calls) == 1
        assert raw["fit_accepted"] is True
        assert result.output_parameters["coarse_qubit_frequency"].value == 4.251
        assert result.output_parameters["coarse_control_amplitude"].value == 0.07
        assert result.warnings == []

    def test_a_low_r2_retries_at_the_next_power(self, monkeypatch) -> None:
        weak = {**GOOD_FIT, "r2": 0.2, "f0": 4.3}
        strong = {**GOOD_FIT, "estimated_amplitude": 0.09}
        exp = _ScriptedExperiment([weak, strong])

        raw, result = _run_and_postprocess(_amplitude_task(monkeypatch, exp))

        assert [call["control_amplitude"] for call in exp.calls] == pytest.approx(
            [0.07, 0.07 * 10**0.5]
        )
        assert raw["control_amplitude"] == pytest.approx(0.07 * 10**0.5)
        assert [attempt["accepted"] for attempt in raw["attempts"]] == [False, True]
        assert result.output_parameters["coarse_control_amplitude"].value == 0.09
        assert result.output_parameters["coarse_qubit_frequency"].value == 4.251

    def test_a_fit_pinned_at_the_sweep_edge_retries(self, monkeypatch) -> None:
        low = float(CheckControlAmplitude()._build_frequency_range(4.25)[0])
        exp = _ScriptedExperiment([{**GOOD_FIT, "f0": low + 0.001}, GOOD_FIT])

        raw, _ = _run_and_postprocess(_amplitude_task(monkeypatch, exp))

        assert len(exp.calls) == 2
        assert "sweep edge" in raw["attempts"][0]["reason"]

    def test_no_accepted_attempt_keeps_the_input_frequency_and_seed(self, monkeypatch) -> None:
        responses = [
            {**GOOD_FIT, "r2": 0.1, "f0": 4.30, "estimated_amplitude": 0.5},
            {**GOOD_FIT, "r2": 0.3, "f0": 4.31, "estimated_amplitude": 0.4},
            {"estimated_amplitude": None, "rabi_rate": None, "fig": None},
        ]
        exp = _ScriptedExperiment(responses)

        raw, result = _run_and_postprocess(_amplitude_task(monkeypatch, exp))

        assert len(exp.calls) == 3
        assert raw["fit_accepted"] is False
        assert raw["r2"] == 0.3
        assert result.validation_error is None
        assert result.output_parameters["coarse_qubit_frequency"].value == 4.25
        assert result.output_parameters["coarse_control_amplitude"].value == 0.07
        [warning] = result.warnings
        assert warning.code == "low_fit_r2"
        assert "best R²=0.300" in warning.message
        assert "over 3 drive amplitude(s)" in warning.message

    def test_an_empty_retry_list_measures_once(self, monkeypatch) -> None:
        exp = _ScriptedExperiment([{**GOOD_FIT, "r2": 0.1}])
        task = _amplitude_task(monkeypatch, exp)
        task.run_parameters["retry_power_offsets_db"].value = []

        raw, result = _run_and_postprocess(task)

        assert len(exp.calls) == 1
        assert raw["fit_accepted"] is False
        assert result.output_parameters["coarse_qubit_frequency"].value == 4.25

    def test_the_edge_detrended_refit_recovers_a_sloped_resonance(self, monkeypatch) -> None:
        sweep = CheckControlAmplitude()._build_frequency_range(4.25)
        omega = 0.0125
        phases = 1.0 / np.sqrt(1.0 + ((sweep - 4.262) / omega) ** 2) + 25.0 * (sweep - 4.25)
        sloped = {
            "frequency_range": sweep,
            "phases": phases,
            "estimated_amplitude": 0.2,
            "rabi_rate": 0.1,
            "f0": float(sweep[-1]),
            "r2": 0.4,
        }
        exp = _ScriptedExperiment([sloped])

        raw, result = _run_and_postprocess(_amplitude_task(monkeypatch, exp))

        assert len(exp.calls) == 1
        assert raw["fit_method"] == "detrended"
        assert raw["fit_accepted"] is True
        assert raw["r2"] > 0.9
        assert raw["f0"] == pytest.approx(4.262, abs=0.002)
        assert raw["rabi_rate"] == pytest.approx(omega, rel=0.2)
        frequency = result.output_parameters["coarse_qubit_frequency"].value
        assert frequency == pytest.approx(4.262, abs=0.002)


class TestSnapshotsWithoutRetryParameters:
    """Snapshots recorded before the retry gate lack min_r2 and retry_power_offsets_db."""

    def test_run_falls_back_to_the_declared_defaults(self, monkeypatch) -> None:
        exp = _ScriptedExperiment([{**GOOD_FIT, "r2": 0.1}])
        task = _amplitude_task(monkeypatch, exp)
        del task.run_parameters["min_r2"]
        del task.run_parameters["retry_power_offsets_db"]

        raw, result = _run_and_postprocess(task)

        assert [call["control_amplitude"] for call in exp.calls] == pytest.approx(
            [0.07, 0.07 * 10**0.5, 0.7]
        )
        assert raw["min_r2"] == 0.5
        assert result.warnings[0].code == "low_fit_r2"

    def test_run_without_target_rabi_rate_uses_the_declared_default(self, monkeypatch) -> None:
        exp = _ScriptedExperiment([GOOD_FIT])
        task = _amplitude_task(monkeypatch, exp)
        del task.run_parameters["target_rabi_rate"]

        _run_and_postprocess(task)

        default = CheckControlAmplitude.run_spec["target_rabi_rate"].default
        assert exp.calls[0]["target_rabi_rate"] == pytest.approx(default)

    def test_resolve_restores_missing_defaults_and_keeps_recorded_values(self, monkeypatch) -> None:
        exp = _ScriptedExperiment([GOOD_FIT])
        task = _amplitude_task(monkeypatch, exp)
        del task.run_parameters["retry_power_offsets_db"]
        task.run_parameters["min_r2"].value = 0.8

        task.resolve_run_parameters(cast("QubexBackend", object()), "0")

        assert task.run_parameters["retry_power_offsets_db"].get_value() == [10.0, 20.0]
        assert task.run_parameters["min_r2"].get_value() == 0.8

    def test_resolve_then_run_uses_defaults_for_both_missing_parameters(self, monkeypatch) -> None:
        exp = _ScriptedExperiment([GOOD_FIT])
        task = _amplitude_task(monkeypatch, exp)
        del task.run_parameters["min_r2"]
        del task.run_parameters["retry_power_offsets_db"]

        task.resolve_run_parameters(cast("QubexBackend", object()), "0")
        raw, result = _run_and_postprocess(task)

        assert task.run_parameters["min_r2"].get_value() == 0.5
        assert len(exp.calls) == 1
        assert raw["fit_accepted"] is True
        assert result.warnings == []


def test_a_passing_raw_fit_beats_a_better_detrended_fit_at_the_sweep_edge(monkeypatch) -> None:
    high = float(CheckControlAmplitude()._build_frequency_range(4.25)[-1])
    exp = _ScriptedExperiment([{**GOOD_FIT, "r2": 0.70}])
    task = _amplitude_task(monkeypatch, exp)
    detrended = (0.90, high - 0.001, 0.012, 0.06, go.Figure())
    monkeypatch.setattr(control_amplitude_fit, "detrended_fit", lambda *_args: detrended)

    raw, result = _run_and_postprocess(task)

    assert len(exp.calls) == 1
    assert raw["fit_method"] == "raw"
    assert raw["fit_accepted"] is True
    assert raw["r2"] == 0.70
    assert result.output_parameters["coarse_qubit_frequency"].value == 4.251
    assert result.output_parameters["coarse_control_amplitude"].value == 0.07


def test_a_failing_detrended_fit_is_kept_over_a_worse_failing_raw_fit(monkeypatch) -> None:
    high = float(CheckControlAmplitude()._build_frequency_range(4.25)[-1])
    exp = _ScriptedExperiment([{**GOOD_FIT, "r2": 0.2}])
    task = _amplitude_task(monkeypatch, exp)
    task.run_parameters["retry_power_offsets_db"].value = []
    monkeypatch.setattr(
        control_amplitude_fit,
        "detrended_fit",
        lambda *_args: (0.90, high - 0.001, 0.012, 0.06, go.Figure()),
    )

    raw, _ = _run_and_postprocess(task)

    assert raw["fit_method"] == "detrended"
    assert raw["fit_accepted"] is False
    assert raw["r2"] == 0.90
    assert "sweep edge" in raw["fit_reason"]


def test_the_detrended_fit_rescales_amplitude_and_figure_for_its_attempt(monkeypatch) -> None:
    sweep = CheckControlAmplitude()._build_frequency_range(4.25)
    phases = 1.0 / np.sqrt(1.0 + ((sweep - 4.262) / 0.0125) ** 2) + 25.0 * (sweep - 4.25)
    raw_figure = go.Figure(layout={"title": {"text": "raw fit"}})
    exp = _ScriptedExperiment(
        [
            {**GOOD_FIT, "r2": 0.1},
            {
                "frequency_range": sweep,
                "phases": phases,
                "estimated_amplitude": 0.9,
                "rabi_rate": 0.1,
                "f0": float(sweep[0]),
                "r2": 0.3,
                "fig": raw_figure,
            },
        ]
    )
    task = _amplitude_task(monkeypatch, exp)
    task.run_parameters["target_rabi_rate"].value = 0.02

    raw, result = _run_and_postprocess(task)

    attempt_amplitude = 0.07 * 10**0.5
    assert raw["control_amplitude"] == pytest.approx(attempt_amplitude)
    assert raw["fit_method"] == "detrended"
    assert raw["estimated_amplitude"] == pytest.approx(attempt_amplitude * 0.02 / raw["rabi_rate"])
    assert result.output_parameters["coarse_control_amplitude"].value == pytest.approx(
        raw["estimated_amplitude"]
    )
    [figure] = result.figures
    assert figure is raw["fig"]
    assert figure is not raw_figure
    annotations = [annotation.text for annotation in figure.layout.annotations]
    assert f"R² = {raw['r2']:.3f}" in annotations


def _postprocess_fit(
    monkeypatch, *, estimated_amplitude: float | None, f0: float | None
) -> tuple[CheckControlAmplitude, Any]:
    task = CheckControlAmplitude()
    task.input_parameters["control_frequency"] = ParameterModel(value=4.25, unit="GHz")
    task.input_parameters["coarse_control_amplitude"] = ParameterModel(value=0.02, unit="a.u.")
    monkeypatch.setattr(task, "get_qubit_label", lambda _backend, _qid: "Q00")
    result = task.postprocess(
        backend=cast("QubexBackend", object()),
        qid="0",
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


class TestIncompleteEstimates:
    """An incomplete estimate stores only what was measured, never a declared default."""

    def _postprocess(self, monkeypatch, task: CheckControlAmplitude, fit: dict[str, Any]) -> Any:
        monkeypatch.setattr(task, "get_qubit_label", lambda _backend, _qid: "Q00")
        return task.postprocess(
            backend=cast("QubexBackend", object()),
            qid="0",
            run_result=RunResult(raw_result={"Q00": {**fit, "fig": go.Figure()}}),
        )

    def test_a_missing_fit_without_coarse_inputs_stores_no_outputs(self, monkeypatch) -> None:
        task = CheckControlAmplitude()

        result = self._postprocess(monkeypatch, task, {"estimated_amplitude": None, "f0": None})

        assert result.validation_error is None
        assert result.output_parameters == {}

    def test_a_fit_without_a_center_omits_the_frequency_output(self, monkeypatch) -> None:
        task = CheckControlAmplitude()
        task.input_parameters["coarse_control_amplitude"] = ParameterModel(value=0.02, unit="a.u.")

        result = self._postprocess(
            monkeypatch, task, {"estimated_amplitude": 0.035, "rabi_rate": 0.012, "f0": None}
        )

        assert result.validation_error is None
        assert {name: param.value for name, param in result.output_parameters.items()} == {
            "coarse_control_amplitude": 0.035
        }

    def test_a_measured_zero_amplitude_is_stored(self, monkeypatch) -> None:
        task = CheckControlAmplitude()

        result = self._postprocess(
            monkeypatch, task, {"estimated_amplitude": 0.0, "rabi_rate": 0.012, "f0": None}
        )

        assert result.validation_error is None
        assert {name: param.value for name, param in result.output_parameters.items()} == {
            "coarse_control_amplitude": 0.0
        }
