"""Tests for the QDash-side multiplexed CW scan shim."""

from __future__ import annotations

from collections import UserDict
from contextlib import contextmanager
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import numpy as np
import plotly.graph_objects as go
import pytest

from qdash_qubex.tasks._multiplexed import cw_results as multiplexed_cw_results
from qdash_qubex.tasks._multiplexed.cw import (
    multiplexed_measure_qubit_resonance,
    multiplexed_multi_qubit_spectroscopy,
    multiplexed_scan_qubit_frequencies,
)

if TYPE_CHECKING:
    from collections.abc import Generator, Sequence

SEGMENT_POINTS = 3


class FakeSystemManager:
    """Plans control sweeps in chunks of ``SEGMENT_POINTS``, each on the qubit's own port."""

    def __init__(self, ports: dict[str, tuple[str, int]]) -> None:
        self.ports = ports
        self.events: list[tuple[str, str]] = []
        self.plans: list[tuple[str, list[float], float | None]] = []

    def plan_frequency_sweep(
        self, target: str, frequencies: Any, *, subrange_width: float | None = None
    ) -> tuple[SimpleNamespace, ...]:
        values = [float(value) for value in np.asarray(frequencies, dtype=float)]
        self.plans.append((target, values, subrange_width))
        if target.startswith("R"):
            settings = {"READ": {"ports": {1: {}}}}
            return (
                SimpleNamespace(values=values, configuration=_config(f"read:{target}", settings)),
            )
        box, port = self.ports[target]
        return tuple(
            SimpleNamespace(
                values=values[start : start + SEGMENT_POINTS],
                configuration=_config(
                    f"ctrl:{target}:{start // SEGMENT_POINTS}", {box: {"ports": {port: {}}}}
                ),
            )
            for start in range(0, len(values), SEGMENT_POINTS)
        )

    @contextmanager
    def modified_sweep_configuration(self, configuration: Any) -> Generator[None, None, None]:
        self.events.append(("enter", configuration.name))
        try:
            yield
        finally:
            self.events.append(("exit", configuration.name))


def _config(name: str, settings: dict[str, Any]) -> SimpleNamespace:
    return SimpleNamespace(name=name, settings=settings)


class FakeMeasurement:
    """Returns, for each driven qubit, a capture whose phase depends on its drive frequency."""

    def __init__(self, ctx: FakeContext, phase_of: dict[str, Any]) -> None:
        self.ctx = ctx
        self.phase_of = phase_of
        self.calls: list[dict[str, Any]] = []
        self.fail_at: int | None = None

    def execute(self, **kwargs: Any) -> SimpleNamespace:
        frequencies = dict(self.ctx.active_frequencies)
        self.calls.append({**kwargs, "frequencies": frequencies})
        if self.fail_at is not None and len(self.calls) > self.fail_at:
            raise RuntimeError("hardware failure")
        data = {
            label: [SimpleNamespace(kerneled=np.exp(1j * self.phase_of[label](drive)))]
            for label, drive in frequencies.items()
            if not label.startswith("R")
        }
        return SimpleNamespace(data=data)


class FakeContext:
    def __init__(self, phase_of: dict[str, Any], ports: dict[str, tuple[str, int]]) -> None:
        self.system_manager = FakeSystemManager(ports)
        self.measurement = FakeMeasurement(self, phase_of)
        self.active_frequencies: dict[str, float] = {}
        self.frequency_overrides: list[dict[str, float]] = []
        box = SimpleNamespace(
            traits=SimpleNamespace(default_control_frequency_range=(4.0, 4.1, 0.025))
        )
        self.experiment_system = SimpleNamespace(get_control_box_for_qubit=lambda _label: box)

    @contextmanager
    def modified_frequencies(self, frequencies: dict[str, float]) -> Generator[None, None, None]:
        self.frequency_overrides.append(dict(frequencies))
        self.active_frequencies = dict(frequencies)
        try:
            yield
        finally:
            self.active_frequencies = {}


def _bump(center: float) -> Any:
    return lambda drive: 0.4 / (1.0 + ((drive - center) / 0.02) ** 2)


LABELS = ("Q00", "Q03")
READOUT_FREQUENCIES = {"Q00": 10.10, "Q03": 10.30}
READOUT_AMPLITUDES = {"Q00": 0.10, "Q03": 0.20}
SLOTS = {"Q00": 0, "Q03": 3}
DRIVE = {
    "Q00": np.round(np.linspace(4.0, 4.1, 6), 6),
    "Q03": np.round(np.linspace(5.0, 5.06, 4), 6),
}


def _experiment(
    ports: dict[str, tuple[str, int]] | None = None, phase_of: dict[str, Any] | None = None
) -> SimpleNamespace:
    ports = ports or {"Q00": ("CTRL", 2), "Q03": ("CTRL", 5)}
    # Q00 sees a response on a phase offset that wraps past pi; Q03 a bump of its own.
    phase_of = phase_of or {
        "Q00": lambda drive: 3.0 + _bump(4.06)(drive),
        "Q03": _bump(5.04),
    }
    pulse = SimpleNamespace(
        readout_duration=512.0, readout_pre_margin=32.0, readout_post_margin=128.0
    )
    return SimpleNamespace(ctx=FakeContext(phase_of, ports), pulse=pulse)


def _scan(exp: Any, labels: Sequence[str] = LABELS, **kwargs: Any) -> dict[str, Any]:
    return multiplexed_scan_qubit_frequencies(
        exp,
        labels,
        frequency_ranges={label: DRIVE[label] for label in labels},
        control_amplitudes=dict.fromkeys(labels, 0.05),
        readout_amplitudes={label: READOUT_AMPLITUDES[label] for label in labels},
        readout_frequencies={label: READOUT_FREQUENCIES[label] for label in labels},
        mux_slots={label: SLOTS[label] for label in labels},
        **kwargs,
    )


def _qubex_phases(signals: np.ndarray) -> np.ndarray:
    phases = np.angle(signals)
    phases -= np.median(phases) - np.pi
    phases %= 2 * np.pi
    phases -= np.pi
    return phases


def test_scan_executes_once_per_step_for_the_whole_pair() -> None:
    exp = _experiment()

    results = _scan(exp, shots=256, interval=2048.0)

    calls = exp.ctx.measurement.calls
    # Q00 has 6 points and Q03 4, so the pair needs 6 steps, the last two for Q00 alone.
    assert len(calls) == 6
    assert [sorted(call["schedule"].labels) for call in calls] == [
        ["Q00", "Q03", "RQ00", "RQ03"]
    ] * 4 + [["Q00", "RQ00"]] * 2
    assert calls[0]["frequencies"] == {
        "Q00": 4.0,
        "Q03": 5.0,
        "RQ00": 10.10,
        "RQ03": 10.30,
    }
    assert calls[0]["n_shots"] == 256
    assert calls[0]["shot_interval"] == 2048.0
    assert calls[0]["shot_averaging"] is True
    assert (calls[0]["readout_duration"], calls[0]["readout_pre_margin"]) == (512.0, 32.0)
    assert calls[0]["readout_post_margin"] == 128.0
    np.testing.assert_allclose(results["Q00"]["frequency_range"], DRIVE["Q00"])
    np.testing.assert_allclose(results["Q03"]["frequency_range"], DRIVE["Q03"])
    assert len(results["Q03"]["phases"]) == 4


def test_scan_applies_control_segments_only_when_they_change() -> None:
    exp = _experiment()

    _scan(exp)

    events = exp.ctx.system_manager.events
    entered = [name for event, name in events if event == "enter"]
    exited = [name for event, name in events if event == "exit"]
    # Read carriers once for the group; control segments once per change of the
    # active (Q00 segment, Q03 segment) tuple: (0, 0), (1, 1), (1, -) .
    assert entered == [
        "read:RQ00",
        "read:RQ03",
        "ctrl:Q00:0",
        "ctrl:Q03:0",
        "ctrl:Q00:1",
        "ctrl:Q03:1",
        "ctrl:Q00:1",
    ]
    assert sorted(exited) == sorted(entered)
    assert events[-2:] == [("exit", "read:RQ03"), ("exit", "read:RQ00")]


def test_scan_payload_matches_qubex() -> None:
    exp = _experiment()

    results = _scan(exp, subrange_width=0.1)

    signals = np.exp(1j * (3.0 + _bump(4.06)(DRIVE["Q00"])))
    result = results["Q00"]
    assert set(result.data) == {
        "peaks",
        "frequency_guess",
        "fig",
        "frequency_range",
        "subranges",
        "readout_amplitude",
        "signals",
        "amplitudes",
        "phases",
    }
    np.testing.assert_allclose(result["signals"], signals)
    np.testing.assert_allclose(result["amplitudes"], np.abs(signals))
    np.testing.assert_allclose(result["phases"], _qubex_phases(signals))
    assert result["readout_amplitude"] == 0.10
    assert [list(subrange) for subrange in result["subranges"]] == [
        list(DRIVE["Q00"][:3]),
        list(DRIVE["Q00"][3:]),
    ]
    assert isinstance(result.figure, go.Figure)
    assert exp.ctx.system_manager.plans[2] == ("Q00", list(DRIVE["Q00"]), 0.1)


def test_shared_control_port_falls_back_to_one_qubit_at_a_time() -> None:
    exp = _experiment(ports={"Q00": ("CTRL", 2), "Q03": ("CTRL", 2)})

    results = _scan(exp)

    calls = exp.ctx.measurement.calls
    assert len(calls) == 6 + 4
    assert [sorted(call["schedule"].labels) for call in calls] == [["Q00", "RQ00"]] * 6 + [
        ["Q03", "RQ03"]
    ] * 4
    entered = [name for event, name in exp.ctx.system_manager.events if event == "enter"]
    assert entered[:2] == ["read:RQ00", "read:RQ03"]
    assert len(results["Q00"]["phases"]) == 6
    assert len(results["Q03"]["phases"]) == 4


def test_readout_groups_wider_than_the_span_are_scanned_apart() -> None:
    exp = _experiment()
    drive_contexts: list[list[str]] = []

    @contextmanager
    def drive_context(labels: Sequence[str]) -> Generator[None, None, None]:
        drive_contexts.append(list(labels))
        yield

    _scan(exp, max_readout_span_ghz=0.1, drive_context=drive_context)

    read_plans = [plan for plan in exp.ctx.system_manager.plans if plan[0].startswith("R")]
    assert [(target, values) for target, values, _ in read_plans] == [
        ("RQ00", [10.10]),
        ("RQ03", [10.30]),
    ]
    assert drive_contexts == [["Q00"], ["Q03"]]


@pytest.mark.parametrize("mux_units", [None, [["Q00", "Q03"]]], ids=["single", "mux-units"])
def test_readout_pair_over_the_amplitude_cap_is_scanned_apart(
    mux_units: list[list[str]] | None,
) -> None:
    exp = _experiment()

    results = multiplexed_scan_qubit_frequencies(
        exp,
        LABELS,
        frequency_ranges=DRIVE,
        control_amplitudes=dict.fromkeys(LABELS, 0.05),
        readout_amplitudes={"Q00": 1.0, "Q03": 0.316},
        readout_frequencies=READOUT_FREQUENCIES,
        mux_slots=SLOTS,
        mux_units=mux_units,
    )

    schedules = [call["schedule"] for call in exp.ctx.measurement.calls]
    assert [sorted(schedule.labels) for schedule in schedules] == [["Q00", "RQ00"]] * 6 + [
        ["Q03", "RQ03"]
    ] * 4
    # The split keeps each qubit's own readout amplitude.
    assert results["Q00"]["readout_amplitude"] == 1.0
    assert schedules[0].get_sequence("RQ00").values.max().real == pytest.approx(1.0)
    assert schedules[-1].get_sequence("RQ03").values.max().real == pytest.approx(0.316)


def test_simultaneous_drive_false_starts_readout_after_the_drive() -> None:
    exp = _experiment()

    _scan(exp, simultaneous_drive=False)

    assert exp.ctx.measurement.calls[0]["schedule"].duration == 2048.0


def test_scan_restores_every_carrier_when_a_measurement_fails() -> None:
    exp = _experiment()
    exp.ctx.measurement.fail_at = 4

    with pytest.raises(RuntimeError, match="hardware failure"):
        _scan(exp)

    events = exp.ctx.system_manager.events
    entered = [name for event, name in events if event == "enter"]
    exited = [name for event, name in events if event == "exit"]
    assert sorted(entered) == sorted(exited)


def test_default_drive_range_comes_from_control_box() -> None:
    exp = _experiment()

    results = multiplexed_scan_qubit_frequencies(
        exp,
        ["Q00"],
        frequency_ranges={"Q00": None},
        control_amplitudes={"Q00": 0.05},
        readout_amplitudes={"Q00": 0.1},
        readout_frequencies={"Q00": 10.1},
    )

    np.testing.assert_allclose(results["Q00"]["frequency_range"], np.arange(4.0, 4.1, 0.025))
    assert exp.ctx.system_manager.plans[1][2] == pytest.approx(0.3)
    assert exp.ctx.measurement.calls[0]["n_shots"] == 1024
    assert exp.ctx.measurement.calls[0]["shot_interval"] == 1024.0


@pytest.mark.parametrize(
    ("labels", "missing", "match"),
    [
        ([], None, "at least one target"),
        (["Q00", "Q00"], None, "distinct"),
        (["Q00"], "control_amplitudes", "control_amplitudes has no value"),
    ],
)
def test_scan_validates_arguments(labels: list[str], missing: str | None, match: str) -> None:
    inputs: dict[str, dict[str, Any]] = {
        "frequency_ranges": {"Q00": DRIVE["Q00"]},
        "control_amplitudes": {"Q00": 0.05},
        "readout_amplitudes": {"Q00": 0.1},
        "readout_frequencies": {"Q00": 10.1},
    }
    if missing is not None:
        inputs[missing] = {}
    with pytest.raises(ValueError, match=match):
        multiplexed_scan_qubit_frequencies(
            _experiment(),
            labels,
            frequency_ranges=inputs["frequency_ranges"],
            control_amplitudes=inputs["control_amplitudes"],
            readout_amplitudes=inputs["readout_amplitudes"],
            readout_frequencies=inputs["readout_frequencies"],
        )


def _spectroscopy(exp: Any, powers: Any, **kwargs: Any) -> dict[str, Any]:
    return multiplexed_multi_qubit_spectroscopy(
        exp,
        LABELS,
        power_range=powers,
        frequency_ranges=DRIVE,
        readout_amplitudes=READOUT_AMPLITUDES,
        readout_frequencies=READOUT_FREQUENCIES,
        mux_slots=SLOTS,
        **kwargs,
    )


def test_spectroscopy_keeps_readout_centered_across_every_power() -> None:
    exp = _experiment()
    powers = np.array([-20.0, -10.0, 0.0])

    results = _spectroscopy(exp, powers)

    events = exp.ctx.system_manager.events
    read_events = [event for event in events if event[1].startswith("read:")]
    assert read_events == [
        ("enter", "read:RQ00"),
        ("enter", "read:RQ03"),
        ("exit", "read:RQ03"),
        ("exit", "read:RQ00"),
    ]
    assert len(exp.ctx.measurement.calls) == 3 * 6
    amplitudes = [
        call["schedule"].get_sequence("Q00").values.max().real
        for call in exp.ctx.measurement.calls[::6]
    ]
    # The sampled Gaussian peak sits within 0.01% of its amplitude.
    np.testing.assert_allclose(amplitudes, np.sqrt(10 ** (powers / 10)), rtol=1e-4)
    assert results["Q00"]["data"].shape == (3, 6)
    assert results["Q03"]["data"].shape == (3, 4)


def test_spectroscopy_result_matches_qubex() -> None:
    exp = _experiment()
    powers = np.array([-10.0, 0.0])

    results = _spectroscopy(exp, powers)

    result = results["Q03"]
    assert set(result.data) == {"frequency_range", "power_range", "data", "fig"}
    np.testing.assert_allclose(result.data["frequency_range"], DRIVE["Q03"])
    np.testing.assert_allclose(result.data["power_range"], powers)
    expected = _qubex_phases(np.exp(1j * _bump(5.04)(DRIVE["Q03"])))
    np.testing.assert_allclose(result.data["data"], [expected, expected])
    figure = result.figure
    # Plain-dict copy reads the legacy key without its deprecation warning.
    assert dict(result.data)["fig"] is figure
    assert isinstance(figure.data[0], go.Heatmap)
    assert figure.layout.title.text == "Qubit spectroscopy : Q03"
    assert figure.layout.title.subtitle.text == "readout_amplitude=0.2"


def test_spectroscopy_rejects_an_empty_power_range() -> None:
    with pytest.raises(ValueError, match="power_range must not be empty"):
        _spectroscopy(_experiment(), [])


class FakeFit(UserDict[str, Any]):
    def __init__(self, data: dict[str, Any]) -> None:
        super().__init__(data)
        self.figure = go.Figure()

    def get_figure(self) -> go.Figure:
        return self.figure


def test_resonance_fits_unwrapped_phases_and_rescales_amplitude(monkeypatch) -> None:
    fits: list[dict[str, Any]] = []

    def fit(**kwargs: Any) -> FakeFit:
        fits.append(kwargs)
        omega = 0.025 if kwargs["target"] == "Q00" else None
        return FakeFit({} if omega is None else {"Omega": omega, "f0": 4.06, "r2": 0.9})

    monkeypatch.setattr(multiplexed_cw_results, "fit_sqrt_lorentzian", fit)
    exp = _experiment()

    results = multiplexed_measure_qubit_resonance(
        exp,
        LABELS,
        frequency_ranges=DRIVE,
        control_amplitudes={"Q00": 0.04, "Q03": 0.08},
        readout_amplitudes=READOUT_AMPLITUDES,
        readout_frequencies=READOUT_FREQUENCIES,
        target_rabi_rate=0.0125,
        mux_slots=SLOTS,
    )

    assert len(exp.ctx.measurement.calls) == 6
    phases = np.unwrap(_qubex_phases(np.exp(1j * (3.0 + _bump(4.06)(DRIVE["Q00"])))))
    np.testing.assert_allclose(fits[0]["y"], phases)
    np.testing.assert_allclose(fits[0]["x"], DRIVE["Q00"])
    assert fits[0]["plot"] is False
    assert fits[0]["title"] == "Qubit resonance fit"
    q00 = results["Q00"]
    assert q00.data["estimated_amplitude"] == pytest.approx(0.0125 / 0.025 * 0.04)
    assert q00.data["rabi_rate"] == 0.025
    assert q00.data["f0"] == 4.06
    assert q00.data["r2"] == 0.9
    assert q00.figure is not None
    assert dict(q00.data)["fig"] is q00.figure
    assert q00.figure.layout.title.text == "Control amplitude estimation : Q00"
    q03 = results["Q03"]
    assert q03.data["rabi_rate"] is None
    assert q03.data["estimated_amplitude"] is None
    assert q03.figure is None


PEAK_DRIVE = np.round(np.linspace(4.0, 4.3, 61), 6)


def _two_peaks(drive: float) -> float:
    """A strong f_ge line at 4.25 GHz and a weaker f_gf/2 line at 4.10 GHz."""
    return 0.8 / (1.0 + ((drive - 4.25) / 0.004) ** 2) + 0.5 / (1.0 + ((drive - 4.10) / 0.004) ** 2)


@pytest.mark.parametrize("plot", [True, False])
def test_scan_peaks_and_figure_match_qubex_scan_qubit_frequencies(monkeypatch, plot: bool) -> None:
    from qubex.experiment.services.characterization_service import CharacterizationService

    monkeypatch.setattr(go.Figure, "show", lambda _self, *_args, **_kwargs: None)
    qubex_exp = _experiment(phase_of={"Q00": _two_peaks})
    qubex_exp.ctx.resolve_qubit_label = lambda target: target
    qubex_exp.ctx.resolve_read_label = lambda target: f"R{target}"
    expected = CharacterizationService.scan_qubit_frequencies(
        cast("Any", qubex_exp),
        "Q00",
        frequency_range=PEAK_DRIVE,
        control_amplitude=0.05,
        readout_amplitude=0.1,
        readout_frequency=10.1,
        plot=plot,
    )

    result = multiplexed_scan_qubit_frequencies(
        _experiment(phase_of={"Q00": _two_peaks}),
        ["Q00"],
        frequency_ranges={"Q00": PEAK_DRIVE},
        control_amplitudes={"Q00": 0.05},
        readout_amplitudes={"Q00": 0.1},
        readout_frequencies={"Q00": 10.1},
        plot=plot,
    )["Q00"]

    payload: dict[str, Any] = dict(result.data)
    qubex_payload: dict[str, Any] = dict(expected.data)
    assert set(payload) == set(qubex_payload)
    np.testing.assert_allclose(payload["peaks"], [4.10, 4.25])
    np.testing.assert_allclose(payload["peaks"], qubex_payload["peaks"])
    np.testing.assert_allclose(payload["phases"], qubex_payload["phases"])
    assert payload["frequency_guess"] == pytest.approx(qubex_payload["frequency_guess"])
    if plot:
        assert payload["frequency_guess"]["f_ge"] == pytest.approx(4.25)
        assert payload["frequency_guess"]["anharmonicity"] == pytest.approx(-0.3)
    else:
        assert set(payload["frequency_guess"].values()) == {None}
    assert payload["fig"] is result.figure
    figure = cast("go.Figure", result.figure)
    qubex_figure = cast("go.Figure", expected.figure)
    assert [annotation.text for annotation in figure.layout.annotations] == [
        "<b>4.100</b>",
        "<b>4.250</b>",
    ]
    assert figure.layout.annotations == qubex_figure.layout.annotations
    assert figure.layout.shapes == qubex_figure.layout.shapes
    # One red line per peak in each of the two subplot rows.
    assert [shape.line.color for shape in figure.layout.shapes].count("red") == 4
    assert figure.layout.title == qubex_figure.layout.title


MUX_LABELS = [[f"Q{index:02d}" for index in range(mux * 4, mux * 4 + 4)] for mux in (0, 1)]
ALL_LABELS = [label for unit in MUX_LABELS for label in unit]
# MUX1's readout band sits 0.6 GHz above MUX0's, so each MUX needs its own center.
MUX_READOUT = {label: 10.0 + 0.6 * (i // 4) + 0.1 * (i % 4) for i, label in enumerate(ALL_LABELS)}
MUX_SLOTS = {label: i % 4 for i, label in enumerate(ALL_LABELS)}
MUX_DRIVE = {
    label: np.round(4.0 + 0.2 * i + np.array([0.0, 0.01, 0.02]), 6)
    for i, label in enumerate(ALL_LABELS)
}


def _multi_mux_experiment(ports: dict[str, tuple[str, int]] | None = None) -> SimpleNamespace:
    ports = ports or {label: (f"CTRL{i // 4}", i % 4) for i, label in enumerate(ALL_LABELS)}
    phase_of = {label: _bump(float(MUX_DRIVE[label][1])) for label in ALL_LABELS}
    return _experiment(ports=ports, phase_of=phase_of)


def _multi_mux_scan(
    exp: Any, mux_units: Sequence[Sequence[str]] | None, labels: Sequence[str] = ALL_LABELS
) -> dict[str, Any]:
    return multiplexed_scan_qubit_frequencies(
        exp,
        labels,
        frequency_ranges={label: MUX_DRIVE[label] for label in labels},
        control_amplitudes=dict.fromkeys(labels, 0.05),
        readout_amplitudes=dict.fromkeys(labels, 0.1),
        readout_frequencies={label: MUX_READOUT[label] for label in labels},
        mux_slots={label: MUX_SLOTS[label] for label in labels},
        mux_units=mux_units,
    )


def _read_centers(exp: Any) -> list[tuple[str, list[float]]]:
    return [
        (target, values)
        for target, values, _ in exp.ctx.system_manager.plans
        if target.startswith("R")
    ]


def test_multi_mux_waves_scan_the_same_diagonal_pair_of_every_mux_together() -> None:
    exp = _multi_mux_experiment()

    results = _multi_mux_scan(exp, MUX_LABELS)

    calls = exp.ctx.measurement.calls
    # Two waves ({0, 3} then {1, 2} of both MUXes), three drive steps each.
    assert len(calls) == 6
    wave0 = ["Q00", "Q03", "Q04", "Q07"]
    wave1 = ["Q01", "Q02", "Q05", "Q06"]
    assert [sorted(call["schedule"].labels) for call in calls] == [
        sorted(wave0 + [f"R{label}" for label in wave0])
    ] * 3 + [sorted(wave1 + [f"R{label}" for label in wave1])] * 3
    assert calls[0]["frequencies"]["RQ04"] == pytest.approx(10.6)
    # Each MUX centers its own readout group, independently of the other MUX.
    centers = _read_centers(exp)
    assert centers == [
        ("RQ00", [pytest.approx(10.15)]),
        ("RQ03", [pytest.approx(10.15)]),
        ("RQ04", [pytest.approx(10.75)]),
        ("RQ07", [pytest.approx(10.75)]),
        ("RQ01", [pytest.approx(10.15)]),
        ("RQ02", [pytest.approx(10.15)]),
        ("RQ05", [pytest.approx(10.75)]),
        ("RQ06", [pytest.approx(10.75)]),
    ]
    events = exp.ctx.system_manager.events
    assert [name for event, name in events if event == "enter"].count("read:RQ04") == 1
    assert sorted(results) == ALL_LABELS
    for label in ALL_LABELS:
        np.testing.assert_allclose(results[label]["frequency_range"], MUX_DRIVE[label])


def test_multi_mux_wave_with_a_shared_control_port_scans_one_qubit_at_a_time() -> None:
    ports = {label: (f"CTRL{i // 4}", i % 4) for i, label in enumerate(ALL_LABELS)}
    ports["Q04"] = ports["Q00"]
    exp = _multi_mux_experiment(ports)

    _multi_mux_scan(exp, MUX_LABELS)

    labels_per_call = [
        sorted(label for label in call["schedule"].labels if not label.startswith("R"))
        for call in exp.ctx.measurement.calls
    ]
    # Wave 0 shares a port and falls back to singletons; wave 1 is still combined.
    assert labels_per_call == (
        [["Q00"]] * 3
        + [["Q03"]] * 3
        + [["Q04"]] * 3
        + [["Q07"]] * 3
        + [["Q01", "Q02", "Q05", "Q06"]] * 3
    )


def test_multi_mux_scan_of_a_single_mux_matches_the_plain_scan() -> None:
    labels = MUX_LABELS[0]
    plain = _multi_mux_experiment()
    single = _multi_mux_experiment()

    _multi_mux_scan(plain, None, labels)
    _multi_mux_scan(single, [labels], labels)

    assert single.ctx.system_manager.events == plain.ctx.system_manager.events
    assert single.ctx.system_manager.plans == plain.ctx.system_manager.plans
    assert [call["frequencies"] for call in single.ctx.measurement.calls] == [
        call["frequencies"] for call in plain.ctx.measurement.calls
    ]


def test_multi_mux_spectroscopy_runs_every_mux_in_shared_waves() -> None:
    exp = _multi_mux_experiment()
    labels = ["Q00", "Q03", "Q04"]

    results = multiplexed_multi_qubit_spectroscopy(
        exp,
        labels,
        power_range=np.array([-10.0, 0.0]),
        frequency_ranges={label: MUX_DRIVE[label] for label in labels},
        readout_amplitudes=dict.fromkeys(labels, 0.1),
        readout_frequencies={label: MUX_READOUT[label] for label in labels},
        mux_slots={label: MUX_SLOTS[label] for label in labels},
        mux_units=[["Q00", "Q03"], ["Q04"]],
    )

    # One wave of three qubits, two powers of three steps.
    assert len(exp.ctx.measurement.calls) == 2 * 3
    assert {
        label
        for label in exp.ctx.measurement.calls[0]["schedule"].labels
        if not label.startswith("R")
    } == set(labels)
    assert results["Q04"]["data"].shape == (2, 3)


@pytest.mark.parametrize(
    ("mux_units", "match"),
    [
        ([["Q00", "Q03"], ["Q03"]], "must not repeat"),
        ([["Q00"]], r"missing \['Q03'\]"),
        ([["Q00", "Q03"], ["Q04"]], r"extra \['Q04'\]"),
    ],
)
def test_multi_mux_scan_rejects_mux_units_not_covering_the_targets(
    mux_units: list[list[str]], match: str
) -> None:
    with pytest.raises(ValueError, match=match):
        _multi_mux_scan(_multi_mux_experiment(), mux_units, ["Q00", "Q03"])
