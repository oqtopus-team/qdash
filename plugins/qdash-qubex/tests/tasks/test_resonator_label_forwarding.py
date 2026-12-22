"""Readout-frequency overrides carry the chip's resonator label to the Qubex backend settings."""

from collections.abc import Callable, Generator
from contextlib import contextmanager
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import pytest

from qdash.plugin_sdk import InputParameterModel
from qdash_qubex.tasks.base import QubexTask
from qdash_qubex.tasks.cw.check_qubit_frequency_window import CheckQubitFrequencyWindow
from qdash_qubex.tasks.cw.check_qubit_spectroscopy import CheckQubitSpectroscopy
from qdash_qubex.tasks.one_qubit_coarse._adaptive_chevron import ChevronInputs
from qdash_qubex.tasks.one_qubit_coarse.check_adaptive_chevron import CheckAdaptiveChevron
from qdash_qubex.tasks.one_qubit_coarse.check_chevron import CheckChevron

if TYPE_CHECKING:
    from qdash_qubex.backend import QubexBackend

# A custom chip whose resonator is not named "R" + qubit label.
_RESONATOR = "RES0"


class _OverrideReached(Exception):
    """Stops the task once the readout-frequency override is entered."""


def _backend() -> "QubexBackend":
    exp = SimpleNamespace(
        params=SimpleNamespace(readout_amplitude={}, control_amplitude={}),
    )
    return cast("QubexBackend", SimpleNamespace(get_instance=lambda: exp))


def _record_overrides(monkeypatch: pytest.MonkeyPatch, task: QubexTask) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    @contextmanager
    def modified(_exp: Any, **kwargs: Any) -> Generator[None, None, None]:
        calls.append(kwargs)
        raise _OverrideReached
        yield

    monkeypatch.setattr(task, "get_qubit_label", lambda _backend, _qid: "Q00")
    monkeypatch.setattr(task, "get_resonator_label", lambda _backend, _qid: _RESONATOR)
    monkeypatch.setattr(task, "_modified_qubit_readout_frequencies", modified)
    return calls


def _set_inputs(task: QubexTask, **values: float) -> None:
    for name, value in values.items():
        task.input_parameters[name] = InputParameterModel(value=value)


def _chevron(task: QubexTask, backend: "QubexBackend") -> None:
    _set_inputs(
        task,
        control_frequency=5.0,
        readout_frequency=6.5,
        readout_amplitude=0.1,
        control_amplitude=0.2,
    )
    task.run(backend, "0")


def _adaptive_chevron(task: QubexTask, backend: "QubexBackend") -> None:
    _set_inputs(
        task,
        control_frequency=5.0,
        readout_frequency=6.5,
        readout_amplitude=0.1,
        coarse_control_amplitude=0.2,
    )
    task.run(backend, "0")


def _adaptive_chevron_single(task: QubexTask, backend: "QubexBackend") -> None:
    inputs = ChevronInputs(
        control_frequency=5.0, readout_frequency=6.5, readout_amplitude=0.1, control_amplitude=0.2
    )
    cast("CheckAdaptiveChevron", task)._run_single(
        backend.get_instance(), "Q00", _RESONATOR, inputs, 0.2
    )


def _readout_frequency_run(task: QubexTask, backend: "QubexBackend") -> None:
    _set_inputs(task, readout_frequency=6.5)
    task.run(backend, "0")


def _spectroscopy_batch(task: QubexTask, backend: "QubexBackend") -> None:
    values = SimpleNamespace(readout_frequency=6.5, readout_amplitude=0.1)
    task_any = cast("Any", task)
    task_any._resolved_batch_inputs = lambda _backend, _qids: {"0": values}
    task_any._batch_frequency_range = lambda *_args: None
    runner = task.batch_runner
    assert runner is not None
    runner.run(backend, ["0"])


@pytest.mark.parametrize(
    ("task_type", "invoke"),
    [
        (CheckChevron, _chevron),
        (CheckAdaptiveChevron, _adaptive_chevron),
        (CheckAdaptiveChevron, _adaptive_chevron_single),
        (CheckQubitFrequencyWindow, _readout_frequency_run),
        (CheckQubitSpectroscopy, _readout_frequency_run),
        (CheckQubitSpectroscopy, _spectroscopy_batch),
    ],
    ids=[
        "chevron",
        "adaptive-chevron",
        "adaptive-chevron-batch-single",
        "frequency-window",
        "spectroscopy",
        "spectroscopy-batch",
    ],
)
def test_resonator_override_forwards_the_custom_resonator_label(
    monkeypatch: pytest.MonkeyPatch,
    task_type: type[QubexTask],
    invoke: Callable[[QubexTask, "QubexBackend"], None],
) -> None:
    task = task_type()
    calls = _record_overrides(monkeypatch, task)

    with pytest.raises(_OverrideReached):
        invoke(task, _backend())

    assert len(calls) == 1
    assert calls[0]["qubit_label"] == "Q00"
    assert calls[0]["resonator_label"] == _RESONATOR
    assert calls[0]["frequency_overrides"][_RESONATOR] == 6.5
