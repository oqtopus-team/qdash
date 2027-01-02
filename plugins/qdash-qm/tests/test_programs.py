"""The tasks' own QUA program builders, run against a recording stand-in for ``qm.qua``.

Each task module builds its program from the QuAM qubit object; these tests check what the
builders play on the channels and save, without qm-qua or QuAM installed.
"""

from __future__ import annotations

import sys
import types
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import numpy as np
import pytest

from qdash_qm.tasks.measurement import ReadoutClassification
from qdash_qm.tasks.one_qubit_coarse import (
    CheckQubitSpectroscopy,
    CheckRabi,
    CheckRamsey,
    CheckResonatorSpectroscopy,
    CheckT1,
    CheckT2Echo,
)
from qdash_qm.tasks.one_qubit_coarse.check_ramsey import wrapped_phases
from qdash_qm.tasks.qua_compat import declare_output_stream

if TYPE_CHECKING:
    from collections.abc import Generator


@dataclass
class Recorder:
    calls: list[tuple[Any, ...]] = field(default_factory=list)
    saved: list[str] = field(default_factory=list)
    saved_all: list[str] = field(default_factory=list)
    streams_declared_with: list[str] = field(default_factory=list)

    def index(self, call: tuple[Any, ...]) -> int:
        return self.calls.index(call)


class FakeVariable:
    """A QUA variable: comparisons and arithmetic build expressions, not Python values."""

    def __lt__(self, other: object) -> FakeVariable:
        return self

    def __le__(self, other: object) -> FakeVariable:
        return self

    def __gt__(self, other: object) -> FakeVariable:
        return self

    def __ge__(self, other: object) -> FakeVariable:
        return self

    def __add__(self, other: object) -> FakeVariable:
        return self


class FakeStream:
    def __init__(self, recorder: Recorder) -> None:
        self.recorder = recorder

    def buffer(self, points: int) -> FakeStream:
        self.recorder.calls.append(("buffer", points))
        return self

    def average(self) -> FakeStream:
        return self

    def save(self, name: str) -> None:
        self.recorder.saved.append(name)

    def save_all(self, name: str) -> None:
        self.recorder.saved_all.append(name)


@dataclass
class FakePulse:
    amplitude: float | None


@dataclass
class FakeChannel:
    name: str
    recorder: Recorder
    intermediate_frequency: float = 50_000_000.0
    RF_frequency: float | None = 7.1e9
    operations: dict[str, FakePulse] = field(default_factory=dict)

    def play(self, operation: str, **kwargs: Any) -> None:
        scale = kwargs.get("amplitude_scale")
        if scale is None:
            self.recorder.calls.append((self.name, "play", operation))
        else:
            self.recorder.calls.append((self.name, "play", operation, "scaled"))

    def wait(self, duration: Any) -> None:
        self.recorder.calls.append((self.name, "wait", duration))

    def measure(self, operation: str, qua_vars: Any) -> None:
        self.recorder.calls.append((self.name, "measure", operation))

    def update_frequency(self, frequency: Any) -> None:
        self.recorder.calls.append((self.name, "update_frequency", frequency))

    def frame_rotation_2pi(self, angle: Any) -> None:
        self.recorder.calls.append((self.name, "frame_rotation_2pi"))


def install_qua(
    monkeypatch: pytest.MonkeyPatch, recorder: Recorder, *, output_streams: bool
) -> None:
    @contextmanager
    def block(*args: Any) -> Generator[None]:
        recorder.calls.append(("block", *[a for a in args if isinstance(a, (list, tuple))]))
        yield

    @contextmanager
    def program() -> Generator[str]:
        yield "prog"

    def stream_factory(kind: str) -> Any:
        def declare() -> FakeStream:
            recorder.streams_declared_with.append(kind)
            return FakeStream(recorder)

        return declare

    module = types.ModuleType("qm.qua")
    module.__dict__.update(
        align=lambda *names: recorder.calls.append(("align", *names)),
        wait=lambda duration, *names: recorder.calls.append(("wait", duration, *names)),
        reset_frame=lambda *names: recorder.calls.append(("reset_frame", *names)),
        declare=lambda kind: FakeVariable(),
        declare_stream=stream_factory("declare_stream"),
        fixed=float,
        for_=lambda *args: block(),
        for_each_=lambda variable, values: block(values),
        program=program,
        save=lambda variable, stream: None,
        stream_processing=block,
    )
    if output_streams:
        module.__dict__["declare_output_stream"] = stream_factory("declare_output_stream")
    package = types.ModuleType("qm")
    package.__dict__["qua"] = module
    monkeypatch.setitem(sys.modules, "qm", package)
    monkeypatch.setitem(sys.modules, "qm.qua", module)


@pytest.fixture
def qua(monkeypatch: pytest.MonkeyPatch) -> Recorder:
    """A qm-qua older than 1.6, with only ``declare_stream``."""
    recorder = Recorder()
    install_qua(monkeypatch, recorder, output_streams=False)
    return recorder


@pytest.fixture
def qua16(monkeypatch: pytest.MonkeyPatch) -> Recorder:
    """qm-qua 1.6, which has ``declare_output_stream``."""
    recorder = Recorder()
    install_qua(monkeypatch, recorder, output_streams=True)
    return recorder


def qubit(
    recorder: Recorder,
    operations: dict[str, float | None] | None = None,
    qubit_name: str = "q0",
    **resonator: Any,
) -> types.SimpleNamespace:
    pulses = {"x180": 0.2, "x90": 0.1, "saturation": 0.5} if operations is None else operations
    return types.SimpleNamespace(
        xy=FakeChannel(
            f"{qubit_name}.xy",
            recorder,
            intermediate_frequency=-100_000_000.0,
            RF_frequency=5.0e9,
            operations={name: FakePulse(amplitude) for name, amplitude in pulses.items()},
        ),
        resonator=FakeChannel(f"{qubit_name}.resonator", recorder, **resonator),
    )


def assert_settles_after_each_readout(qua: Recorder, relaxation_cycles: int) -> None:
    """Every readout is followed by an align of both channels, then the relaxation wait."""
    measures = [i for i, call in enumerate(qua.calls) if call[1:2] == ("measure",)]
    assert measures
    for i in measures:
        rest = qua.calls[i + 1 :]
        align_at = rest.index(("align", "q0.xy", "q0.resonator"))
        wait_at = rest.index(("wait", relaxation_cycles, "q0.xy", "q0.resonator"))
        assert align_at < wait_at


def test_the_t1_builder_plays_pi_wait_readout_per_delay(qua: Recorder):
    request = CheckT1(
        {"run": {"delay_range": {"value": [16, 400, 4_000], "value_type": "list"}}}
    ).build_request("q0")
    built = request.build(qubit(qua))

    assert built.program == "prog"
    assert built.metadata == {}
    assert ("block", [4, 100, 1_000]) in qua.calls
    assert ("q0.xy", "play", "x180") in qua.calls
    assert ("q0.resonator", "measure", "readout") in qua.calls
    assert not any(call[1:2] == ("update_frequency",) for call in qua.calls)
    assert ("buffer", 3) in qua.calls
    assert qua.saved == ["I", "Q"]
    assert_settles_after_each_readout(qua, 500_000 // 4)


BOTH = ("q0.xy", "q0.resonator", "q1.xy", "q1.resonator")


def test_a_t1_batch_drives_every_qubit_then_reads_them_out_together(qua: Recorder):
    task = CheckT1({"run": {"delay_range": {"value": [16, 400, 4_000], "value_type": "list"}}})
    task.input_parameters["readout_frequency"].value = 7.1012
    first = task.build_request("q0")
    task.input_parameters["readout_frequency"].value = None
    second = task.build_request("q1")

    built = task.batch_program([first, second])([qubit(qua), qubit(qua, qubit_name="q1")])

    # Each qubit keeps its own readout frequency; only q0's moves.
    assert [c for c in qua.calls if c[1:2] == ("update_frequency",)] == [
        ("q0.resonator", "update_frequency", 51_200_000)
    ]
    assert built.metadata == {
        "q0": {
            "resonator_rf_frequency_hz": pytest.approx(7.1012e9),
            "resonator_intermediate_frequency_hz": 51_200_000,
        },
        "q1": {},
    }
    align = qua.index(("align", *BOTH))
    for name in ("q0", "q1"):
        assert qua.index((f"{name}.xy", "play", "x180")) < align
        assert qua.index((f"{name}.resonator", "measure", "readout")) > align
    assert ("wait", 500_000 // 4, *BOTH) in qua.calls
    assert ("block", [4, 100, 1_000]) in qua.calls
    assert qua.saved == ["I_0", "Q_0", "I_1", "Q_1"]


def test_a_rabi_batch_checks_each_qubit_s_pulse(qua: Recorder):
    task = CheckRabi()
    requests = [task.build_request("q0"), task.build_request("q1")]
    build = task.batch_program(requests)

    built = build([qubit(qua), qubit(qua, {"x180": 0.25}, qubit_name="q1")])

    assert built.metadata["q0"]["pulse_amplitude"] == 0.2
    assert built.metadata["q1"]["pulse_amplitude"] == 0.25
    assert [c for c in qua.calls if c[1:2] == ("play",)][:2] == [
        ("q0.xy", "play", "x180", "scaled"),
        ("q1.xy", "play", "x180", "scaled"),
    ]
    with pytest.raises(ValueError, match="would clip"):
        build([qubit(qua), qubit(qua, {"x180": 0.9}, qubit_name="q1")])


def test_a_batch_shares_its_repetitions(qua: Recorder):
    task = CheckT2Echo()
    first = task.build_request("q0")
    task.run_parameters["n_avg"].value = 7

    with pytest.raises(ValueError, match="needs one n_avg for every qubit"):
        task.batch_program([first, task.build_request("q1")])


def test_the_t1_builder_reads_out_at_the_stored_readout_frequency(qua: Recorder):
    task = CheckT1()
    task.input_parameters["readout_frequency"].value = 7.1012
    request = task.build_request("q0")
    built = request.build(qubit(qua))

    # The local oscillator stays put: only the intermediate frequency moves by 1.2 MHz.
    assert ("q0.resonator", "update_frequency", 51_200_000) in qua.calls
    assert built.metadata == {
        "resonator_rf_frequency_hz": pytest.approx(7.1012e9),
        "resonator_intermediate_frequency_hz": 51_200_000,
    }


def test_the_t1_builder_refuses_a_readout_frequency_beyond_the_opx_range(qua: Recorder):
    task = CheckT1()
    task.input_parameters["readout_frequency"].value = 7.7
    request = task.build_request("q0")
    with pytest.raises(ValueError, match="beyond ±500 MHz"):
        request.build(qubit(qua))


def test_the_spectroscopy_builder_sweeps_the_intermediate_frequency(qua: Recorder):
    request = CheckResonatorSpectroscopy(
        {"run": {"detuning_range": {"value": [-1_000_000, 0, 1_000_000], "value_type": "list"}}}
    ).build_request("q0")
    built = request.build(qubit(qua))

    assert ("block", [49_000_000, 50_000_000, 51_000_000]) in qua.calls
    assert ("q0.resonator", "measure", "readout") in qua.calls
    assert built.metadata == {
        "resonator_rf_frequency_hz": 7.1e9,
        "resonator_intermediate_frequency_hz": 50_000_000,
    }
    assert qua.saved == ["I", "Q"]
    assert_settles_after_each_readout(qua, 10_000 // 4)


@pytest.mark.parametrize(
    ("resonator", "message"),
    [
        ({"intermediate_frequency": 498_000_000.0}, "beyond ±500 MHz"),
        ({"RF_frequency": None}, "no numeric RF_frequency"),
    ],
)
def test_the_spectroscopy_builder_refuses_what_the_opx_cannot_play(
    qua: Recorder, resonator: dict[str, Any], message: str
):
    request = CheckResonatorSpectroscopy().build_request("q0")
    with pytest.raises(ValueError, match=message):
        request.build(qubit(qua, **resonator))


def test_streams_use_declare_output_stream_when_qm_qua_has_it(qua16: Recorder):
    CheckT1().build_request("q0").build(qubit(qua16))
    assert qua16.streams_declared_with == ["declare_output_stream"] * 2


def test_streams_fall_back_to_declare_stream_on_older_qm_qua(qua: Recorder):
    declare_output_stream()
    assert qua.streams_declared_with == ["declare_stream"]


def test_the_qubit_spectroscopy_builder_drives_weakly_around_the_xy_frequency(qua16: Recorder):
    request = CheckQubitSpectroscopy(
        {"run": {"detuning_range": {"value": [-1_000_000, 0, 1_000_000], "value_type": "list"}}}
    ).build_request("q0")
    built = request.build(qubit(qua16))

    assert ("block", [-101_000_000, -100_000_000, -99_000_000]) in qua16.calls
    assert ("q0.xy", "play", "saturation", "scaled") in qua16.calls
    assert built.metadata == {
        "xy_rf_frequency_hz": 5.0e9,
        "xy_intermediate_frequency_hz": -100_000_000,
        "drive_amplitude": 0.5,
    }
    assert request.parameters["amplitude_scale"] == 0.02
    assert_settles_after_each_readout(qua16, 500_000 // 4)


def test_the_qubit_spectroscopy_drive_operation_is_configurable(qua16: Recorder):
    request = CheckQubitSpectroscopy(
        {"run": {"drive_operation": "const", "amplitude_scale": 0.1}}
    ).build_request("q0")
    request.build(qubit(qua16, {"const": 0.3}))
    assert ("q0.xy", "play", "const", "scaled") in qua16.calls


@pytest.mark.parametrize(
    ("operations", "message"),
    [
        ({"x180": 0.2}, "has no 'saturation' operation"),
        ({"saturation": None}, "no numeric amplitude"),
    ],
)
def test_the_qubit_spectroscopy_builder_needs_a_known_drive(
    qua16: Recorder, operations: dict[str, float | None], message: str
):
    request = CheckQubitSpectroscopy().build_request("q0")
    with pytest.raises(ValueError, match=message):
        request.build(qubit(qua16, operations))


def test_the_rabi_builder_scales_x180_and_records_its_amplitude(qua16: Recorder):
    request = CheckRabi().build_request("q0")
    built = request.build(qubit(qua16))

    scales = request.axes["amplitude_scale"]
    assert scales[0] == 0.0
    assert scales[-1] == pytest.approx(1.99)
    assert ("block", list(scales)) in qua16.calls
    assert ("q0.xy", "play", "x180", "scaled") in qua16.calls
    assert built.metadata == {"pulse_amplitude": 0.2}
    assert_settles_after_each_readout(qua16, 500_000 // 4)


def test_the_rabi_builder_refuses_a_scale_that_would_clip(qua16: Recorder):
    request = CheckRabi().build_request("q0")
    # 0.6 x 1.99 reaches the DAC full scale.
    with pytest.raises(ValueError, match="would clip"):
        request.build(qubit(qua16, {"x180": 0.6}))


def test_the_rabi_builder_drives_at_the_stored_qubit_frequency(qua16: Recorder):
    task = CheckRabi()
    task.input_parameters["qubit_frequency"].value = 5.0015
    built = task.build_request("q0").build(qubit(qua16))
    assert ("q0.xy", "update_frequency", -98_500_000) in qua16.calls
    assert built.metadata["xy_rf_frequency_hz"] == pytest.approx(5.0015e9)


@pytest.mark.parametrize(
    ("amplitude_range", "message"),
    [
        ({"value": [0.0, 2.5, 11], "value_type": "np.linspace"}, "amplitude_scale range"),
        ({"value": [0.5, 0.1], "value_type": "list"}, "strictly increasing"),
        ({"value": [0.0, 1e-6], "value_type": "list"}, "resolution"),
        ({"value": [0.5], "value_type": "list"}, "at least two points"),
    ],
)
def test_the_rabi_sweep_must_fit_the_qua_amplitude_range(
    amplitude_range: dict[str, Any], message: str
):
    with pytest.raises(ValueError, match=message):
        CheckRabi({"run": {"amplitude_range": amplitude_range}}).build_request("q0")


def test_the_ramsey_builder_rotates_the_frame_by_a_wrapped_phase_of_both_signs(qua16: Recorder):
    request = CheckRamsey(
        {"run": {"delay_range": {"value": [16, 1_016, 2_016], "value_type": "list"}}}
    ).build_request("q0")
    built = request.build(qubit(qua16))

    assert request.axes["delay_ns"].tolist() == [16, 1_016, 2_016] * 2
    assert request.axes["detuning_sign"].tolist() == [1, 1, 1, -1, -1, -1]
    [(_, sweep)] = [call for call in qua16.calls if call[0] == "block" and len(call) == 2]
    cycles, phases = sweep
    assert cycles == [4, 254, 504] * 2
    assert phases == wrapped_phases((16, 1_016, 2_016), 250_000, 1) + wrapped_phases(
        (16, 1_016, 2_016), 250_000, -1
    )
    assert all(-0.5 <= p < 0.5 for p in phases)
    shot = qua16.calls[qua16.index(("reset_frame", "q0.xy")) :]
    assert shot[:5] == [
        ("reset_frame", "q0.xy"),
        ("q0.xy", "play", "x90"),
        shot[2],
        ("q0.xy", "frame_rotation_2pi"),
        ("q0.xy", "play", "x90"),
    ]
    assert shot[2][1] == "wait"
    assert ("buffer", 6) in qua16.calls
    assert built.metadata == {"xy_rf_frequency_hz": 5.0e9}
    assert_settles_after_each_readout(qua16, 500_000 // 4)


def test_wrapped_phases_stay_in_one_turn():
    phases = wrapped_phases(tuple(range(16, 400_016, 4_000)), 250_000, -1)
    assert min(phases) >= -0.5
    assert max(phases) < 0.5
    # 4 μs at 250 kHz is exactly one turn: the phase wraps back to 0.
    assert wrapped_phases((4_000,), 250_000, 1) == [0.0]


@pytest.mark.parametrize(
    ("run", "message"),
    [
        ({"detuning": 0}, "positive"),
        ({"detuning": 2_000_000}, "Nyquist"),
        ({"delay_range": {"value": [10, 1_010, 500], "value_type": "np.arange"}}, "multiples"),
    ],
)
def test_the_ramsey_request_refuses_unusable_settings(run: dict[str, Any], message: str):
    with pytest.raises(ValueError, match=message):
        CheckRamsey({"run": run}).build_request("q0")


def test_the_echo_builder_splits_the_wait_around_x180(qua16: Recorder):
    request = CheckT2Echo(
        {"run": {"delay_range": {"value": [32, 1_032], "value_type": "list"}}}
    ).build_request("q0")
    request.build(qubit(qua16))

    assert ("block", [4, 129]) in qua16.calls
    start = qua16.index(("q0.xy", "play", "x90"))
    pulses = qua16.calls[start : start + 5]
    assert [call[1:] for call in pulses] == [
        ("play", "x90"),
        ("wait", pulses[1][2]),
        ("play", "x180"),
        ("wait", pulses[1][2]),
        ("play", "x90"),
    ]
    assert_settles_after_each_readout(qua16, 500_000 // 4)


@pytest.mark.parametrize("delays", [[16, 1_016], [32, 1_036]])
def test_the_echo_request_needs_halves_that_are_qua_waits(delays: list[int]):
    task = CheckT2Echo({"run": {"delay_range": {"value": delays, "value_type": "list"}}})
    with pytest.raises(ValueError, match="multiples of 8 ns of at least 32 ns"):
        task.build_request("q0")


def test_the_readout_builder_saves_every_shot_of_both_states(qua16: Recorder):
    request = ReadoutClassification({"run": {"n_shots": 10}}).build_request("q0")
    request.build(qubit(qua16))

    assert request.streams == ("I_g", "Q_g", "I_e", "Q_e")
    assert request.points == 10
    assert qua16.saved_all == ["I_g", "Q_g", "I_e", "Q_e"]
    assert qua16.saved == []
    measures = [i for i, call in enumerate(qua16.calls) if call[1:2] == ("measure",)]
    pi = qua16.index(("q0.xy", "play", "x180"))
    # |0> is read out before the pi pulse, |1> after it.
    assert measures[0] < pi < measures[1]
    assert_settles_after_each_readout(qua16, 500_000 // 4)


def test_the_readout_request_needs_two_shots():
    with pytest.raises(ValueError, match="at least 2"):
        ReadoutClassification({"run": {"n_shots": 1}}).build_request("q0")


def test_amplitude_axes_are_floats():
    request = CheckRabi(
        {"run": {"amplitude_range": {"value": [0.0, 0.5, 1.0], "value_type": "list"}}}
    ).build_request("q0")
    np.testing.assert_allclose(request.axes["amplitude_scale"], [0.0, 0.5, 1.0])
