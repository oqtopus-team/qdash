"""Tests for the readout-band multiplexed adaptive chevron shim."""

from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import numpy as np
import plotly.graph_objects as go
import pytest
from qubex.contrib.experiment import chevron_matched_transform
from qubex.experiment.models.result import Result

from qdash_qubex.tasks._multiplexed import chevron as multiplexed_chevron
from qdash_qubex.tasks._multiplexed.chevron import (
    AdaptiveChevronSettings,
    multiplexed_adaptive_chevron,
    temporary_readout_amplitudes,
)

if TYPE_CHECKING:
    from collections.abc import Generator


class FakeSystemManager:
    """Records the readout carrier plans and the enter/exit of every configuration."""

    def __init__(self) -> None:
        self.events: list[tuple[str, Any]] = []

    def plan_frequency_sweep(self, target: str, frequencies: Any) -> tuple[SimpleNamespace, ...]:
        center = float(np.asarray(frequencies, dtype=float)[0])
        return (SimpleNamespace(values=[center], configuration=(target, center)),)

    @contextmanager
    def modified_sweep_configuration(self, configuration: Any) -> Generator[None, None, None]:
        self.events.append(("enter", configuration))
        try:
            yield
        finally:
            self.events.append(("exit", configuration))


class FakeContext:
    def __init__(self) -> None:
        self.system_manager = FakeSystemManager()
        self.active_frequencies: dict[str, float] = {}

    @contextmanager
    def modified_frequencies(self, frequencies: dict[str, float]) -> Generator[None, None, None]:
        previous = self.active_frequencies
        self.active_frequencies = {**previous, **frequencies}
        try:
            yield
        finally:
            self.active_frequencies = previous


class FakeMeasurementService:
    """Rabi oscillations of each driven qubit at its frequency and Rabi rate per amplitude."""

    def __init__(self, exp: SimpleNamespace, qubits: dict[str, tuple[float, float]]) -> None:
        self.exp = exp
        self.qubits = qubits
        self.sweeps: list[dict[str, Any]] = []

    def sweep_parameter(
        self,
        *,
        sequence: Any,
        sweep_range: Any,
        n_shots: int,
        shot_interval: float,
        plot: bool,
    ) -> SimpleNamespace:
        ctx = self.exp.ctx
        pulses = sequence(sweep_range[0])
        labels = list(pulses)
        self.sweeps.append(
            {
                "labels": labels,
                "amplitudes": {label: pulse.amplitude for label, pulse in pulses.items()},
                "frequencies": dict(ctx.active_frequencies),
                "readout_amplitudes": dict(self.exp.params.readout_amplitude),
                "carriers": list(ctx.system_manager.events),
                "n_shots": n_shots,
                "shot_interval": shot_interval,
                "points": len(sweep_range),
                "plot": plot,
            }
        )
        data = {}
        for label in labels:
            frequency, rabi_per_amplitude = self.qubits[label]
            detuning = ctx.active_frequencies[label] - frequency
            signals = []
            for duration in sweep_range:
                omega = rabi_per_amplitude * sequence(duration)[label].amplitude
                effective = np.hypot(omega, detuning)
                excited = (omega / effective) ** 2 * np.sin(np.pi * effective * duration) ** 2
                signals.append((1 - 2 * excited) * (1 + 0.3j))
            data[label] = SimpleNamespace(data=np.asarray(signals))
        return SimpleNamespace(data=data)


QUBITS = {"Q00": (4.000, 0.1), "Q01": (4.200, 0.1), "Q02": (4.400, 0.1), "Q03": (4.600, 0.1)}
READOUT = {"Q00": 10.10, "Q01": 10.20, "Q02": 10.30, "Q03": 10.40}
SLOTS = {"Q00": 0, "Q01": 1, "Q02": 2, "Q03": 3}


def _experiment(readout_amplitudes: dict[str, float] | None = None) -> SimpleNamespace:
    exp = SimpleNamespace(
        ctx=FakeContext(),
        params=SimpleNamespace(readout_amplitude=dict(readout_amplitudes or {})),
    )
    exp.measurement_service = FakeMeasurementService(exp, QUBITS)
    return exp


def _run(exp: SimpleNamespace, targets: list[str], **kwargs: Any) -> dict[str, Any]:
    return multiplexed_adaptive_chevron(
        exp,
        targets,
        frequencies={label: QUBITS[label][0] + 0.03 for label in targets},
        amplitudes=dict.fromkeys(targets, 0.1),
        readout_frequencies={label: READOUT[label] for label in targets},
        readout_amplitudes=dict.fromkeys(targets, 0.05),
        mux_slots={label: SLOTS[label] for label in targets},
        n_shots=64,
        shot_interval=1024.0,
        **kwargs,
    )


def _stub_analysis(
    monkeypatch: pytest.MonkeyPatch, search_ratios: dict[str, float]
) -> list[tuple[str, str]]:
    """Replace the matched-transform analysis; return the (target, stage) it saw."""
    seen: list[tuple[str, str]] = []

    def analyze(measurement: Result, target: str, **_kwargs: Any) -> Result:
        detunings = np.asarray(measurement.data["detuning_range"])
        span = float(np.ptp(detunings))
        stage = "extended" if span > 0.3 else "search" if span > 0.15 else "final"
        seen.append((target, stage))
        frequency = float(np.asarray(measurement.data["frequency"]))
        ratio = search_ratios.get(target, 20.0) if stage == "search" else 20.0
        return Result(
            data={
                "omega_q": frequency - 0.01,
                "omega_rabi": 0.0125,
                "peak_background_rms_ratio": ratio,
                "transform": np.zeros((2, 2)),
            },
            figure=go.Figure(),
        )

    monkeypatch.setattr(multiplexed_chevron, "analyze_chevron_matched_transform", analyze)
    return seen


def test_diagonal_pair_is_measured_together_in_search_and_final(monkeypatch) -> None:
    seen = _stub_analysis(monkeypatch, {})
    exp = _experiment()

    result = _run(exp, ["Q00", "Q03"])

    sweeps = exp.measurement_service.sweeps
    # 41 search detunings, then 41 final detunings, every one driving both qubits.
    assert len(sweeps) == 82
    assert all(sweep["labels"] == ["Q00", "Q03"] for sweep in sweeps)
    assert [sweep["points"] for sweep in sweeps] == [16] * 41 + [26] * 41
    first = sweeps[0]["frequencies"]
    assert first["Q00"] == pytest.approx(4.03 - 0.1)
    assert first["Q03"] == pytest.approx(4.63 - 0.1)
    assert first["RQ00"] == 10.10
    assert first["RQ03"] == 10.40
    final = sweeps[41]["frequencies"]
    assert final["Q00"] == pytest.approx(4.02 - 0.05)
    assert final["Q03"] == pytest.approx(4.62 - 0.05)
    assert all(sweep["n_shots"] == 64 and sweep["shot_interval"] == 1024.0 for sweep in sweeps)
    assert result["readout_groups"] == [["Q00", "Q03"]]
    assert sorted(seen) == sorted(
        [(label, stage) for label in ("Q00", "Q03") for stage in ("search", "final")]
    )


def test_result_has_the_qubex_adaptive_payload(monkeypatch) -> None:
    _stub_analysis(monkeypatch, {})

    result = _run(_experiment(), ["Q00", "Q03"])

    assert result["resonant_frequencies"] == pytest.approx({"Q00": 4.01, "Q03": 4.61})
    assert result["peak_background_rms_ratios"] == {"Q00": 20.0, "Q03": 20.0}
    # omega_rabi 0.0125 equals the target, so neither amplitude is rescaled.
    assert result["target_amplitudes"] == pytest.approx({"Q00": 0.1, "Q03": 0.1})
    np.testing.assert_allclose(result["detuning_range"], np.linspace(-0.05, 0.05, 41))
    np.testing.assert_allclose(result["time_range"], np.linspace(0, 250, 26))
    search = result["search_results"]["Q00"]
    assert search["frequency_used"] == pytest.approx(4.03)
    assert search["amplitude_used"] == 0.1
    assert search["scale"] == 1.0
    assert search["extended"] is False
    assert search["chevron_data"].shape == (16, 41)
    final = result["results"]["Q03"]
    assert final["frequency_used"] == pytest.approx(4.62)
    assert final["amplitude_used"] == 0.1
    assert final["chevron_data"].shape == (26, 41)
    assert set(result["figures"]) == {
        f"{label}_{kind}"
        for label in ("Q00", "Q03")
        for kind in ("search_measurement", "search_transform", "measurement", "transform")
    }


def test_side_bands_are_measured_only_for_the_weak_qubit(monkeypatch) -> None:
    seen = _stub_analysis(monkeypatch, {"Q03": 3.0})
    exp = _experiment()

    result = _run(exp, ["Q00", "Q03"])

    sweeps = exp.measurement_service.sweeps
    # Search (41) together, 20 lower + 20 upper side-band detunings for Q03 only,
    # then the final chevron (41) together.
    assert len(sweeps) == 122
    assert all(sweep["labels"] == ["Q00", "Q03"] for sweep in sweeps[:41])
    side = sweeps[41:81]
    assert all(sweep["labels"] == ["Q03"] for sweep in side)
    assert all(set(sweep["frequencies"]) >= {"Q03", "RQ03"} for sweep in side)
    side_detunings = [sweep["frequencies"]["Q03"] - 4.63 for sweep in side]
    assert min(side_detunings) == pytest.approx(-0.2)
    assert max(side_detunings) == pytest.approx(0.2)
    assert all(abs(detuning) > 0.1 for detuning in side_detunings)
    assert all(sweep["labels"] == ["Q00", "Q03"] for sweep in sweeps[81:])
    assert ("Q03", "extended") in seen
    assert ("Q00", "extended") not in seen
    assert result["search_results"]["Q03"]["extended"] is True
    assert result["search_results"]["Q03"]["chevron_data"].shape == (16, 81)
    assert result["search_results"]["Q00"]["extended"] is False


def test_side_bands_for_two_weak_qubits_are_measured_together(monkeypatch) -> None:
    _stub_analysis(monkeypatch, {"Q00": 3.0, "Q03": 3.0})
    exp = _experiment()

    _run(exp, ["Q00", "Q03"])

    side = exp.measurement_service.sweeps[41:81]
    assert all(sweep["labels"] == ["Q00", "Q03"] for sweep in side)


def test_readout_carriers_are_centered_per_group_and_restored(monkeypatch) -> None:
    _stub_analysis(monkeypatch, {})
    exp = _experiment()

    _run(exp, ["Q00", "Q03"])

    center = (10.10 + 10.40) / 2
    configurations = [("RQ00", center), ("RQ03", center)]
    assert exp.measurement_service.sweeps[0]["carriers"] == [
        ("enter", configuration) for configuration in configurations
    ]
    assert exp.ctx.system_manager.events[2:] == [
        ("exit", configuration) for configuration in reversed(configurations)
    ]


def test_readout_amplitudes_are_set_during_the_group_and_restored(monkeypatch) -> None:
    _stub_analysis(monkeypatch, {})
    exp = _experiment({"Q00": 0.5})

    _run(exp, ["Q00", "Q03"])

    assert all(
        sweep["readout_amplitudes"] == {"Q00": 0.05, "Q03": 0.05}
        for sweep in exp.measurement_service.sweeps
    )
    assert exp.params.readout_amplitude == {"Q00": 0.5}


def test_readout_amplitudes_are_restored_on_error() -> None:
    exp = _experiment({"Q00": 0.5})

    def fail_inside_context() -> None:
        with temporary_readout_amplitudes(exp, {"Q00": 0.05, "Q01": 0.06}):
            raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        fail_inside_context()

    assert exp.params.readout_amplitude == {"Q00": 0.5}


def test_pair_over_readout_span_falls_back_to_one_qubit_at_a_time(monkeypatch) -> None:
    _stub_analysis(monkeypatch, {})
    exp = _experiment()

    result = _run(exp, ["Q00", "Q03"], max_readout_span_ghz=0.2)

    sweeps = exp.measurement_service.sweeps
    assert result["readout_groups"] == [["Q00"], ["Q03"]]
    assert [sweep["labels"] for sweep in sweeps] == [["Q00"]] * 82 + [["Q03"]] * 82
    assert sweeps[0]["carriers"] == [("enter", ("RQ00", 10.10))]
    assert sweeps[82]["carriers"][-1] == ("enter", ("RQ03", 10.40))
    assert "RQ03" not in sweeps[0]["frequencies"]
    assert set(result["resonant_frequencies"]) == {"Q00", "Q03"}


@pytest.mark.parametrize("mux_units", [None, [["Q00", "Q03"]]], ids=["single", "mux-units"])
def test_pair_over_the_amplitude_cap_is_measured_one_qubit_at_a_time(
    monkeypatch, mux_units: list[list[str]] | None
) -> None:
    _stub_analysis(monkeypatch, {})
    exp = _experiment()
    targets = ["Q00", "Q03"]

    result = multiplexed_adaptive_chevron(
        exp,
        targets,
        frequencies={label: QUBITS[label][0] + 0.03 for label in targets},
        amplitudes=dict.fromkeys(targets, 0.1),
        readout_frequencies={label: READOUT[label] for label in targets},
        readout_amplitudes={"Q00": 1.0, "Q03": 0.316},
        mux_slots={label: SLOTS[label] for label in targets},
        mux_units=mux_units,
    )

    assert result["readout_groups"] == [["Q00"], ["Q03"]]
    sweeps = exp.measurement_service.sweeps
    assert [sweep["labels"] for sweep in sweeps] == [["Q00"]] * 82 + [["Q03"]] * 82
    assert sweeps[0]["readout_amplitudes"] == {"Q00": 1.0}
    assert sweeps[-1]["readout_amplitudes"] == {"Q03": 0.316}


def test_full_mux_uses_diagonal_pairs(monkeypatch) -> None:
    _stub_analysis(monkeypatch, {})
    exp = _experiment()

    result = _run(exp, ["Q00", "Q01", "Q02", "Q03"])

    assert result["readout_groups"] == [["Q00", "Q03"], ["Q01", "Q02"]]
    labels = [sweep["labels"] for sweep in exp.measurement_service.sweeps]
    assert labels == [["Q00", "Q03"]] * 82 + [["Q01", "Q02"]] * 82


def test_matched_transform_recovers_each_simultaneous_qubit() -> None:
    exp = _experiment()

    result = _run(
        exp,
        ["Q00", "Q03"],
        settings=AdaptiveChevronSettings(omega_rabi_range=np.linspace(0.002, 0.03, 57)),
    )

    # Each drive starts 30 MHz above its qubit; Rabi rate 0.1 GHz/a.u. at 0.1 a.u.
    assert result["resonant_frequencies"]["Q00"] == pytest.approx(4.000, abs=2e-3)
    assert result["resonant_frequencies"]["Q03"] == pytest.approx(4.600, abs=2e-3)
    assert result["search_results"]["Q00"]["omega_rabi"] == pytest.approx(0.01, rel=0.1)
    # The final amplitude reaches the 12.5 MHz target Rabi frequency.
    assert result["target_amplitudes"]["Q00"] == pytest.approx(0.125, rel=0.05)
    assert result["peak_background_rms_ratios"]["Q03"] > 8.0


class TestCappedScaleBounds:
    """anemone Q41: a 1.0 seed rescaled by up to 10x crashed the final Rect pulse."""

    @pytest.mark.parametrize(
        ("amplitude", "expected"),
        [(1.0, (0.1, 1.0)), (0.5, (0.1, 2.0)), (0.1, (0.1, 10.0)), (0.05, (0.1, 10.0))],
    )
    def test_caps_upper_bound_at_full_scale(
        self, amplitude: float, expected: tuple[float, float]
    ) -> None:
        bounds = multiplexed_chevron._capped_scale_bounds((0.1, 10.0), amplitude)

        assert bounds == expected

    @pytest.mark.parametrize("amplitude", [1e-4, 0.07, 0.29, 0.3, 0.7, 0.95, 0.9999999, 1.0])
    def test_rescaled_amplitude_never_exceeds_full_scale(self, amplitude: float) -> None:
        min_scale, max_scale = multiplexed_chevron._capped_scale_bounds((0.1, 10.0), amplitude)

        assert amplitude * max_scale <= 1.0
        assert 0.0 < min_scale <= max_scale

    def test_lower_bound_follows_a_capped_upper_bound(self) -> None:
        assert multiplexed_chevron._capped_scale_bounds((2.0, 10.0), 1.0) == (1.0, 1.0)

    @pytest.mark.parametrize("amplitude", [0.0, -0.1, float("nan")])
    def test_rejects_non_positive_amplitude(self, amplitude: float) -> None:
        with pytest.raises(ValueError, match="control amplitude must be positive"):
            multiplexed_chevron._capped_scale_bounds((0.1, 10.0), amplitude)


# Rabi frequency in GHz per unit amplitude: Q00 is weak and scales 10x from 0.05;
# Q03 starts saturated at 1.0 and wants a 2.5x scale that must be capped.
_HETEROGENEOUS_SEEDS = {"Q00": 0.05, "Q03": 1.0}
_HETEROGENEOUS_RABI = {"Q00": 0.025, "Q03": 0.005}


def _rabi_analysis(measurement: Result, target: str, **_kwargs: Any) -> Result:
    """Matched-transform stand-in whose Rabi frequency follows the drive amplitude."""
    frequency = float(np.asarray(measurement.data["frequency"]))
    amplitude = float(np.asarray(measurement.data["amplitude"]))
    return Result(
        data={
            "omega_q": frequency - 0.01,
            "omega_rabi": _HETEROGENEOUS_RABI[target] * amplitude,
            "peak_background_rms_ratio": 20.0,
            "transform": np.zeros((2, 2)),
        },
        figure=go.Figure(),
    )


class _QubexMeasurementService:
    def sweep_parameter(self, *, sequence: Any, sweep_range: Any, **_kwargs: Any) -> Any:
        target = next(iter(sequence(0)))
        signal = np.linspace(-1.0, 1.0, len(sweep_range)) * (1 + 0.3j)
        return SimpleNamespace(data={target: SimpleNamespace(data=signal)})


def _qubex_single_target(label: str, bounds: tuple[float, float]) -> dict[str, Any]:
    @contextmanager
    def no_output() -> Generator[None, None, None]:
        yield

    # A stand-in for the qubex Experiment: only the members the adaptive chevron touches.
    exp: Any = SimpleNamespace(
        ctx=SimpleNamespace(util=SimpleNamespace(no_output=no_output)),
        measurement_service=_QubexMeasurementService(),
    )
    result = chevron_matched_transform.estimate_qubit_frequency_from_chevron_adaptive(
        exp,
        [label],
        frequencies={label: QUBITS[label][0] + 0.03},
        amplitudes={label: _HETEROGENEOUS_SEEDS[label]},
        target_amplitude_scale_bounds=bounds,
        n_shots=64,
        shot_interval=1024.0,
        plot=False,
        save_image=False,
    )
    return result.data


def test_heterogeneous_seeds_get_per_qubit_capped_rescale_matching_qubex(monkeypatch) -> None:
    monkeypatch.setattr(multiplexed_chevron, "analyze_chevron_matched_transform", _rabi_analysis)
    monkeypatch.setattr(
        chevron_matched_transform, "analyze_chevron_matched_transform", _rabi_analysis
    )
    exp = _experiment()

    result = multiplexed_adaptive_chevron(
        exp,
        ["Q00", "Q03"],
        frequencies={label: QUBITS[label][0] + 0.03 for label in _HETEROGENEOUS_SEEDS},
        amplitudes=_HETEROGENEOUS_SEEDS,
        readout_frequencies={label: READOUT[label] for label in _HETEROGENEOUS_SEEDS},
        readout_amplitudes=dict.fromkeys(_HETEROGENEOUS_SEEDS, 0.05),
        mux_slots={label: SLOTS[label] for label in _HETEROGENEOUS_SEEDS},
        n_shots=64,
        shot_interval=1024.0,
    )

    assert result["readout_groups"] == [["Q00", "Q03"]]
    final_sweeps = exp.measurement_service.sweeps[41:]
    assert len(final_sweeps) == 41
    assert all(sweep["labels"] == ["Q00", "Q03"] for sweep in final_sweeps)
    assert final_sweeps[0]["amplitudes"] == pytest.approx({"Q00": 0.5, "Q03": 1.0})
    assert all(sweep["amplitudes"]["Q03"] <= 1.0 for sweep in final_sweeps)
    assert result["search_results"]["Q00"]["scale"] == pytest.approx(10.0)
    assert result["search_results"]["Q03"]["scale"] == 1.0
    assert result["target_amplitudes"] == pytest.approx({"Q00": 0.5, "Q03": 1.0})

    for label, seed in _HETEROGENEOUS_SEEDS.items():
        bounds = multiplexed_chevron._capped_scale_bounds((0.1, 10.0), seed)
        expected = _qubex_single_target(label, bounds)
        search = result["search_results"][label]
        assert search["scale"] == pytest.approx(expected["search_results"][label]["scale"])
        assert result["results"][label]["amplitude_used"] == pytest.approx(
            expected["results"][label]["amplitude_used"]
        )
        assert result["target_amplitudes"][label] == pytest.approx(
            expected["target_amplitudes"][label]
        )


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"targets": []}, "at least one target"),
        ({"targets": ["Q00", "Q00"]}, "targets must be distinct"),
        ({"readout_amplitudes": {}}, "readout_amplitudes has no value"),
        ({"amplitudes": {"Q00": 0.0}}, "amplitudes must be positive"),
        (
            {"settings": AdaptiveChevronSettings(search_detuning_width=0.0)},
            "search_detuning_width must be positive",
        ),
        (
            {"settings": AdaptiveChevronSettings(target_amplitude_scale_bounds=(2.0, 1.0))},
            "lower bound must be less than or equal",
        ),
        (
            {"settings": AdaptiveChevronSettings(final_time_range=[0.0])},
            "final_time_range must contain at least two points",
        ),
    ],
)
def test_invalid_arguments_are_rejected(kwargs: dict[str, Any], match: str) -> None:
    arguments: dict[str, Any] = {
        "targets": ["Q00"],
        "frequencies": {"Q00": 4.0},
        "amplitudes": {"Q00": 0.1},
        "readout_frequencies": {"Q00": 10.1},
        "readout_amplitudes": {"Q00": 0.05},
        **kwargs,
    }
    exp = _experiment()

    with pytest.raises(ValueError, match=match):
        multiplexed_adaptive_chevron(exp, arguments.pop("targets"), **arguments)

    assert exp.measurement_service.sweeps == []


# MUX1 mirrors MUX0 with its readout band 0.6 GHz higher, so each MUX centers on its own.
MUX1_QUBITS = {"Q04": (4.800, 0.1), "Q05": (5.000, 0.1), "Q06": (5.200, 0.1), "Q07": (5.400, 0.1)}
MUX1_READOUT = {"Q04": 10.70, "Q05": 10.80, "Q06": 10.90, "Q07": 11.00}
MUX1_SLOTS = {"Q04": 0, "Q05": 1, "Q06": 2, "Q07": 3}
ALL_QUBITS = {**QUBITS, **MUX1_QUBITS}
ALL_READOUT = {**READOUT, **MUX1_READOUT}
ALL_SLOTS = {**SLOTS, **MUX1_SLOTS}


def _multi_mux_experiment() -> SimpleNamespace:
    exp = SimpleNamespace(ctx=FakeContext(), params=SimpleNamespace(readout_amplitude={}))
    exp.measurement_service = FakeMeasurementService(exp, ALL_QUBITS)
    return exp


def _run_multi_mux(
    exp: SimpleNamespace, mux_units: list[list[str]] | None, targets: list[str] | None = None
) -> dict[str, Any]:
    labels = targets or [label for unit in mux_units or [] for label in unit]
    return multiplexed_adaptive_chevron(
        exp,
        labels,
        frequencies={label: ALL_QUBITS[label][0] + 0.03 for label in labels},
        amplitudes=dict.fromkeys(labels, 0.1),
        readout_frequencies={label: ALL_READOUT[label] for label in labels},
        readout_amplitudes={label: 0.05 + 0.01 * int(label[1:]) for label in labels},
        mux_slots={label: ALL_SLOTS[label] for label in labels},
        n_shots=64,
        shot_interval=1024.0,
        mux_units=mux_units,
    )


MUX0 = ["Q00", "Q01", "Q02", "Q03"]
MUX1 = ["Q04", "Q05", "Q06", "Q07"]


def test_multi_mux_waves_measure_the_same_diagonal_pair_of_every_mux_together(
    monkeypatch,
) -> None:
    _stub_analysis(monkeypatch, {})
    exp = _multi_mux_experiment()

    result = _run_multi_mux(exp, [MUX0, MUX1])

    wave0 = ["Q00", "Q03", "Q04", "Q07"]
    wave1 = ["Q01", "Q02", "Q05", "Q06"]
    assert result["readout_groups"] == [
        ["Q00", "Q03"],
        ["Q04", "Q07"],
        ["Q01", "Q02"],
        ["Q05", "Q06"],
    ]
    sweeps = exp.measurement_service.sweeps
    # Each wave runs one sweep_parameter per detuning (41 search + 41 final) for all four.
    assert [sweep["labels"] for sweep in sweeps] == [wave0] * 82 + [wave1] * 82
    # Each MUX's readout group is centered on its own band.
    mux0_center = (10.10 + 10.40) / 2
    mux1_center = (10.70 + 11.00) / 2
    assert sweeps[0]["carriers"] == [
        ("enter", ("RQ00", mux0_center)),
        ("enter", ("RQ03", mux0_center)),
        ("enter", ("RQ04", mux1_center)),
        ("enter", ("RQ07", mux1_center)),
    ]
    assert sweeps[0]["readout_amplitudes"] == pytest.approx(
        {"Q00": 0.05, "Q03": 0.08, "Q04": 0.09, "Q07": 0.12}
    )
    assert sweeps[0]["frequencies"]["RQ07"] == pytest.approx(11.00)
    pair_centers = ((10.20 + 10.30) / 2, (10.80 + 10.90) / 2)
    assert sweeps[82]["carriers"][-4:] == [
        ("enter", ("RQ01", pair_centers[0])),
        ("enter", ("RQ02", pair_centers[0])),
        ("enter", ("RQ05", pair_centers[1])),
        ("enter", ("RQ06", pair_centers[1])),
    ]
    assert exp.params.readout_amplitude == {}
    assert set(result["resonant_frequencies"]) == set(MUX0 + MUX1)


def test_multi_mux_side_bands_measure_only_the_weak_qubits_of_the_wave(monkeypatch) -> None:
    seen = _stub_analysis(monkeypatch, {"Q03": 3.0, "Q04": 3.0})
    exp = _multi_mux_experiment()

    result = _run_multi_mux(exp, [["Q00", "Q03"], ["Q04", "Q07"]])

    sweeps = exp.measurement_service.sweeps
    assert len(sweeps) == 41 + 40 + 41
    assert all(sweep["labels"] == ["Q00", "Q03", "Q04", "Q07"] for sweep in sweeps[:41])
    assert all(sweep["labels"] == ["Q03", "Q04"] for sweep in sweeps[41:81])
    assert all(sweep["labels"] == ["Q00", "Q03", "Q04", "Q07"] for sweep in sweeps[81:])
    extended = {target for target, stage in seen if stage == "extended"}
    assert extended == {"Q03", "Q04"}
    assert result["search_results"]["Q07"]["extended"] is False


def test_multi_mux_chevron_of_a_single_mux_matches_the_plain_call(monkeypatch) -> None:
    _stub_analysis(monkeypatch, {"Q03": 3.0})
    plain = _multi_mux_experiment()
    single = _multi_mux_experiment()

    plain_result = _run_multi_mux(plain, None, MUX0)
    single_result = _run_multi_mux(single, [MUX0])

    assert single_result["readout_groups"] == plain_result["readout_groups"]
    assert single.ctx.system_manager.events == plain.ctx.system_manager.events
    for single_sweep, plain_sweep in zip(
        single.measurement_service.sweeps, plain.measurement_service.sweeps, strict=True
    ):
        assert single_sweep == plain_sweep
    assert single_result["resonant_frequencies"] == plain_result["resonant_frequencies"]


@pytest.mark.parametrize(
    ("mux_units", "match"),
    [
        ([["Q00", "Q03"], ["Q03"]], "must not repeat"),
        ([["Q00"]], r"missing \['Q03'\]"),
        ([["Q00", "Q03"], ["Q04"]], r"extra \['Q04'\]"),
    ],
)
def test_multi_mux_chevron_rejects_mux_units_not_covering_the_targets(
    mux_units: list[list[str]], match: str
) -> None:
    exp = _multi_mux_experiment()

    with pytest.raises(ValueError, match=match):
        _run_multi_mux(exp, mux_units, ["Q00", "Q03"])
    assert exp.measurement_service.sweeps == []
