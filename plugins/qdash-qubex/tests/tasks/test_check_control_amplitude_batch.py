"""Batch execution of CheckControlAmplitude with and without qubit multiplexing."""

from __future__ import annotations

from contextlib import contextmanager, nullcontext
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import numpy as np
import plotly.graph_objects as go
import pytest

from qdash.common.mux_mapping import MuxMapping
from qdash.plugin_sdk import RunParameterModel
from qdash_qubex.tasks._runtime import batch_inputs
from qdash_qubex.tasks.cw._control_amplitude import batch as control_amplitude_batch
from qdash_qubex.tasks.cw._control_amplitude import fit as control_amplitude_fit
from qdash_qubex.tasks.cw._control_amplitude.batch import run_retry_rounds
from qdash_qubex.tasks.cw._control_amplitude.fit import AttemptFit
from qdash_qubex.tasks.cw.check_control_amplitude import CheckControlAmplitude

if TYPE_CHECKING:
    from collections.abc import Generator

    from qdash_qubex.backend import QubexBackend
else:
    QubexBackend = Any

RETRY = 0.05 * 10 ** (10 / 20)


class FakeExperiment:
    readout_duration = 1024.0

    def __init__(self) -> None:
        self.calib_note = SimpleNamespace(save=lambda: None)
        self.resonance_calls: list[dict[str, Any]] = []
        self.modified_frequency_calls: list[dict[str, float]] = []

    def get_qubit_label(self, qid: int) -> str:
        return f"Q{qid:02d}"

    def modified_frequencies(self, frequencies: dict[str, float]) -> Any:
        self.modified_frequency_calls.append(dict(frequencies))
        return nullcontext()

    def measure_qubit_resonance(self, label: str, **kwargs: Any) -> dict[str, Any]:
        self.resonance_calls.append({"label": label, **kwargs})
        return _payload(label, kwargs["frequency_range"], kwargs["control_amplitude"], 0.98)


class FakeBackend:
    def __init__(self, exp: FakeExperiment) -> None:
        self.exp = exp
        self.config: dict[str, Any] = {}

    def get_instance(self) -> FakeExperiment:
        return self.exp

    def ensure_mux_mapping_compatible(self) -> MuxMapping:
        return MuxMapping.legacy()


def _payload(label: str, sweep: Any, amplitude: float, r2: float) -> dict[str, Any]:
    """A fit centered on the sweep whose amplitude estimate is twice the drive."""
    sweep = np.asarray(sweep, dtype=float)
    return {
        "frequency_range": sweep,
        "phases": np.zeros(sweep.size),
        "estimated_amplitude": 2 * amplitude,
        "rabi_rate": 0.0125 / 2,
        "f0": float(sweep[sweep.size // 2]) + 0.0001,
        "r2": r2,
        "fig": go.Figure(layout={"title": {"text": f"{label}@{amplitude:.4g}"}}),
    }


def _calibration(qid: str) -> dict[str, Any]:
    index = int(qid)
    return {
        "control_frequency": {"value": 4.0 + 0.1 * index, "unit": "GHz"},
        "readout_frequency": {"value": 10.0 + 0.05 * index, "unit": "GHz"},
        "readout_amplitude": {"value": 0.01 * (index + 1), "unit": "a.u."},
        "coarse_control_amplitude": {"value": 0.05, "unit": "a.u."},
    }


def _task(monkeypatch: pytest.MonkeyPatch, *, multiplex: bool = True, **run: Any):
    task = CheckControlAmplitude()
    task.run_parameters["multiplex_qubits"] = RunParameterModel(value=multiplex, value_type="bool")
    for name, value in run.items():
        task.run_parameters[name] = RunParameterModel(value=value, value_type="list")
    calibrations = {qid: _calibration(qid) for qid in ("0", "1", "2", "3", "4")}
    monkeypatch.setattr(
        batch_inputs, "stored_calibration", lambda _backend, qid: calibrations.get(qid, {})
    )
    monkeypatch.setattr(task, "get_resonator_label", lambda _backend, qid: f"RQ{int(qid):02d}")
    # The detrended refit needs real phase data; these tests gate on the raw fit.
    monkeypatch.setattr(control_amplitude_fit, "detrended_fit", lambda *_args: None)
    return task, calibrations


def _fake_shim(
    monkeypatch: pytest.MonkeyPatch, r2: dict[tuple[str, float], float] | None = None
) -> list[dict[str, Any]]:
    """A multiplexed resonance stub; ``r2[(label, amplitude)]`` sets a fit's R²."""
    calls: list[dict[str, Any]] = []

    def run(exp: Any, targets: list[str], **kwargs: Any) -> dict[str, Any]:
        calls.append({"exp": exp, "targets": list(targets), **kwargs})
        return {
            label: SimpleNamespace(
                data=_payload(
                    label,
                    kwargs["frequency_ranges"][label],
                    kwargs["control_amplitudes"][label],
                    (r2 or {}).get((label, round(kwargs["control_amplitudes"][label], 4)), 0.98),
                )
            )
            for label in targets
        }

    monkeypatch.setattr(control_amplitude_batch, "multiplexed_measure_qubit_resonance", run)
    return calls


def _backend(exp: FakeExperiment | None = None) -> QubexBackend:
    return cast("QubexBackend", FakeBackend(exp or FakeExperiment()))


def test_multiplexing_is_off_by_default_and_restored_for_old_snapshots() -> None:
    spec = CheckControlAmplitude.run_spec
    assert spec["multiplex_qubits"].default is False
    assert spec["max_readout_span_ghz"].default is None
    assert spec["allow_adjacent_multiplex"].default is False
    task = CheckControlAmplitude()
    for name in ("multiplex_qubits", "max_readout_span_ghz", "allow_adjacent_multiplex"):
        del task.run_parameters[name]

    task.resolve_run_parameters(_backend(), "0")

    assert task.run_parameters["multiplex_qubits"].get_value() is False
    # Without multiplexing the span is unused, so it is not resolved from the backend.
    assert task.run_parameters["max_readout_span_ghz"].value is None


class Quel3Experiment(FakeExperiment):
    system_manager = SimpleNamespace(backend_kind="quel3")


@pytest.mark.parametrize(
    ("exp", "explicit", "expected"),
    [
        (FakeExperiment(), None, 0.375),
        (Quel3Experiment(), None, 0.95),
        (Quel3Experiment(), 0.2, 0.2),
    ],
    ids=["quel1-default", "quel3-default", "quel3-explicit-override"],
)
def test_blank_readout_span_resolves_from_backend_and_override_is_kept(
    monkeypatch, exp: FakeExperiment, explicit: float | None, expected: float
) -> None:
    task, _ = _task(monkeypatch)
    task.run_parameters["max_readout_span_ghz"].value = explicit
    calls = _fake_shim(monkeypatch)

    task.resolve_run_parameters(_backend(exp), "0")
    task.batch_runner.run(_backend(exp), ["0", "1", "2", "3"])

    assert task.run_parameters["max_readout_span_ghz"].get_value() == pytest.approx(expected)
    assert calls[0]["max_readout_span_ghz"] == pytest.approx(expected)


def test_batch_run_scans_every_mux_in_one_call_with_its_own_inputs(monkeypatch) -> None:
    task, calibrations = _task(monkeypatch)
    calibrations["1"]["coarse_qubit_frequency"] = calibrations["1"].pop("control_frequency")
    calibrations["2"]["resonator_frequency"] = calibrations["2"].pop("readout_frequency")
    calls = _fake_shim(monkeypatch)
    exp = FakeExperiment()

    result = task.batch_runner.run(_backend(exp), ["0", "1", "2", "3", "4"])

    assert [call["targets"] for call in calls] == [["Q00", "Q01", "Q02", "Q03", "Q04"]]
    call = calls[0]
    assert call["exp"] is exp
    assert call["mux_units"] == [["Q00", "Q01", "Q02", "Q03"], ["Q04"]]
    np.testing.assert_allclose(call["frequency_ranges"]["Q01"], task._build_frequency_range(4.1))
    assert call["control_amplitudes"] == dict.fromkeys(call["targets"], 0.05)
    assert call["readout_frequencies"] == pytest.approx(
        {"Q00": 10.0, "Q01": 10.05, "Q02": 10.1, "Q03": 10.15, "Q04": 10.2}
    )
    assert call["readout_amplitudes"]["Q02"] == pytest.approx(0.03)
    assert call["mux_slots"] == {"Q00": 0, "Q01": 1, "Q02": 2, "Q03": 3, "Q04": 0}
    assert call["target_rabi_rate"] == pytest.approx(0.0125)
    assert call["shots"] == 8192
    assert call["simultaneous_drive"] is True
    assert call["max_readout_span_ghz"] == pytest.approx(0.375)
    assert call["allow_adjacent"] is False
    assert exp.resonance_calls == []
    raw = result.raw_result
    assert set(raw) == {"Q00", "Q01", "Q02", "Q03", "Q04"}
    assert raw["Q01"]["fit_accepted"] is True
    assert raw["Q01"]["estimated_amplitude"] == pytest.approx(0.1)


def test_batch_without_target_rabi_rate_uses_the_declared_default(monkeypatch) -> None:
    task, _ = _task(monkeypatch)
    del task.run_parameters["target_rabi_rate"]
    calls = _fake_shim(monkeypatch)

    task.batch_runner.run(_backend(), ["0", "1"])

    default = CheckControlAmplitude.run_spec["target_rabi_rate"].default
    assert calls[0]["target_rabi_rate"] == pytest.approx(default)


def test_each_measurement_unit_runs_inside_the_quel3_port_workaround(monkeypatch) -> None:
    task, _ = _task(monkeypatch, retry_power_offsets_db=[10.0])
    events: list[tuple[str, Any, list[str]]] = []

    @contextmanager
    def workaround(exp: Any, targets: list[str]) -> Generator[None, None, None]:
        events.append(("enter", exp, list(targets)))
        try:
            yield
        finally:
            events.append(("exit", exp, list(targets)))

    monkeypatch.setattr(control_amplitude_batch, "quel3_sweep_ports_workaround", workaround)
    shim_calls = _fake_shim(monkeypatch, {("Q01", 0.05): 0.2})
    measure = control_amplitude_batch.multiplexed_measure_qubit_resonance

    def scanning_shim(exp: Any, targets: list[str], **kwargs: Any) -> dict[str, Any]:
        # The shim enters drive_context around each set of qubits it scans together.
        with kwargs["drive_context"](targets):
            events.append(("measure", exp, list(targets)))
            return measure(exp, targets, **kwargs)

    monkeypatch.setattr(
        control_amplitude_batch, "multiplexed_measure_qubit_resonance", scanning_shim
    )
    exp = FakeExperiment()

    task.batch_runner.run(_backend(exp), ["0", "1", "4"])

    assert [call["targets"] for call in shim_calls] == [["Q00", "Q01", "Q04"], ["Q01"]]
    assert events == [
        ("enter", exp, ["Q00", "Q01", "Q04"]),
        ("measure", exp, ["Q00", "Q01", "Q04"]),
        ("exit", exp, ["Q00", "Q01", "Q04"]),
        ("enter", exp, ["Q01"]),
        ("measure", exp, ["Q01"]),
        ("exit", exp, ["Q01"]),
    ]


def test_quel3_port_workaround_is_a_no_op_off_quel3(monkeypatch) -> None:
    task, _ = _task(monkeypatch)
    shim_calls = _fake_shim(monkeypatch)

    task.batch_runner.run(_backend(), ["0", "1"])

    # FakeExperiment has no QuEL-3 system manager, so the real workaround passes through.
    with shim_calls[0]["drive_context"](["Q00", "Q01"]):
        pass


def test_retries_rerun_only_the_qubits_not_yet_accepted(monkeypatch) -> None:
    task, _ = _task(monkeypatch, retry_power_offsets_db=[10.0, 20.0])
    weak = {("Q01", 0.05): 0.2, ("Q03", 0.05): 0.2, ("Q03", round(RETRY, 4)): 0.3}
    calls = _fake_shim(monkeypatch, weak)

    result = task.batch_runner.run(_backend(), ["0", "1", "2", "3"])

    assert [call["targets"] for call in calls] == [
        ["Q00", "Q01", "Q02", "Q03"],
        ["Q01", "Q03"],
        ["Q03"],
    ]
    assert calls[1]["control_amplitudes"] == pytest.approx({"Q01": RETRY, "Q03": RETRY})
    assert calls[2]["control_amplitudes"] == pytest.approx({"Q03": 0.5})
    raw = result.raw_result
    assert [attempt["accepted"] for attempt in raw["Q01"]["attempts"]] == [False, True]
    assert raw["Q01"]["control_amplitude"] == pytest.approx(RETRY)
    assert [attempt["accepted"] for attempt in raw["Q00"]["attempts"]] == [True]
    assert raw["Q03"]["control_amplitude"] == pytest.approx(0.5)
    assert raw["Q03"]["fig"].layout.title.text == "Q03@0.5"


def test_every_attempt_failing_keeps_the_best_r2(monkeypatch) -> None:
    task, _ = _task(monkeypatch, retry_power_offsets_db=[10.0])
    calls = _fake_shim(monkeypatch, {("Q00", 0.05): 0.4, ("Q00", round(RETRY, 4)): 0.1})

    result = task.batch_runner.run(_backend(), ["0", "1"])

    assert [call["targets"] for call in calls] == [["Q00", "Q01"], ["Q00"]]
    raw = result.raw_result["Q00"]
    assert raw["fit_accepted"] is False
    assert raw["r2"] == pytest.approx(0.4)
    assert raw["control_amplitude"] == pytest.approx(0.05)
    assert raw["min_r2"] == pytest.approx(0.5)


def test_postprocess_reads_each_qubits_own_inputs(monkeypatch) -> None:
    task, calibrations = _task(monkeypatch, retry_power_offsets_db=[])
    calibrations["1"]["coarse_control_amplitude"]["value"] = 0.3
    _fake_shim(monkeypatch, {("Q00", 0.05): 0.1})
    backend = _backend()
    run_result = task.batch_runner.run(backend, ["0", "1"])

    rejected = task.postprocess(backend, "0", run_result)
    floored = task.postprocess(backend, "1", run_result)

    # A rejected fit keeps this qubit's own control frequency and seed.
    assert rejected.output_parameters["coarse_qubit_frequency"].value == pytest.approx(4.0)
    assert rejected.output_parameters["coarse_control_amplitude"].value == pytest.approx(0.05)
    assert rejected.warnings[0].code == "low_fit_r2"
    # Q01's estimate 2 * 0.3 = 0.6 is above its own 0.3 floor.
    assert floored.output_parameters["coarse_control_amplitude"].value == pytest.approx(0.6)
    assert floored.output_parameters["coarse_qubit_frequency"].value == pytest.approx(
        run_result.raw_result["Q01"]["f0"]
    )


def test_qubit_without_inputs_fails_alone(monkeypatch) -> None:
    task, calibrations = _task(monkeypatch)
    del calibrations["1"]["coarse_control_amplitude"]
    calls = _fake_shim(monkeypatch)
    backend = _backend()

    run_result = task.batch_runner.run(backend, ["0", "1", "2"])

    assert [call["targets"] for call in calls] == [["Q00", "Q02"]]
    failed = task.postprocess(backend, "1", run_result)
    assert failed.validation_error is not None
    assert "coarse_control_amplitude" in failed.validation_error
    assert failed.output_parameters == {}
    assert task.postprocess(backend, "2", run_result).validation_error is None


def test_snapshot_inputs_cannot_be_replayed_as_a_batch(monkeypatch) -> None:
    task, _ = _task(monkeypatch)
    task.input_parameters_from_snapshot = True
    calls = _fake_shim(monkeypatch)
    backend = _backend()

    run_result = task.batch_runner.run(backend, ["0", "1"])

    assert calls == []
    assert run_result.raw_result == {}
    failed = task.postprocess(backend, "0", run_result)
    assert failed.validation_error is not None
    assert "snapshot" in failed.validation_error


def test_batch_without_multiplexing_runs_each_qubit_with_its_inputs(monkeypatch) -> None:
    task, _ = _task(monkeypatch, multiplex=False)
    shim_calls = _fake_shim(monkeypatch)
    exp = FakeExperiment()
    shared = task.input_parameters

    result = task.batch_runner.run(_backend(exp), ["0", "1"])

    assert shim_calls == []
    assert [call["label"] for call in exp.resonance_calls] == ["Q00", "Q01"]
    assert exp.resonance_calls[1]["readout_amplitude"] == pytest.approx(0.02)
    np.testing.assert_allclose(
        exp.resonance_calls[1]["frequency_range"], task._build_frequency_range(4.1)
    )
    assert exp.modified_frequency_calls[1] == pytest.approx({"Q01": 4.1, "RQ01": 10.05})
    assert task.input_parameters is shared
    assert set(result.raw_result) == {"Q00", "Q01"}
    postprocessed = task.postprocess(_backend(exp), "1", result)
    assert postprocessed.output_parameters["coarse_control_amplitude"].value == pytest.approx(0.1)


def test_retry_rounds_stop_when_no_amplitude_is_left() -> None:
    def fit(accepted: bool) -> AttemptFit:
        return AttemptFit(0.1, "raw", 0.9, 4.0, 0.01, 0.1, None, accepted, "x")

    rounds: list[dict[str, float]] = []

    def measure(amplitudes: dict[str, float]) -> dict[str, dict[str, Any]]:
        rounds.append(dict(amplitudes))
        return {label: {} for label in amplitudes}

    attempts = run_retry_rounds(
        {"A": [0.1, 0.2], "B": [0.1]}, measure, lambda *_args: fit(accepted=False)
    )

    assert rounds == [{"A": 0.1, "B": 0.1}, {"A": 0.2}]
    assert [len(attempts[label]) for label in ("A", "B")] == [2, 1]


def test_retry_rounds_combine_the_remaining_qubits_of_every_mux(monkeypatch) -> None:
    task, _ = _task(monkeypatch, retry_power_offsets_db=[10.0])
    calls = _fake_shim(monkeypatch, {("Q01", 0.05): 0.2, ("Q04", 0.05): 0.2})

    result = task.batch_runner.run(_backend(), ["0", "1", "2", "4"])

    assert [call["targets"] for call in calls] == [["Q00", "Q01", "Q02", "Q04"], ["Q01", "Q04"]]
    assert [call["mux_units"] for call in calls] == [
        [["Q00", "Q01", "Q02"], ["Q04"]],
        [["Q01"], ["Q04"]],
    ]
    assert calls[1]["control_amplitudes"] == pytest.approx({"Q01": RETRY, "Q04": RETRY})
    assert calls[1]["mux_slots"] == {"Q01": 1, "Q04": 0}
    raw = result.raw_result
    assert [attempt["accepted"] for attempt in raw["Q04"]["attempts"]] == [False, True]


def test_a_port_left_unrestored_in_a_multi_mux_round_aborts_the_batch(monkeypatch) -> None:
    from qdash_qubex.tasks._runtime.quel3_workarounds import Quel3PortRestoreError

    task, _ = _task(monkeypatch)
    calls: list[list[str]] = []

    def run(_exp: Any, targets: list[str], **_kwargs: Any) -> dict[str, Any]:
        calls.append(list(targets))
        raise Quel3PortRestoreError("port unit0:tx_p02")

    monkeypatch.setattr(control_amplitude_batch, "multiplexed_measure_qubit_resonance", run)

    with pytest.raises(Quel3PortRestoreError, match="unit0:tx_p02"):
        task.batch_runner.run(_backend(), ["0", "4"])
    assert calls == [["Q00", "Q04"]]
