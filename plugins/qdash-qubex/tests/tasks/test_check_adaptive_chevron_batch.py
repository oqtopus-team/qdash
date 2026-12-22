"""Batch execution of CheckAdaptiveChevron with and without qubit multiplexing."""

from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import plotly.graph_objects as go
import pytest

from qdash.common.mux_mapping import MuxMapping
from qdash.plugin_sdk import RunParameterModel
from qdash_qubex.tasks.one_qubit_coarse import check_adaptive_chevron
from qdash_qubex.tasks.one_qubit_coarse.check_adaptive_chevron import (
    CheckAdaptiveChevron,
)

if TYPE_CHECKING:
    from qdash_qubex.backend import QubexBackend
else:
    QubexBackend = Any


class FakeExperiment:
    def __init__(self) -> None:
        self.params = SimpleNamespace(readout_amplitude={})
        self.calib_note = SimpleNamespace(save=lambda: None)
        self.modified_frequency_calls: list[dict[str, float]] = []

    def get_qubit_label(self, qid: int) -> str:
        return f"Q{qid:02d}"

    def get_resonator_label(self, qid: int) -> str:
        return f"RQ{qid:02d}"

    def modified_frequencies(self, frequencies: dict[str, float]) -> Any:
        self.modified_frequency_calls.append(dict(frequencies))
        return nullcontext()


class FakeBackend:
    def __init__(self, exp: FakeExperiment, mapping: MuxMapping | None = None) -> None:
        self.exp = exp
        self.mapping = mapping or MuxMapping.legacy()
        self.config: dict[str, Any] = {}

    def get_instance(self) -> FakeExperiment:
        return self.exp

    def ensure_mux_mapping_compatible(self) -> MuxMapping:
        return self.mapping


def _calibration(qid: str) -> dict[str, Any]:
    index = int(qid)
    return {
        "control_frequency": {"value": 4.0 + 0.1 * index, "unit": "GHz"},
        "readout_frequency": {"value": 10.0 + 0.05 * index, "unit": "GHz"},
        "readout_amplitude": {"value": 0.01 * (index + 1), "unit": "a.u."},
        "coarse_control_amplitude": {"value": 0.05, "unit": "a.u."},
    }


def _task(monkeypatch: pytest.MonkeyPatch, *, multiplex: bool = True, **run: Any):
    task = CheckAdaptiveChevron()
    task.run_parameters["multiplex_qubits"] = RunParameterModel(value=multiplex, value_type="bool")
    for name, value in run.items():
        task.run_parameters[name] = RunParameterModel(value=value, value_type="list")
    calibrations = {qid: _calibration(qid) for qid in ("0", "1", "2", "3", "4")}
    monkeypatch.setattr(
        task, "_stored_calibration", lambda _backend, qid: calibrations.get(qid, {})
    )
    return task, calibrations


def _fake_chevron(ratios: dict[tuple[str, float], float] | None = None):
    """A multiplexed chevron stub; ``ratios[(label, amplitude)]`` sets the final ratio."""
    calls: list[dict[str, Any]] = []

    def run(exp: Any, targets: list[str], **kwargs: Any) -> dict[str, Any]:
        calls.append({"exp": exp, "targets": list(targets), **kwargs})
        amplitudes = kwargs["amplitudes"]
        return {
            "resonant_frequencies": {
                label: kwargs["frequencies"][label] + 0.001 for label in targets
            },
            "target_amplitudes": {label: amplitudes[label] * 1.2 for label in targets},
            "peak_background_rms_ratios": {
                label: (ratios or {}).get((label, round(amplitudes[label], 4)), 9.0)
                for label in targets
            },
            "results": {label: {"amplitude_used": amplitudes[label]} for label in targets},
            "search_results": {label: {"extended": False} for label in targets},
            "figures": {
                f"{label}_{kind}": go.Figure()
                for label in targets
                for kind in ("measurement", "transform", "search_measurement")
            },
            "time_range": [0.0, 1.0],
            "detuning_range": [-0.05, 0.05],
            "readout_groups": [list(targets)],
        }

    return calls, run


def test_multiplexing_is_off_by_default() -> None:
    spec = CheckAdaptiveChevron.run_spec
    assert spec["multiplex_qubits"].default is False
    assert spec["max_readout_span_ghz"].default is None
    assert spec["allow_adjacent_multiplex"].default is False
    task = CheckAdaptiveChevron()
    assert task.run_parameters["multiplex_qubits"].get_value() is False


def test_batch_run_measures_a_mux_with_the_multiplexed_shim(monkeypatch) -> None:
    task, _ = _task(monkeypatch)
    calls, fake = _fake_chevron()
    monkeypatch.setattr(check_adaptive_chevron, "multiplexed_adaptive_chevron", fake)
    exp = FakeExperiment()

    result = task.batch_runner.run(cast("QubexBackend", FakeBackend(exp)), ["0", "1", "2", "3"])

    assert len(calls) == 1
    call = calls[0]
    assert call["exp"] is exp
    assert call["targets"] == ["Q00", "Q01", "Q02", "Q03"]
    assert call["frequencies"] == pytest.approx({"Q00": 4.0, "Q01": 4.1, "Q02": 4.2, "Q03": 4.3})
    assert call["amplitudes"] == dict.fromkeys(call["targets"], 0.05)
    assert call["readout_frequencies"]["Q03"] == pytest.approx(10.15)
    assert call["readout_amplitudes"]["Q01"] == pytest.approx(0.02)
    assert call["mux_slots"] == {"Q00": 0, "Q01": 1, "Q02": 2, "Q03": 3}
    assert call["mux_units"] == [["Q00", "Q01", "Q02", "Q03"]]
    assert call["max_readout_span_ghz"] == pytest.approx(0.375)
    assert call["allow_adjacent"] is False
    assert call["n_shots"] == 256
    assert call["plot"] is False
    # Each control carrier follows its qubit, as in run().
    assert {"Q02": pytest.approx(4.2)} in exp.modified_frequency_calls
    raw = result.raw_result
    assert raw["control_amplitude_used"] == dict.fromkeys(call["targets"], 0.05)
    assert raw["readout_amplitude_used"]["Q02"] == pytest.approx(0.03)
    assert [attempt["accepted"] for attempt in raw["attempts"]["Q01"]] == [True]
    assert raw["input_errors"] == {}


def test_batch_run_measures_every_mux_in_one_call(monkeypatch) -> None:
    task, _ = _task(monkeypatch)
    calls, fake = _fake_chevron()
    monkeypatch.setattr(check_adaptive_chevron, "multiplexed_adaptive_chevron", fake)

    task.batch_runner.run(cast("QubexBackend", FakeBackend(FakeExperiment())), ["0", "3", "4"])

    (call,) = calls
    assert call["targets"] == ["Q00", "Q03", "Q04"]
    assert call["mux_units"] == [["Q00", "Q03"], ["Q04"]]
    assert call["mux_slots"] == {"Q00": 0, "Q03": 3, "Q04": 0}
    assert call["readout_frequencies"]["Q04"] == pytest.approx(10.2)


def test_retry_rounds_combine_the_failing_qubits_of_every_mux(monkeypatch) -> None:
    task, _ = _task(monkeypatch, retry_power_offsets_db=[10.0])
    retry = 0.05 * 10 ** (10 / 20)
    calls, fake = _fake_chevron({("Q01", 0.05): 2.0, ("Q04", 0.05): 2.0})
    monkeypatch.setattr(check_adaptive_chevron, "multiplexed_adaptive_chevron", fake)

    result = task.batch_runner.run(
        cast("QubexBackend", FakeBackend(FakeExperiment())), ["0", "1", "4"]
    )

    assert [call["targets"] for call in calls] == [["Q00", "Q01", "Q04"], ["Q01", "Q04"]]
    assert [call["mux_units"] for call in calls] == [[["Q00", "Q01"], ["Q04"]], [["Q01"], ["Q04"]]]
    assert calls[1]["amplitudes"] == pytest.approx({"Q01": retry, "Q04": retry})
    assert calls[1]["mux_slots"] == {"Q01": 1, "Q04": 0}
    raw = result.raw_result
    assert [attempt["accepted"] for attempt in raw["attempts"]["Q04"]] == [False, True]


def test_retries_rerun_only_the_failing_qubits(monkeypatch) -> None:
    task, _ = _task(monkeypatch, retry_power_offsets_db=[10.0, 20.0])
    retry = 0.05 * 10 ** (10 / 20)
    weak = {("Q01", 0.05): 2.0, ("Q03", 0.05): 2.0, ("Q03", round(retry, 4)): 2.0}
    calls, fake = _fake_chevron(weak)
    monkeypatch.setattr(check_adaptive_chevron, "multiplexed_adaptive_chevron", fake)

    result = task.batch_runner.run(
        cast("QubexBackend", FakeBackend(FakeExperiment())), ["0", "1", "2", "3"]
    )

    assert [call["targets"] for call in calls] == [
        ["Q00", "Q01", "Q02", "Q03"],
        ["Q01", "Q03"],
        ["Q03"],
    ]
    assert calls[1]["amplitudes"] == pytest.approx({"Q01": retry, "Q03": retry})
    assert calls[2]["amplitudes"] == pytest.approx({"Q03": 0.5})
    raw = result.raw_result
    assert raw["control_amplitude_used"] == pytest.approx(
        {"Q00": 0.05, "Q01": retry, "Q02": 0.05, "Q03": 0.5}
    )
    assert [attempt["accepted"] for attempt in raw["attempts"]["Q01"]] == [False, True]
    assert [attempt["accepted"] for attempt in raw["attempts"]["Q00"]] == [True]
    assert raw["target_amplitudes"]["Q01"] == pytest.approx(retry * 1.2)


def test_every_attempt_failing_keeps_the_strongest_peak(monkeypatch) -> None:
    task, _ = _task(monkeypatch, retry_power_offsets_db=[10.0])
    retry = 0.05 * 10 ** (10 / 20)
    calls, fake = _fake_chevron({("Q00", 0.05): 4.0, ("Q00", round(retry, 4)): 1.0})
    monkeypatch.setattr(check_adaptive_chevron, "multiplexed_adaptive_chevron", fake)

    result = task.batch_runner.run(cast("QubexBackend", FakeBackend(FakeExperiment())), ["0", "1"])

    assert len(calls) == 2
    raw = result.raw_result
    assert raw["control_amplitude_used"]["Q00"] == pytest.approx(0.05)
    assert raw["peak_background_rms_ratios"]["Q00"] == 4.0


def test_postprocess_reads_each_qubit_from_the_batch_result(monkeypatch) -> None:
    task, _ = _task(monkeypatch, retry_power_offsets_db=[])
    _calls, fake = _fake_chevron({("Q01", 0.05): 2.0})
    monkeypatch.setattr(check_adaptive_chevron, "multiplexed_adaptive_chevron", fake)
    backend = cast("QubexBackend", FakeBackend(FakeExperiment()))
    run_result = task.batch_runner.run(backend, ["0", "1"])

    passed = task.postprocess(backend, "exec-1", run_result, "0")
    assert passed.validation_error is None
    assert passed.output_parameters["qubit_frequency"].value == pytest.approx(4.001)
    assert passed.output_parameters["control_amplitude"].value == pytest.approx(0.06)
    # The marked measurement figure is added; Q01's figures are left out.
    assert len(passed.figures) == 4

    failed = task.postprocess(backend, "exec-1", run_result, "1")
    assert failed.validation_error is not None
    assert "peak/background RMS ratio for Q01 is below minimum 5.0" in failed.validation_error
    assert failed.output_parameters["qubit_frequency"].value == pytest.approx(4.101)


def test_postprocess_builds_separate_outputs_for_each_batch_qid(monkeypatch) -> None:
    task, _ = _task(monkeypatch, retry_power_offsets_db=[])
    _calls, fake = _fake_chevron({("Q01", 0.05): 2.0})
    monkeypatch.setattr(check_adaptive_chevron, "multiplexed_adaptive_chevron", fake)
    backend = cast("QubexBackend", FakeBackend(FakeExperiment()))
    run_result = task.batch_runner.run(backend, ["0", "1"])
    shared_before = task.output_parameters["qubit_frequency"].model_copy()

    first = task.postprocess(backend, "exec-1", run_result, "0")
    second = task.postprocess(backend, "exec-1", run_result, "1")

    # The executor may keep qid 0's result while qid 1 is postprocessed.
    assert first.output_parameters["qubit_frequency"].value == pytest.approx(4.001)
    assert second.output_parameters["qubit_frequency"].value == pytest.approx(4.101)
    assert (
        first.output_parameters["qubit_frequency"]
        is not (second.output_parameters["qubit_frequency"])
    )
    assert task.output_parameters["qubit_frequency"].value == shared_before.value
    assert task.output_parameters["qubit_frequency"].execution_id == shared_before.execution_id


def test_qubit_without_inputs_fails_alone(monkeypatch) -> None:
    task, calibrations = _task(monkeypatch)
    del calibrations["1"]["coarse_control_amplitude"]
    calls, fake = _fake_chevron()
    monkeypatch.setattr(check_adaptive_chevron, "multiplexed_adaptive_chevron", fake)
    backend = cast("QubexBackend", FakeBackend(FakeExperiment()))

    run_result = task.batch_runner.run(backend, ["0", "1", "2"])

    assert [call["targets"] for call in calls] == [["Q00", "Q02"]]
    failed = task.postprocess(backend, "exec-1", run_result, "1")
    assert failed.validation_error is not None
    assert "coarse_control_amplitude" in failed.validation_error
    assert failed.output_parameters["qubit_frequency"].value is None
    assert task.postprocess(backend, "exec-1", run_result, "2").validation_error is None


def test_snapshot_inputs_cannot_be_replayed_as_a_batch(monkeypatch) -> None:
    task, _ = _task(monkeypatch)
    task.input_parameters_from_snapshot = True
    calls, fake = _fake_chevron()
    monkeypatch.setattr(check_adaptive_chevron, "multiplexed_adaptive_chevron", fake)
    backend = cast("QubexBackend", FakeBackend(FakeExperiment()))

    run_result = task.batch_runner.run(backend, ["0", "1"])

    assert calls == []
    failed = task.postprocess(backend, "exec-1", run_result, "0")
    assert failed.validation_error is not None
    assert "snapshot" in failed.validation_error


def test_batch_without_multiplexing_runs_qubex_per_qubit(monkeypatch) -> None:
    task, _ = _task(monkeypatch, multiplex=False)
    shim_calls, fake = _fake_chevron()
    monkeypatch.setattr(check_adaptive_chevron, "multiplexed_adaptive_chevron", fake)
    qubex_calls: list[dict[str, Any]] = []

    def qubex_adaptive(**kwargs: Any) -> SimpleNamespace:
        qubex_calls.append(kwargs)
        (label,) = kwargs["targets"]
        return SimpleNamespace(
            data={
                "resonant_frequencies": {label: 4.5},
                "target_amplitudes": {label: 0.07},
                "peak_background_rms_ratios": {label: 9.0},
            },
            figures={f"{label}_measurement": go.Figure()},
        )

    monkeypatch.setattr(
        check_adaptive_chevron, "estimate_qubit_frequency_from_chevron_adaptive", qubex_adaptive
    )
    exp = FakeExperiment()
    exp.params.readout_amplitude["Q00"] = 0.9

    result = task.batch_runner.run(cast("QubexBackend", FakeBackend(exp)), ["0", "1"])

    assert shim_calls == []
    assert [call["targets"] for call in qubex_calls] == [["Q00"], ["Q01"]]
    assert exp.modified_frequency_calls[0] == {"Q00": pytest.approx(4.0), "RQ00": 10.0}
    # The readout amplitude is only set while its qubit is measured.
    assert exp.params.readout_amplitude == {"Q00": 0.9}
    assert result.raw_result["resonant_frequencies"] == {"Q00": 4.5, "Q01": 4.5}
    assert set(result.raw_result["figures"]) == {"Q00_measurement", "Q01_measurement"}


def test_sequential_batch_across_muxes_reads_each_qubits_stored_inputs(monkeypatch) -> None:
    task, calibrations = _task(monkeypatch, multiplex=False)
    del calibrations["4"]["coarse_control_amplitude"]
    calibrations["5"] = _calibration("5")
    qubex_calls: list[dict[str, Any]] = []

    def qubex_adaptive(**kwargs: Any) -> SimpleNamespace:
        qubex_calls.append(kwargs)
        (label,) = kwargs["targets"]
        return SimpleNamespace(
            data={
                "resonant_frequencies": {label: 4.5},
                "target_amplitudes": {label: 0.07},
                "peak_background_rms_ratios": {label: 9.0},
            },
            figures={f"{label}_measurement": go.Figure()},
        )

    monkeypatch.setattr(
        check_adaptive_chevron, "estimate_qubit_frequency_from_chevron_adaptive", qubex_adaptive
    )
    exp = FakeExperiment()
    backend = cast("QubexBackend", FakeBackend(exp))

    result = task.batch_runner.run(backend, ["0", "4", "5"])

    # Nothing populated the shared inputs; each qubit used its own stored calibration.
    assert task.input_parameters["readout_frequency"].value is None
    assert [call["targets"] for call in qubex_calls] == [["Q00"], ["Q05"]]
    assert {"Q05": pytest.approx(4.5), "RQ05": pytest.approx(10.25)} in (
        exp.modified_frequency_calls
    )
    assert result.raw_result["resonant_frequencies"] == {"Q00": 4.5, "Q05": 4.5}
    assert task.postprocess(backend, "exec-1", result, "4").validation_error is not None
    assert task.postprocess(backend, "exec-1", result, "5").validation_error is None


def test_a_qubit_keeps_one_payload_across_retry_rounds() -> None:
    from qdash_qubex.tasks.one_qubit_coarse._adaptive_chevron import (
        Attempt,
        AttemptLog,
        select_attempt,
    )

    def round_result(ratio: float | None, tag: str) -> dict[str, Any]:
        # A round's result also carries another qubit's traces and figures.
        return {
            "peak_background_rms_ratios": {"Q00": ratio, "Q01": 9.0},
            "results": {"Q00": {"tag": tag}, "Q01": {"tag": tag}},
            "figures": {"Q00_measurement": tag, "Q01_measurement": tag},
            "time_range": [0.0, 1.0],
            "detuning_range": [-0.05, 0.05],
        }

    for ratios in ([2.0, 4.0, 3.0], [None, None, None], [None, 1.0, None], [4.0, 4.0, 1.0]):
        log = AttemptLog("Q00")
        attempts: list[Attempt] = []
        for index, ratio in enumerate(ratios):
            result = round_result(ratio, f"round{index}")
            log.record(0.05 * (index + 1), result, "weak peak")
            attempts.append((0.05 * (index + 1), result, "weak peak"))

        expected_amplitude, expected, _ = select_attempt(attempts, "Q00")
        assert log.selected is not None
        amplitude, payload, _ = log.selected
        assert amplitude == expected_amplitude
        assert payload["results"] == {"Q00": expected["results"]["Q00"]}
        # Only Q00's own figures and traces survive the round.
        assert payload["figures"] == {"Q00_measurement": expected["figures"]["Q00_measurement"]}
        assert len(log.summaries) == len(ratios)

    log = AttemptLog("Q00")
    log.record(0.05, round_result(2.0, "weak"), "weak peak")
    log.record(0.1, round_result(1.0, "accepted"), None)
    assert log.selected is not None
    assert log.selected[2] is None
    assert log.selected[1]["results"] == {"Q00": {"tag": "accepted"}}
    assert log.last_error is None


def test_merged_result_shape_is_unchanged_by_bounded_retention(monkeypatch) -> None:
    task, _ = _task(monkeypatch, retry_power_offsets_db=[10.0])
    calls, fake = _fake_chevron({("Q01", 0.05): 2.0})
    monkeypatch.setattr(check_adaptive_chevron, "multiplexed_adaptive_chevron", fake)

    raw = task.batch_runner.run(
        cast("QubexBackend", FakeBackend(FakeExperiment())), ["0", "1"]
    ).raw_result

    assert len(calls) == 2
    assert set(raw) == {
        "results",
        "search_results",
        "resonant_frequencies",
        "target_amplitudes",
        "peak_background_rms_ratios",
        "figures",
        "control_amplitude_used",
        "attempts",
        "readout_amplitude_used",
        "input_errors",
        "time_range",
        "detuning_range",
    }
    assert sorted(raw["figures"]) == sorted(
        f"{label}_{kind}"
        for label in ("Q00", "Q01")
        for kind in ("measurement", "transform", "search_measurement")
    )
    assert [attempt["accepted"] for attempt in raw["attempts"]["Q01"]] == [False, True]
