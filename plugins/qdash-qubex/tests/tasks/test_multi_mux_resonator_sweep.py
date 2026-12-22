"""Multi-MUX resonator spectroscopy: several MUXes swept in one measurement per point."""

from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import MagicMock

import numpy as np
import pytest

from qdash_qubex.tasks.cw import check_resonator_spectroscopy as module
from qdash_qubex.tasks.cw._resonator_sweep import (
    centered_multi_mux_resonator_spectroscopy,
    supports_multi_mux_sweep,
)
from qdash_qubex.tasks.cw.check_resonator_spectroscopy import (
    MUX_TARGETS_KEY,
    CheckResonatorSpectroscopy,
    _sweep_for_qid,
)

if TYPE_CHECKING:
    from collections.abc import Generator

    from qdash_qubex.backend import QubexBackend
else:
    QubexBackend = Any

FREQUENCIES = np.round(np.arange(10.0, 10.2, 0.002), 6)
TAU = 30.0
RESONANCE_BY_QUBIT = {"Q00": 10.05, "Q04": 10.13, "Q08": 10.09}


def _phase(qubit: str, frequency: float) -> float:
    """Phase response of one resonator: a 2 pi step through the resonance."""
    return float(2 * np.arctan((frequency - RESONANCE_BY_QUBIT[qubit]) / 0.004))


def _segments(split: int) -> list[SimpleNamespace]:
    """Two sweep segments; the second re-measures the last point of the first."""
    first = list(range(split))
    second = list(range(split, FREQUENCIES.size))
    return [
        SimpleNamespace(
            indices=first,
            values=FREQUENCIES[first],
            reference_value=None,
            configuration=("cfg", 0),
        ),
        SimpleNamespace(
            indices=second,
            values=FREQUENCIES[second],
            reference_value=float(FREQUENCIES[split - 1]),
            configuration=("cfg", 1),
        ),
    ]


class FakeSystemManager:
    def __init__(self, splits: dict[str, int]) -> None:
        self.splits = splits
        self.applied: list[list[tuple[str, int]]] = [[]]

    def plan_frequency_sweep(self, read_label: str, frequencies: Any, **kwargs: Any) -> Any:
        assert kwargs == {"subrange_width": 0.3, "overlap": True}
        np.testing.assert_allclose(frequencies, FREQUENCIES)
        return _segments(self.splits.get(read_label, 40))

    @contextmanager
    def modified_sweep_configuration(self, configuration: Any) -> Generator[None, None, None]:
        self.applied[-1].append(configuration)
        yield


class FakeMeasurement:
    def __init__(self, ctx: FakeContext) -> None:
        self.ctx = ctx
        self.calls: list[dict[str, Any]] = []

    def measure(self, waveforms: dict[str, Any], **kwargs: Any) -> Any:
        frequencies = dict(self.ctx.frequencies)
        self.calls.append({"targets": sorted(waveforms), "frequencies": frequencies, **kwargs})
        data = {}
        for qubit in waveforms:
            frequency = frequencies[f"R{qubit}"]
            signal = np.exp(1j * (_phase(qubit, frequency) - 2 * np.pi * frequency * TAU))
            data[qubit] = SimpleNamespace(kerneled=np.asarray([signal]))
        return SimpleNamespace(data=data)


class FakeContext:
    readout_duration = 1024
    readout_pre_margin = 32
    readout_post_margin = 128

    def __init__(self, splits: dict[str, int]) -> None:
        self.system_manager = FakeSystemManager(splits)
        self.measurement = FakeMeasurement(self)
        self.frequencies: dict[str, float] = {}
        self.experiment_system = SimpleNamespace(
            get_mux_by_qubit=lambda label: SimpleNamespace(label=f"MUX{int(label[1:]) // 4:02d}")
        )

    def resolve_read_label(self, label: str) -> str:
        return f"R{label}"

    def resolve_qubit_label(self, label: str) -> str:
        return label

    @contextmanager
    def modified_frequencies(self, frequencies: dict[str, float]) -> Generator[None, None, None]:
        self.frequencies = dict(frequencies)
        try:
            yield
        finally:
            self.frequencies = {}


class MultiMuxExperiment:
    """Experiment exposing the Qubex primitives the multi-MUX sweep uses."""

    def __init__(self, splits: dict[str, int] | None = None) -> None:
        self.ctx = FakeContext(splits or {})
        self.delay_calls: list[tuple[str, dict[str, Any]]] = []
        self.scan_calls: list[str] = []
        self.resonator_spectroscopy = MagicMock(side_effect=AssertionError("not centered"))

    def measure_electrical_delay(self, target: str, **kwargs: Any) -> float:
        self.delay_calls.append((target, kwargs))
        return TAU

    def scan_resonator_frequencies(self, target: str, **kwargs: Any) -> dict[str, Any]:
        self.scan_calls.append(target)
        frequencies = np.asarray(kwargs["frequency_range"], dtype=float)
        phases = np.array([_phase(target, f) for f in frequencies])
        return {"phases_diff": np.diff(np.unwrap(phases))}


def _sweep(exp: MultiMuxExperiment, targets: list[str]) -> dict[str, dict[str, Any]]:
    return centered_multi_mux_resonator_spectroscopy(
        exp,
        targets,
        frequency_range=FREQUENCIES,
        power_range=np.array([-20.0, -10.0]),
        n_shots=128,
        shot_interval=256.0,
    )


def _peak_frequency(row: np.ndarray) -> float:
    return float(FREQUENCIES[int(np.argmax(row[:-1]))])


def test_every_point_is_one_measurement_of_all_targets() -> None:
    exp = MultiMuxExperiment()

    _sweep(exp, ["Q00", "Q04", "Q08"])

    calls = exp.ctx.measurement.calls
    # Two powers, each with every sweep point and one segment reference.
    assert len(calls) == 2 * (FREQUENCIES.size + 1)
    assert all(call["targets"] == ["Q00", "Q04", "Q08"] for call in calls)
    assert {tuple(sorted(call["frequencies"])) for call in calls} == {("RQ00", "RQ04", "RQ08")}
    sweep_calls = [call for call in calls if call["readout_duration"] == 8192]
    assert len(sweep_calls) == 2 * FREQUENCIES.size
    assert all(call["readout_ramp_type"] == "Bump" for call in sweep_calls)
    assert [call["readout_amplitudes"]["Q04"] for call in calls[:: FREQUENCIES.size + 1]] == (
        pytest.approx([0.1, 10 ** (-10 / 20)])
    )
    assert all((call["n_shots"], call["shot_interval"]) == (128, 256.0) for call in calls)
    assert [target for target, _ in exp.delay_calls] == ["Q00", "Q04", "Q08"]
    # Each segment applies every target's sweep configuration together.
    assert exp.ctx.system_manager.applied[0][:3] == [("cfg", 0)] * 3
    assert exp.scan_calls == []


def test_each_target_keeps_its_own_resonance_figure_and_payload() -> None:
    exp = MultiMuxExperiment()

    results = _sweep(exp, ["Q00", "Q04"])

    assert list(results) == ["Q00", "Q04"]
    for label, result in results.items():
        assert result["data"].shape == (2, FREQUENCIES.size)
        np.testing.assert_allclose(result["frequency_range"], FREQUENCIES)
        np.testing.assert_allclose(result["power_range"], [-20.0, -10.0])
        for row in result["data"]:
            assert _peak_frequency(row) == pytest.approx(RESONANCE_BY_QUBIT[label], abs=0.003)
            assert np.median(row) == pytest.approx(0.0, abs=0.05)
        np.testing.assert_allclose(np.asarray(result["fig"].data[0].z), result["data"])
    assert results["Q04"]["fig"].layout.title.text == "Resonator spectroscopy : MUX01"


def test_misaligned_plans_sweep_each_target_alone() -> None:
    exp = MultiMuxExperiment(splits={"RQ04": 30})

    results = _sweep(exp, ["Q00", "Q04"])

    assert exp.ctx.measurement.calls == []
    assert exp.scan_calls == ["Q00", "Q00", "Q04", "Q04"]
    assert set(results) == {"Q00", "Q04"}


def test_one_target_uses_the_single_target_sweep() -> None:
    exp = MultiMuxExperiment()

    results = _sweep(exp, ["Q04"])

    assert list(results) == ["Q04"]
    assert exp.scan_calls == ["Q04", "Q04"]
    assert exp.ctx.measurement.calls == []


@pytest.mark.parametrize("targets", [[], ["Q00", "Q00"]])
def test_targets_must_be_given_and_distinct(targets: list[str]) -> None:
    with pytest.raises(ValueError, match="target"):
        _sweep(MultiMuxExperiment(), targets)


def test_mocks_and_plain_experiments_do_not_support_the_multi_mux_sweep() -> None:
    assert supports_multi_mux_sweep(MultiMuxExperiment())
    assert not supports_multi_mux_sweep(MagicMock())

    class NoContext(MultiMuxExperiment):
        def __init__(self) -> None:
            super().__init__()
            self.ctx = SimpleNamespace()

    assert not supports_multi_mux_sweep(NoContext())


def _task(monkeypatch: pytest.MonkeyPatch, exp: Any) -> CheckResonatorSpectroscopy:
    task = CheckResonatorSpectroscopy()
    task.run_parameters["frequency_range"].value = (10.0, 10.2, 0.002)
    task.run_parameters["power_range"].value = (-20, 0, 10)
    task.run_parameters["shots"].value = 128
    task.run_parameters["interval"].value = 256.0
    monkeypatch.setattr(task, "get_experiment", lambda _backend: exp)
    monkeypatch.setattr(task, "get_qubit_label", lambda _backend, qid: f"Q{int(qid):02d}")
    monkeypatch.setattr(task, "get_resonator_label", lambda _backend, qid: "R" + f"Q{int(qid):02d}")
    monkeypatch.setattr(task, "save_calibration", lambda _backend: None)
    return task


def test_batch_over_several_muxes_sweeps_them_together(monkeypatch: pytest.MonkeyPatch) -> None:
    isolated: list[list[str]] = []

    @contextmanager
    def record_ports(_exp: Any, labels: list[str]) -> Generator[None, None, None]:
        isolated.append(list(labels))
        yield

    monkeypatch.setattr(module, "quel3_sweep_ports_workaround", record_ports)
    exp = MultiMuxExperiment()
    task = _task(monkeypatch, exp)

    raw = task.batch_runner.run(cast("QubexBackend", MagicMock()), ["0", "4", "5"]).raw_result

    assert isolated == [["RQ00", "RQ04"]]
    assert raw[MUX_TARGETS_KEY] == {"0": "Q00", "1": "Q04"}
    assert set(raw) == {"Q00", "Q04", MUX_TARGETS_KEY}
    assert len(exp.ctx.measurement.calls) == 2 * (FREQUENCIES.size + 1)
    # Every qid of a MUX, including members a MUX result is distributed to, reads its sweep.
    assert _sweep_for_qid(raw, "5") is raw["Q04"]
    assert _sweep_for_qid(raw, "3") is raw["Q00"]
    with pytest.raises(ValueError, match="no result for qid=8"):
        _sweep_for_qid(raw, "8")


def test_batch_of_one_mux_keeps_the_single_sweep(monkeypatch: pytest.MonkeyPatch) -> None:
    exp = MultiMuxExperiment()
    task = _task(monkeypatch, exp)

    raw = task.batch_runner.run(cast("QubexBackend", MagicMock()), ["4", "5"]).raw_result

    assert MUX_TARGETS_KEY not in raw
    assert exp.scan_calls == ["Q04", "Q04"]
    assert _sweep_for_qid(raw, "5") is raw


def test_plain_experiment_sweeps_each_mux_in_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    class PlainExperiment:
        def __init__(self) -> None:
            self.resonator_spectroscopy = MagicMock(side_effect=lambda **kw: {"fig": kw["target"]})

    exp = PlainExperiment()
    task = _task(monkeypatch, exp)

    raw = task.batch_runner.run(cast("QubexBackend", MagicMock()), ["0", "4"]).raw_result

    assert [c.kwargs["target"] for c in exp.resonator_spectroscopy.call_args_list] == [
        "Q00",
        "Q04",
    ]
    assert raw == {
        "Q00": {"fig": "Q00"},
        "Q04": {"fig": "Q04"},
        MUX_TARGETS_KEY: {"0": "Q00", "1": "Q04"},
    }


def test_postprocess_reads_the_qid_mux_sweep(monkeypatch: pytest.MonkeyPatch) -> None:
    exp = MultiMuxExperiment()
    task = _task(monkeypatch, exp)
    backend = cast("QubexBackend", MagicMock())
    run_result = task.batch_runner.run(backend, ["0", "4"])
    seen: list[Any] = []
    monkeypatch.setattr(task, "_prepare_analysis_figure", lambda fig: seen.append(fig) or fig)

    task.postprocess(backend, "exec-1", run_result, "6")

    assert seen == [run_result.raw_result["Q04"]["fig"]]
