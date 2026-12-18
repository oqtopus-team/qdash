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

import pytest

from qdash_qm.tasks import CheckResonatorSpectroscopy, CheckT1

if TYPE_CHECKING:
    from collections.abc import Generator


@dataclass
class Recorder:
    calls: list[tuple[Any, ...]] = field(default_factory=list)
    saved: list[str] = field(default_factory=list)


class FakeVariable:
    """A QUA variable: comparisons and arithmetic build expressions, not Python values."""

    def __lt__(self, other: object) -> FakeVariable:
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


@dataclass
class FakeChannel:
    name: str
    recorder: Recorder
    intermediate_frequency: float = 50_000_000.0
    RF_frequency: float = 7.1e9

    def play(self, operation: str) -> None:
        self.recorder.calls.append((self.name, "play", operation))

    def wait(self, duration: Any) -> None:
        self.recorder.calls.append((self.name, "wait", duration))

    def measure(self, operation: str, qua_vars: Any) -> None:
        self.recorder.calls.append((self.name, "measure", operation))

    def update_frequency(self, frequency: Any) -> None:
        self.recorder.calls.append((self.name, "update_frequency", frequency))


@pytest.fixture
def qua(monkeypatch: pytest.MonkeyPatch) -> Recorder:
    recorder = Recorder()

    @contextmanager
    def block(*args: Any) -> Generator[None]:
        recorder.calls.append(("block", *[a for a in args if isinstance(a, list)]))
        yield

    @contextmanager
    def program() -> Generator[str]:
        yield "prog"

    module = types.ModuleType("qm.qua")
    module.__dict__.update(
        align=lambda *names: recorder.calls.append(("align", *names)),
        declare=lambda kind: FakeVariable(),
        declare_stream=lambda: FakeStream(recorder),
        fixed=float,
        for_=lambda *args: block(),
        for_each_=lambda variable, values: block(values),
        program=program,
        save=lambda variable, stream: None,
        stream_processing=block,
    )
    package = types.ModuleType("qm")
    package.__dict__["qua"] = module
    monkeypatch.setitem(sys.modules, "qm", package)
    monkeypatch.setitem(sys.modules, "qm.qua", module)
    return recorder


def qubit(recorder: Recorder, **resonator: Any) -> types.SimpleNamespace:
    return types.SimpleNamespace(
        xy=FakeChannel("q0.xy", recorder),
        resonator=FakeChannel("q0.resonator", recorder, **resonator),
    )


def test_the_t1_builder_plays_pi_wait_readout_per_delay(qua: Recorder):
    request = CheckT1(
        {"run": {"delay_range": {"value": [16, 400, 4_000], "value_type": "list"}}}
    ).program_request("q0")
    built = request.build(qubit(qua))

    assert built.program == "prog"
    assert built.metadata == {}
    assert ("block", [4, 100, 1_000]) in qua.calls
    assert ("q0.xy", "play", "x180") in qua.calls
    assert ("q0.resonator", "measure", "readout") in qua.calls
    assert not any(call[1:2] == ("update_frequency",) for call in qua.calls)
    assert ("buffer", 3) in qua.calls
    assert qua.saved == ["I", "Q"]


def test_the_t1_builder_reads_out_at_the_stored_readout_frequency(qua: Recorder):
    task = CheckT1()
    task.input_parameters["readout_frequency"].value = 7.1012
    request = task.program_request("q0")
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
    request = task.program_request("q0")
    with pytest.raises(ValueError, match="beyond ±500 MHz"):
        request.build(qubit(qua))


def test_the_spectroscopy_builder_sweeps_the_intermediate_frequency(qua: Recorder):
    request = CheckResonatorSpectroscopy(
        {"run": {"detuning_range": {"value": [-1_000_000, 0, 1_000_000], "value_type": "list"}}}
    ).program_request("q0")
    built = request.build(qubit(qua))

    assert ("block", [49_000_000, 50_000_000, 51_000_000]) in qua.calls
    assert ("q0.resonator", "measure", "readout") in qua.calls
    assert built.metadata == {
        "resonator_rf_frequency_hz": 7.1e9,
        "resonator_intermediate_frequency_hz": 50_000_000,
    }
    assert qua.saved == ["I", "Q"]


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
    request = CheckResonatorSpectroscopy().program_request("q0")
    with pytest.raises(ValueError, match=message):
        request.build(qubit(qua, **resonator))
