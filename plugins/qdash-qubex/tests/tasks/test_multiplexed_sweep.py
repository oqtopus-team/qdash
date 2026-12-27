"""Tests for the QDash-side multiplexed readout sweep shim."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import numpy as np
import pytest

from qdash_qubex.tasks._multiplexed.sweep import (
    DEFAULT_MAX_READOUT_AMPLITUDE_SUM,
    DEFAULT_MAX_READOUT_SPAN_GHZ,
    QUEL3_MAX_READOUT_SPAN_GHZ,
    MultiplexedReadout,
    centered_readout_group,
    default_max_readout_span_ghz,
    group_qubits_by_readout_band,
    group_resonators_by_readout_band,
    multiplexed_qubit_spectroscopy,
)

if TYPE_CHECKING:
    from collections.abc import Generator, Sequence


@dataclass(frozen=True)
class Resonator:
    name: str
    frequency: float


def _frequency(resonator: Resonator) -> float:
    return resonator.frequency


def _names(groups: list[list[Resonator]]) -> list[list[str]]:
    return [[resonator.name for resonator in group] for group in groups]


def test_default_span_leaves_nco_quantization_margin_in_awg_range() -> None:
    awg_safe_max_hz = 200e6
    nco_step_hz = 23.4375e6
    usable_span_ghz = 2 * (awg_safe_max_hz - nco_step_hz / 2) / 1e9

    assert usable_span_ghz >= DEFAULT_MAX_READOUT_SPAN_GHZ
    assert usable_span_ghz - DEFAULT_MAX_READOUT_SPAN_GHZ < 0.002


def test_mux_spanning_526_mhz_splits_into_two_groups() -> None:
    resonators = [
        Resonator("R0", 10.000),
        Resonator("R1", 10.180),
        Resonator("R2", 10.400),
        Resonator("R3", 10.526),
    ]

    groups = group_resonators_by_readout_band(resonators, frequency_of=_frequency)

    assert _names(groups) == [["R0", "R1"], ["R2", "R3"]]


def test_mux_spanning_326_mhz_stays_one_group() -> None:
    resonators = [Resonator(f"R{i}", 10.0 + 0.326 * i / 3) for i in range(4)]

    groups = group_resonators_by_readout_band(resonators, frequency_of=_frequency)

    assert _names(groups) == [["R0", "R1", "R2", "R3"]]


@pytest.mark.parametrize(
    ("exp", "expected"),
    [
        (SimpleNamespace(system_manager=SimpleNamespace(backend_kind="quel1")), 0.375),
        (SimpleNamespace(system_manager=SimpleNamespace(backend_kind="quel3")), 0.95),
        (SimpleNamespace(), 0.375),
    ],
    ids=["quel1", "quel3", "unknown-backend"],
)
def test_default_span_follows_backend_readout_bandwidth(exp: Any, expected: float) -> None:
    assert default_max_readout_span_ghz(exp) == pytest.approx(expected)


def test_quel3_reads_a_416_mhz_mux_in_one_group_that_quel1_splits() -> None:
    resonators = [Resonator(f"R{i}", 10.0 + 0.416 * i / 3) for i in range(4)]

    quel1 = group_resonators_by_readout_band(
        resonators, frequency_of=_frequency, max_span_ghz=DEFAULT_MAX_READOUT_SPAN_GHZ
    )
    quel3 = group_resonators_by_readout_band(
        resonators, frequency_of=_frequency, max_span_ghz=QUEL3_MAX_READOUT_SPAN_GHZ
    )

    assert len(quel1) == 2
    assert _names(quel3) == [["R0", "R1", "R2", "R3"]]


def test_grouping_ignores_chip_resonator_order() -> None:
    # Slot order with resonators far from frequency order, as on chips with a
    # [3, 0, 2, 1] assignment.
    resonators = [
        Resonator("slot0", 10.40),
        Resonator("slot1", 10.95),
        Resonator("slot2", 10.60),
        Resonator("slot3", 10.10),
    ]

    groups = group_resonators_by_readout_band(resonators, frequency_of=_frequency)
    reversed_groups = group_resonators_by_readout_band(resonators[::-1], frequency_of=_frequency)

    assert _names(groups) == [["slot3", "slot0"], ["slot2", "slot1"]]
    assert _names(reversed_groups) == _names(groups)
    for group in groups:
        frequencies = [resonator.frequency for resonator in group]
        assert max(frequencies) - min(frequencies) <= DEFAULT_MAX_READOUT_SPAN_GHZ


def test_group_size_cap_splits_a_band_that_fits() -> None:
    resonators = [Resonator(f"R{i}", 10.0 + 0.05 * i) for i in range(4)]

    groups = group_resonators_by_readout_band(resonators, frequency_of=_frequency, max_group_size=3)

    assert _names(groups) == [["R0", "R1", "R2"], ["R3"]]


def test_custom_span_is_respected() -> None:
    resonators = [Resonator(f"R{i}", 10.0 + 0.1 * i) for i in range(4)]

    groups = group_resonators_by_readout_band(
        resonators, frequency_of=_frequency, max_span_ghz=0.15
    )

    assert _names(groups) == [["R0", "R1"], ["R2", "R3"]]


def test_empty_input_gives_no_groups() -> None:
    assert group_resonators_by_readout_band([], frequency_of=_frequency) == []


@pytest.mark.parametrize("span", [0.0, -0.1, float("nan"), float("inf")])
def test_invalid_span_is_rejected(span: float) -> None:
    with pytest.raises(ValueError, match="max_span_ghz must be finite and positive"):
        group_resonators_by_readout_band(
            [Resonator("R0", 10.0)], frequency_of=_frequency, max_span_ghz=span
        )


def test_invalid_group_size_and_frequency_are_rejected() -> None:
    with pytest.raises(ValueError, match="max_group_size must be at least 1"):
        group_resonators_by_readout_band(
            [Resonator("R0", 10.0)], frequency_of=_frequency, max_group_size=0
        )
    with pytest.raises(ValueError, match="readout frequency must be finite"):
        group_resonators_by_readout_band([Resonator("R0", float("nan"))], frequency_of=_frequency)


def _group_by_amplitude(amplitudes: Sequence[float], **kwargs: Any) -> list[list[float]]:
    """Group resonators 50 MHz apart, well within the span, and return their amplitudes."""
    items = [(10.0 + 0.05 * index, amplitude) for index, amplitude in enumerate(amplitudes)]
    groups = group_resonators_by_readout_band(
        items, frequency_of=lambda item: item[0], amplitude_of=lambda item: item[1], **kwargs
    )
    return [[amplitude for _frequency, amplitude in group] for group in groups]


def test_default_amplitude_cap_is_below_full_scale() -> None:
    assert 0.9 < DEFAULT_MAX_READOUT_AMPLITUDE_SUM < 1.0


@pytest.mark.parametrize(
    ("amplitudes", "expected"),
    [
        ([0.1, 0.2, 0.3, 0.3], [[0.1, 0.2, 0.3, 0.3]]),
        ([1.0, 0.316, 0.1, 0.1], [[1.0], [0.316, 0.1, 0.1]]),
        ([0.1, 1.0, 0.316, 0.1], [[0.1], [1.0], [0.316, 0.1]]),
        ([0.316] * 4, [[0.316] * 3, [0.316]]),
        ([0.562] * 4, [[0.562]] * 4),
        ([1.2], [[1.2]]),
    ],
    ids=["fits", "full-scale-first", "full-scale-inside", "four-equal", "no-pair", "over-scale"],
)
def test_resonator_groups_stay_under_the_amplitude_cap(
    amplitudes: list[float], expected: list[list[float]]
) -> None:
    groups = _group_by_amplitude(amplitudes)

    assert groups == expected
    assert all(
        len(group) == 1 or sum(group) <= DEFAULT_MAX_READOUT_AMPLITUDE_SUM for group in groups
    )


def test_resonator_amplitude_cap_is_inclusive_and_can_be_changed_or_disabled() -> None:
    assert _group_by_amplitude([0.25] * 4, max_amplitude_sum=0.5) == [[0.25] * 2] * 2
    assert _group_by_amplitude([1.0, 0.316, 0.1, 0.1], max_amplitude_sum=None) == [
        [1.0, 0.316, 0.1, 0.1]
    ]


def test_amplitude_cap_applies_together_with_span_and_group_size() -> None:
    assert _group_by_amplitude([0.1] * 4, max_group_size=3) == [[0.1] * 3, [0.1]]
    assert _group_by_amplitude([0.5, 0.5, 0.1, 0.1], max_span_ghz=0.06) == [
        [0.5],
        [0.5, 0.1],
        [0.1],
    ]


@pytest.mark.parametrize("amplitude", [-0.1, float("nan"), float("inf")])
def test_invalid_readout_amplitude_is_rejected(amplitude: float) -> None:
    with pytest.raises(ValueError, match="readout amplitude must be finite and non-negative"):
        _group_by_amplitude([amplitude])
    with pytest.raises(ValueError, match="readout amplitude of Q01 must be finite"):
        group_qubits_by_readout_band(
            {"Q00": 10.1, "Q01": 10.2}, readout_amplitudes={"Q00": 0.1, "Q01": amplitude}
        )


@pytest.mark.parametrize("cap", [0.0, -0.1, float("nan"), float("inf")])
def test_invalid_amplitude_cap_is_rejected(cap: float) -> None:
    with pytest.raises(ValueError, match="max_amplitude_sum must be finite and positive"):
        _group_by_amplitude([0.1], max_amplitude_sum=cap)
    with pytest.raises(ValueError, match="max_amplitude_sum must be finite and positive"):
        group_qubits_by_readout_band({"Q00": 10.1}, max_amplitude_sum=cap)


@pytest.mark.parametrize(
    ("first", "second", "cap", "expected"),
    [
        (0.5, 0.4, DEFAULT_MAX_READOUT_AMPLITUDE_SUM, [["Q00", "Q03"]]),
        (1.0, 0.1, DEFAULT_MAX_READOUT_AMPLITUDE_SUM, [["Q00"], ["Q03"]]),
        (0.562, 0.562, DEFAULT_MAX_READOUT_AMPLITUDE_SUM, [["Q00"], ["Q03"]]),
        (1.0, 0.1, None, [["Q00", "Q03"]]),
    ],
)
def test_diagonal_pair_splits_over_the_amplitude_cap(
    first: float, second: float, cap: float | None, expected: list[list[str]]
) -> None:
    groups = group_qubits_by_readout_band(
        {"Q00": 10.1, "Q03": 10.2},
        mux_slots={"Q00": 0, "Q03": 3},
        readout_amplitudes={"Q00": first, "Q03": second},
        max_amplitude_sum=cap,
    )

    assert groups == expected


def test_adjacent_pairs_replace_diagonal_pairs_over_the_amplitude_cap() -> None:
    frequencies = {"Q00": 10.10, "Q01": 10.15, "Q02": 10.20, "Q03": 10.25}
    amplitudes = {"Q00": 0.6, "Q01": 0.3, "Q02": 0.3, "Q03": 0.6}

    assert group_qubits_by_readout_band(frequencies, readout_amplitudes=amplitudes) == [
        ["Q00"],
        ["Q03"],
        ["Q01", "Q02"],
    ]
    assert group_qubits_by_readout_band(
        frequencies, readout_amplitudes=amplitudes, allow_adjacent=True
    ) == [["Q00", "Q01"], ["Q02", "Q03"]]


def test_adjacent_pairs_also_respect_the_amplitude_cap() -> None:
    frequencies = {"Q00": 10.10, "Q01": 10.15, "Q02": 10.20, "Q03": 10.25}

    groups = group_qubits_by_readout_band(
        frequencies, readout_amplitudes=dict.fromkeys(frequencies, 0.562), allow_adjacent=True
    )

    assert groups == [["Q00"], ["Q03"], ["Q01"], ["Q02"]]


def test_missing_qubit_readout_amplitude_is_rejected() -> None:
    with pytest.raises(ValueError, match=r"readout_amplitudes has no amplitude for \['Q01'\]"):
        group_qubits_by_readout_band({"Q00": 10.1, "Q01": 10.2}, readout_amplitudes={"Q00": 0.1})


def test_qubits_use_diagonal_pairs_when_both_fit() -> None:
    frequencies = {"Q00": 10.10, "Q01": 10.20, "Q02": 10.30, "Q03": 10.40}

    groups = group_qubits_by_readout_band(frequencies)

    assert groups == [["Q00", "Q03"], ["Q01", "Q02"]]


def test_diagonal_pair_over_span_splits_without_adjacent_pairs() -> None:
    # Q00/Q03 span 0.5 GHz; Q01/Q02 fit.
    frequencies = {"Q00": 10.00, "Q01": 10.10, "Q02": 10.40, "Q03": 10.50}

    groups = group_qubits_by_readout_band(frequencies)

    assert groups == [["Q00"], ["Q03"], ["Q01", "Q02"]]


def test_adjacent_pairs_are_used_when_allowed_and_fewer() -> None:
    frequencies = {"Q00": 10.00, "Q01": 10.10, "Q02": 10.40, "Q03": 10.50}

    groups = group_qubits_by_readout_band(frequencies, allow_adjacent=True)

    assert groups == [["Q00", "Q01"], ["Q02", "Q03"]]


def test_adjacent_pairing_still_splits_pairs_over_span() -> None:
    frequencies = {"Q00": 10.0, "Q01": 10.5, "Q02": 11.0, "Q03": 11.5}

    assert group_qubits_by_readout_band(frequencies, allow_adjacent=True) == [
        ["Q00"],
        ["Q03"],
        ["Q01"],
        ["Q02"],
    ]


def test_qubit_grouping_uses_slots_not_frequency_order() -> None:
    frequencies = {"A": 10.40, "B": 10.95, "C": 10.60, "D": 10.10}
    slots = {"A": 2, "B": 1, "C": 0, "D": 3}

    groups = group_qubits_by_readout_band(frequencies, mux_slots=slots)

    # Slots {0, 3} = C/D span 0.5 GHz and split; slots {1, 2} = B/A span 0.55 GHz.
    assert groups == [["C"], ["D"], ["B"], ["A"]]
    assert group_qubits_by_readout_band(frequencies, mux_slots=slots, allow_adjacent=True) == [
        ["D", "A"],
        ["C", "B"],
    ]


def test_qubit_grouping_handles_missing_slots() -> None:
    frequencies = {"Q00": 10.1, "Q01": 10.2, "Q02": 10.3}
    slots = {"Q00": 0, "Q01": 1, "Q02": 2}

    assert group_qubits_by_readout_band(frequencies, mux_slots=slots) == [
        ["Q00"],
        ["Q01", "Q02"],
    ]


@pytest.mark.parametrize(
    ("slots", "match"),
    [
        ({"Q00": 0}, "mux_slots has no slot"),
        ({"Q00": 0, "Q01": 0}, "MUX slots must be distinct"),
        ({"Q00": 0, "Q01": 4}, "MUX slots must be in 0-3"),
    ],
)
def test_invalid_qubit_slots_are_rejected(slots: dict[str, int], match: str) -> None:
    with pytest.raises(ValueError, match=match):
        group_qubits_by_readout_band({"Q00": 10.1, "Q01": 10.2}, mux_slots=slots)


class FakeSystemManager:
    """Records sweep planning and the enter/exit of every applied configuration."""

    def __init__(self, read_segments: int = 1) -> None:
        self.read_segments = read_segments
        self.events: list[tuple[str, Any]] = []
        self.plans: list[tuple[str, list[float], float | None]] = []

    def plan_frequency_sweep(
        self, target: str, frequencies: Any, *, subrange_width: float | None = None
    ) -> tuple[SimpleNamespace, ...]:
        values = [float(value) for value in np.asarray(frequencies, dtype=float)]
        self.plans.append((target, values, subrange_width))
        if target.startswith("R"):
            return tuple(
                SimpleNamespace(values=values, configuration=("read", target, values[0], index))
                for index in range(self.read_segments)
            )
        half = (len(values) + 1) // 2
        return tuple(
            SimpleNamespace(values=chunk, configuration=("ctrl", target, index))
            for index, chunk in enumerate((values[:half], values[half:]))
            if chunk
        )

    @contextmanager
    def modified_sweep_configuration(self, configuration: Any) -> Generator[None, None, None]:
        self.events.append(("enter", configuration))
        try:
            yield
        finally:
            self.events.append(("exit", configuration))


class FakeMeasurement:
    """One capture per readout qubit whose phase depends on the drive frequency."""

    def __init__(self, ctx: FakeContext, phase_of: dict[str, Any]) -> None:
        self.ctx = ctx
        self.phase_of = phase_of
        self.calls: list[dict[str, Any]] = []

    def execute(self, **kwargs: Any) -> SimpleNamespace:
        frequencies = dict(self.ctx.active_frequencies)
        self.calls.append({**kwargs, "frequencies": frequencies})
        drive = next(value for label, value in frequencies.items() if not label.startswith("R"))
        data = {
            qubit: [SimpleNamespace(kerneled=np.exp(1j * phase(drive)))]
            for qubit, phase in self.phase_of.items()
        }
        return SimpleNamespace(data=data)


class FakeContext:
    def __init__(self, phase_of: dict[str, Any], read_segments: int = 1) -> None:
        self.system_manager = FakeSystemManager(read_segments)
        self.measurement = FakeMeasurement(self, phase_of)
        self.active_frequencies: dict[str, float] = {}
        self.frequency_overrides: list[dict[str, float]] = []
        self.readout_duration = 512.0
        self.readout_pre_margin = 32.0
        self.readout_post_margin = 128.0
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


READOUTS = (
    MultiplexedReadout("RQ00", "Q00", 10.10, 0.10),
    MultiplexedReadout("RQ01", "Q01", 10.40, 0.20),
)
DRIVE = np.round(np.arange(4.0, 4.2, 0.02), 6)


def _experiment(read_segments: int = 1) -> SimpleNamespace:
    # Q00 sees the drive response on top of a phase offset that wraps past pi;
    # Q01 sees a flat trace.
    phase_of = {
        "Q00": lambda drive: 3.0 + _bump(4.1)(drive),
        "Q01": lambda _drive: -1.0,
    }
    return SimpleNamespace(ctx=FakeContext(phase_of, read_segments))


def test_centered_readout_group_applies_and_restores_every_resonator() -> None:
    exp = _experiment()
    manager = exp.ctx.system_manager

    with centered_readout_group(exp, ["RQ00", "RQ01"], 10.25):
        assert manager.events == [
            ("enter", ("read", "RQ00", 10.25, 0)),
            ("enter", ("read", "RQ01", 10.25, 0)),
        ]

    assert manager.plans == [("RQ00", [10.25], None), ("RQ01", [10.25], None)]
    assert manager.events[2:] == [
        ("exit", ("read", "RQ01", 10.25, 0)),
        ("exit", ("read", "RQ00", 10.25, 0)),
    ]


def test_centered_readout_group_restores_on_error() -> None:
    exp = _experiment()
    manager = exp.ctx.system_manager

    def fail_inside_context() -> None:
        with centered_readout_group(exp, ["RQ00", "RQ01"], 10.25):
            raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        fail_inside_context()

    assert [event for event, _config in manager.events] == ["enter", "enter", "exit", "exit"]


def test_centered_readout_group_rejects_multi_segment_plans() -> None:
    exp = _experiment(read_segments=2)

    with (
        pytest.raises(RuntimeError, match="expected 1"),
        centered_readout_group(exp, ["RQ00"], 10.25),
    ):
        pass
    assert exp.ctx.system_manager.events == []


@pytest.mark.parametrize(
    ("labels", "center", "match"),
    [([], 10.0, "at least one resonator"), (["RQ00"], float("nan"), "center_freq_ghz")],
)
def test_centered_readout_group_validates_arguments(
    labels: Sequence[str], center: float, match: str
) -> None:
    with (
        pytest.raises(ValueError, match=match),
        centered_readout_group(_experiment(), labels, center),
    ):
        pass


def test_multiplexed_spectroscopy_executes_once_per_power_and_frequency() -> None:
    exp = _experiment()
    powers = np.array([-15.0, 0.0])

    results = multiplexed_qubit_spectroscopy(
        exp,
        "Q02",
        READOUTS,
        power_range=powers,
        frequency_range=DRIVE,
        n_shots=256,
        shot_interval=2048.0,
    )

    calls = exp.ctx.measurement.calls
    assert len(calls) == powers.size * DRIVE.size
    for call in calls:
        assert call["schedule"].labels == ["Q02", "RQ00", "RQ01"]
        assert call["shot_averaging"] is True
        assert call["n_shots"] == 256
        assert call["shot_interval"] == 2048.0
        assert call["readout_duration"] == 512.0
        assert call["readout_pre_margin"] == 32.0
        assert call["readout_post_margin"] == 128.0
        assert call["frequencies"]["RQ00"] == 10.10
        assert call["frequencies"]["RQ01"] == 10.40
    drives = [call["frequencies"]["Q02"] for call in calls]
    np.testing.assert_allclose(drives, np.tile(DRIVE, powers.size))
    assert set(results) == {"RQ00", "RQ01"}
    for result in results.values():
        np.testing.assert_allclose(result["frequency_range"], DRIVE)
        np.testing.assert_array_equal(result["power_range"], powers)
        assert result["data"].shape == (powers.size, DRIVE.size)


def test_multiplexed_spectroscopy_scales_control_amplitude_with_power() -> None:
    exp = _experiment()

    multiplexed_qubit_spectroscopy(
        exp, "Q02", READOUTS, power_range=[-20.0, 0.0], frequency_range=DRIVE[:1]
    )

    amplitudes = []
    for call in exp.ctx.measurement.calls:
        waveforms = call["schedule"].get_sequences()
        amplitudes.append(float(np.max(np.abs(waveforms["Q02"].values))))
        assert np.max(np.abs(waveforms["RQ00"].values)) == pytest.approx(0.10)
        assert np.max(np.abs(waveforms["RQ01"].values)) == pytest.approx(0.20)
    assert amplitudes == pytest.approx([0.1, 1.0], rel=1e-3)


def test_multiplexed_spectroscopy_normalizes_phase_like_qubex() -> None:
    exp = _experiment()

    results = multiplexed_qubit_spectroscopy(
        exp, "Q02", READOUTS, power_range=[0.0], frequency_range=DRIVE
    )

    bump = _bump(4.1)(DRIVE)
    trace = results["RQ00"]["data"][0]
    # The 3.0 rad offset is removed and the response keeps its shape even though
    # the raw phase wraps past pi at the peak.
    assert np.all(np.abs(trace) < 0.5)
    np.testing.assert_allclose(trace - trace[0], bump - bump[0], atol=1e-9)
    np.testing.assert_allclose(results["RQ01"]["data"][0], 0.0, atol=1e-9)


def test_multiplexed_spectroscopy_centers_readout_and_restores_settings() -> None:
    exp = _experiment()
    manager = exp.ctx.system_manager

    multiplexed_qubit_spectroscopy(
        exp, "Q02", READOUTS, power_range=[-15.0, 0.0], frequency_range=DRIVE, subrange_width=0.1
    )

    assert manager.plans[0] == ("Q02", DRIVE.tolist(), 0.1)
    assert manager.plans[1:] == [("RQ00", [10.25], None), ("RQ01", [10.25], None)]
    entered = [config for event, config in manager.events if event == "enter"]
    exited = [config for event, config in manager.events if event == "exit"]
    assert manager.events[:2] == [
        ("enter", ("read", "RQ00", 10.25, 0)),
        ("enter", ("read", "RQ01", 10.25, 0)),
    ]
    assert manager.events[-2:] == [
        ("exit", ("read", "RQ01", 10.25, 0)),
        ("exit", ("read", "RQ00", 10.25, 0)),
    ]
    # Two control segments per power, each applied and restored.
    assert entered.count(("ctrl", "Q02", 0)) == exited.count(("ctrl", "Q02", 0)) == 2
    assert entered.count(("ctrl", "Q02", 1)) == exited.count(("ctrl", "Q02", 1)) == 2


@pytest.mark.parametrize(("simultaneous", "duration"), [(True, 1024.0), (False, 2048.0)])
def test_simultaneous_drive_controls_readout_start(simultaneous: bool, duration: float) -> None:
    exp = _experiment()

    multiplexed_qubit_spectroscopy(
        exp,
        "Q02",
        READOUTS,
        power_range=[0.0],
        frequency_range=DRIVE[:1],
        simultaneous_drive=simultaneous,
    )

    assert exp.ctx.measurement.calls[0]["schedule"].duration == duration


def test_default_drive_range_comes_from_control_box() -> None:
    exp = _experiment()

    results = multiplexed_qubit_spectroscopy(exp, "Q02", READOUTS, power_range=[0.0])

    np.testing.assert_allclose(results["RQ00"]["frequency_range"], np.arange(4.0, 4.1, 0.025))
    assert exp.ctx.system_manager.plans[0][2] == pytest.approx(0.3)
    assert exp.ctx.measurement.calls[0]["n_shots"] == 1024
    assert exp.ctx.measurement.calls[0]["shot_interval"] == 1024.0


@pytest.mark.parametrize(
    ("readouts", "powers", "match"),
    [
        ((), [0.0], "at least one readout"),
        ((READOUTS[0], READOUTS[0]), [0.0], "distinct resonator labels"),
        (READOUTS, [], "power_range must not be empty"),
    ],
)
def test_multiplexed_spectroscopy_validates_arguments(
    readouts: Sequence[MultiplexedReadout], powers: list[float], match: str
) -> None:
    exp = _experiment()

    with pytest.raises(ValueError, match=match):
        multiplexed_qubit_spectroscopy(
            exp, "Q02", readouts, power_range=powers, frequency_range=DRIVE
        )
    assert exp.ctx.measurement.calls == []
