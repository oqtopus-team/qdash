"""Batch execution of two-qubit tasks over several couplings in one Qubex session."""

from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import MagicMock

import plotly.graph_objects as go
import pytest

from qdash.datamodel.task import CouplingTaskModel, TaskStatusModel
from qdash.plugin_sdk import BaseTask, InputParameterSpec, PostProcessResult, RunResult
from qdash.workflow.execution.task.runner import TaskRunner
from qdash_qubex.tasks._multiplexed.one_qubit import QubitGroupResults
from qdash_qubex.tasks._multiplexed.two_qubit import TwoQubitBatchRunner
from qdash_qubex.tasks._runtime.batch_errors import CalibrationNoteSaveError
from qdash_qubex.tasks._runtime.quel3_workarounds import Quel3HardwareStateError
from qdash_qubex.tasks.base import QubexTask
from qdash_qubex.tasks.benchmark.zx90_interleaved_randomized_benchmarking import (
    ZX90InterleavedRandomizedBenchmarking,
)
from qdash_qubex.tasks.benchmark.zx90_interleaved_randomized_benchmarking_v2 import (
    ZX90InterleavedRandomizedBenchmarkingV2,
)
from qdash_qubex.tasks.two_qubit.check_bell_state import CheckBellState
from qdash_qubex.tasks.two_qubit.check_bell_state_tomography import CheckBellStateTomography
from qdash_qubex.tasks.two_qubit.check_jazz import CheckJAZZ
from qdash_qubex.tasks.two_qubit.check_zx90 import CheckZX90

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

PAIRS = ["0-1", "4-5"]
TASKS: list[type[QubexTask]] = [
    CheckZX90,
    CheckBellState,
    CheckBellStateTomography,
    CheckJAZZ,
    ZX90InterleavedRandomizedBenchmarking,
    ZX90InterleavedRandomizedBenchmarkingV2,
]
TASK_IDS = [task.__name__ for task in TASKS]


def _label(qid: str | int) -> str:
    return f"Q{int(qid):02d}"


class FakeExperiment:
    """A Qubex session that counts note saves and fails the couplings in ``fail_on``."""

    readout_duration = 1024.0

    def __init__(self) -> None:
        self.saves = 0
        self.calib_note: Any = SimpleNamespace(save=self._save)
        self.measured: list[str] = []
        self.fail_on: dict[str, BaseException] = {}
        self.save_error: BaseException | None = None

    def _save(self) -> None:
        if self.save_error is not None:
            raise self.save_error
        self.saves += 1

    def get_qubit_label(self, qid: int) -> str:
        return _label(qid)

    def measure(self, labels: tuple[str, str]) -> None:
        """Record a measurement of a coupling, failing it when asked to."""
        coupling = "-".join(labels)
        self.measured.append(coupling)
        if coupling in self.fail_on:
            raise self.fail_on[coupling]


class FakeBackend:
    """Serves every qubit's and coupling's stored calibration from ``stored``."""

    def __init__(self, exp: FakeExperiment, stored: dict[str, dict[str, Any]]) -> None:
        self.exp = exp
        self.stored = stored
        self.config = {"project_id": "project", "chip_id": "chip"}

    def get_instance(self) -> FakeExperiment:
        return self.exp

    def get_qubit_calibration_data(self, qid: str) -> dict[str, Any]:
        return dict(self.stored.get(qid, {}))

    def get_coupling_calibration_data(self, qid: str) -> dict[str, Any]:
        return dict(self.stored.get(qid, {}))


def _value(name: str, spec: InputParameterSpec, qid: str) -> float:
    """A value inside ``spec``'s bounds that differs by target."""
    offset = sum(int(part) for part in qid.split("-"))
    low = spec.greater_than if spec.greater_than is not None else spec.greater_than_or_equal
    high = spec.less_than if spec.less_than is not None else spec.less_than_or_equal
    if "frequency" in name:
        return 5.0 + 0.01 * offset
    if low is not None and high is not None:
        return (low + high) / 2
    if low is not None:
        return low + 1 + offset
    if high is not None:
        return high - 0.5
    return 0.1 + 0.01 * offset


def _stored(task_class: type[QubexTask], pairs: Iterable[str]) -> dict[str, dict[str, Any]]:
    """Every declared input of ``task_class``, on each coupling and on both its qubits."""
    stored: dict[str, dict[str, Any]] = {}
    for pair in pairs:
        for qid in (pair, *pair.split("-")):
            stored[qid] = {
                spec.parameter_name or name: {"value": _value(name, spec, qid), "unit": spec.unit}
                for name, spec in task_class.input_spec.items()
            }
    return stored


def _backend(task_class: type[QubexTask], pairs: Iterable[str] = PAIRS) -> Any:
    return FakeBackend(FakeExperiment(), _stored(task_class, pairs))


def _runner(task: BaseTask) -> TwoQubitBatchRunner:
    runner = task.batch_runner
    assert isinstance(runner, TwoQubitBatchRunner)
    return runner


def _inputs(task: QubexTask) -> dict[str, Any]:
    return {name: model.value for name, model in task.input_parameters.items()}


@pytest.fixture(autouse=True)
def restored_contexts(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record each coupling whose context is restored, instead of writing the session."""
    restored: list[str] = []
    monkeypatch.setattr(QubexTask, "prepare_run", lambda _self, _backend, qid: restored.append(qid))
    return restored


@pytest.fixture
def measuring(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, RunResult]]:
    """Replace every task's measurement with one that, like most two-qubit runs, measures
    the coupling and saves the note; returns what each postprocess was handed."""
    postprocessed: list[tuple[str, RunResult]] = []

    def run(self: QubexTask, backend: Any, qid: str) -> RunResult:
        self.get_experiment(backend).measure(self.get_coupling_labels(backend, qid))
        self.save_calibration(backend)
        return RunResult(raw_result={"qid": qid, "inputs": _inputs(self)})

    def postprocess(self: QubexTask, _backend: Any, qid: str, result: RunResult) -> Any:
        postprocessed.append((qid, result))
        return self.accept()

    for task_class in TASKS:
        monkeypatch.setattr(task_class, "run", run)
        monkeypatch.setattr(task_class, "postprocess", postprocess)
    return postprocessed


def _run_batch(task: QubexTask, backend: Any, pairs: list[str]) -> QubitGroupResults:
    """Resolve each coupling's inputs, then run the batch, as the task runner does."""
    runner = _runner(task)
    for pair in pairs:
        runner.resolve_inputs(backend, pair)
    batch = runner.run(backend, pairs).raw_result
    assert isinstance(batch, QubitGroupResults)
    return batch


@pytest.mark.parametrize("task_class", TASKS, ids=TASK_IDS)
def test_each_two_qubit_task_runs_couplings_as_one_batch(task_class: type[QubexTask]) -> None:
    task = task_class()

    assert task_class.supports_batch_run()
    assert isinstance(task.batch_runner, TwoQubitBatchRunner)
    assert task.batch_runner is task.batch_runner


@pytest.mark.parametrize("task_class", TASKS, ids=TASK_IDS)
def test_a_batch_measures_each_coupling_as_its_single_run_would(
    task_class: type[QubexTask],
    measuring: list[tuple[str, RunResult]],
    restored_contexts: list[str],
) -> None:
    alone = _backend(task_class)
    single: dict[str, Any] = {}
    for pair in PAIRS:
        task = task_class()
        task.resolve_inputs(alone, pair)
        single[pair] = task.run(alone, pair).raw_result
    restored_contexts.clear()
    together = _backend(task_class)
    task = task_class()

    batch = _run_batch(task, together, PAIRS)

    assert batch.results == single
    assert batch.labels == {"0-1": "Q00-Q01", "4-5": "Q04-Q05"}
    assert together.exp.measured == ["Q00-Q01", "Q04-Q05"]
    assert restored_contexts == PAIRS
    # Single runs save the note after every measurement; the batch saves it once.
    assert (alone.exp.saves, together.exp.saves) == (2, 1)
    for pair in PAIRS:
        post = _runner(task).postprocess(together, pair, RunResult(raw_result=batch))
        assert isinstance(post, PostProcessResult) and post.validation_error is None
    assert [(pair, result.raw_result) for pair, result in measuring] == [
        (pair, single[pair]) for pair in PAIRS
    ]


def test_a_single_run_still_saves_its_note(measuring: list[tuple[str, RunResult]]) -> None:
    backend = _backend(CheckZX90)

    CheckZX90().run(backend, "0-1")

    assert backend.exp.saves == 1


@pytest.mark.usefixtures("measuring")
def test_a_coupling_missing_an_input_fails_alone() -> None:
    backend = _backend(CheckZX90)
    del backend.stored["4-5"]["cr_duration"]
    task = CheckZX90()

    batch = _run_batch(task, backend, PAIRS)

    assert list(batch.results) == ["0-1"]
    assert "cr_duration" in batch.errors["4-5"]
    assert backend.exp.measured == ["Q00-Q01"]
    rejected = _runner(task).postprocess(backend, "4-5", RunResult(raw_result=batch))
    assert rejected is not None and "cr_duration" in str(rejected.validation_error)


@pytest.mark.usefixtures("measuring")
def test_a_coupling_whose_context_cannot_be_restored_fails_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def prepare_run(_self: QubexTask, _backend: Any, qid: str) -> None:
        if qid == "0-1":
            raise ValueError("no CR context for Q00-Q01")

    monkeypatch.setattr(QubexTask, "prepare_run", prepare_run)
    backend = _backend(CheckBellState)

    batch = _run_batch(CheckBellState(), backend, PAIRS)

    assert list(batch.results) == ["4-5"]
    assert "no CR context" in batch.errors["0-1"]
    assert backend.exp.measured == ["Q04-Q05"]


@pytest.mark.usefixtures("measuring")
@pytest.mark.parametrize("error", [ValueError("fit failed"), KeyError("Q00")])
def test_a_failed_measurement_fails_only_its_coupling(error: Exception) -> None:
    backend = _backend(CheckZX90)
    backend.exp.fail_on["Q00-Q01"] = error

    batch = _run_batch(CheckZX90(), backend, PAIRS)

    assert list(batch.results) == ["4-5"]
    assert "0-1" in batch.errors
    assert backend.exp.measured == ["Q00-Q01", "Q04-Q05"]
    assert backend.exp.saves == 1


class CancelledRun(Exception):
    """Stands in for Prefect's cancellation, which ``ends_batch`` matches by name."""


def _wrapped(error: BaseException) -> ValueError:
    """``error`` hidden behind a ``ValueError`` raised from it, as Qubex wraps errors."""
    wrapped = ValueError("measurement failed")
    wrapped.__cause__ = error
    return wrapped


@pytest.mark.usefixtures("measuring")
@pytest.mark.parametrize(
    "error",
    [
        Quel3HardwareStateError("port state unknown"),
        _wrapped(Quel3HardwareStateError("port state unknown")),
        _wrapped(CancelledRun("cancelled")),
    ],
    ids=["hardware", "wrapped-hardware", "wrapped-cancellation"],
)
def test_an_error_that_ends_the_batch_propagates(error: Exception) -> None:
    backend = _backend(CheckZX90)
    backend.exp.fail_on["Q00-Q01"] = error

    with pytest.raises(type(error)):
        _run_batch(CheckZX90(), backend, PAIRS)

    assert backend.exp.measured == ["Q00-Q01"]
    assert backend.exp.saves == 0


@pytest.mark.usefixtures("measuring")
def test_the_note_is_saved_once_however_many_couplings_and_acquisitions() -> None:
    pairs = ["0-1", "4-5", "8-9"]
    backend = _backend(CheckZX90, pairs)
    task = CheckZX90()
    _runner(task).max_targets_per_acquisition = 1

    batch = _run_batch(task, backend, pairs)

    assert list(batch.results) == pairs
    assert backend.exp.saves == 1


@pytest.mark.usefixtures("measuring")
def test_no_note_is_saved_when_nothing_was_measured(monkeypatch: pytest.MonkeyPatch) -> None:
    def prepare_run(_self: QubexTask, _backend: Any, qid: str) -> None:
        raise ValueError(f"no CR context for {qid}")

    monkeypatch.setattr(QubexTask, "prepare_run", prepare_run)
    backend = _backend(CheckZX90)

    batch = _run_batch(CheckZX90(), backend, PAIRS)

    assert batch.results == {} and backend.exp.saves == 0


@pytest.mark.usefixtures("measuring")
def test_a_batch_may_leave_the_note_unsaved() -> None:
    backend = _backend(CheckZX90)
    task = CheckZX90()
    task.__dict__["batch_runner"] = TwoQubitBatchRunner(task, save_after_batch=False)

    _run_batch(task, backend, PAIRS)

    assert backend.exp.measured == ["Q00-Q01", "Q04-Q05"] and backend.exp.saves == 0


@pytest.mark.usefixtures("measuring")
@pytest.mark.parametrize(
    "error",
    [OSError("note is read-only"), TypeError("not JSON serializable"), RuntimeError("bad note")],
)
def test_any_failed_note_save_after_the_batch_is_never_retried(error: Exception) -> None:
    backend = _backend(CheckZX90)
    backend.exp.save_error = error

    with pytest.raises(CalibrationNoteSaveError) as raised:
        _run_batch(CheckZX90(), backend, PAIRS)

    assert raised.value.__cause__ is error
    assert raised.value.abort_batch_retry is True
    assert backend.exp.measured == ["Q00-Q01", "Q04-Q05"]


@pytest.mark.usefixtures("measuring")
@pytest.mark.parametrize(
    "error",
    [Quel3HardwareStateError("port state unknown"), _wrapped(CancelledRun("cancelled"))],
    ids=["hardware", "wrapped-cancellation"],
)
def test_a_note_save_error_that_ends_the_batch_is_not_rewrapped(error: Exception) -> None:
    backend = _backend(CheckZX90)
    backend.exp.save_error = error

    with pytest.raises(type(error)) as raised:
        _run_batch(CheckZX90(), backend, PAIRS)

    assert raised.value is error


def test_a_single_run_passes_its_note_save_error_unchanged(
    measuring: list[tuple[str, RunResult]],
) -> None:
    backend = _backend(CheckZX90)
    backend.exp.save_error = TypeError("not JSON serializable")

    with pytest.raises(TypeError):
        CheckZX90().run(backend, "0-1")


@pytest.mark.usefixtures("measuring")
def test_qubex_logs_a_failed_note_write_and_the_batch_completes(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Qubex's ``CalibrationNote.save()`` logs a failed write and returns; nothing raises."""
    from qubex.experiment.models.calibration_note import CalibrationNote

    note_file = tmp_path / "notes" / "calib_note.json"
    note = CalibrationNote("chip", file_path=note_file)
    # The note's directory is a file by the time the batch saves it.
    (tmp_path / "notes").write_text("")
    backend = _backend(CheckZX90)
    backend.exp.calib_note = note

    with caplog.at_level(logging.ERROR):
        batch = _run_batch(CheckZX90(), backend, PAIRS)

    assert list(batch.results) == PAIRS
    assert not note_file.exists()
    assert "Failed to save ExperimentNote" in caplog.text


class TwoQubitExperiment(FakeExperiment):
    """The Qubex calls of the real ``CheckZX90`` and ``CheckJAZZ`` runs."""

    def __init__(self) -> None:
        super().__init__()
        self.hpi_pulse = {_label(qid): MagicMock(name=f"hpi{qid}") for qid in (0, 1, 4, 5)}
        self.drag_pi_pulse = {_label(qid): f"drag_pi:{qid}" for qid in (0, 1, 4, 5)}

    def zx90(self, control: str, target: str, **_kwargs: Any) -> str:
        return f"zx90:{control}-{target}"

    def repeat_sequence(self, *, sequence: str, **_kwargs: Any) -> Any:
        control, target = sequence.removeprefix("zx90:").split("-")
        self.measure((control, target))
        plot = SimpleNamespace(plot=lambda **_kwargs: go.Figure())
        return SimpleNamespace(data={control: plot, target: plot})

    def jazz_experiment(self, *, target_qubit: str, spectator_qubit: str, **_kwargs: Any) -> Any:
        self.measure((target_qubit, spectator_qubit))
        return SimpleNamespace(data={"zeta": -0.00002, "r2": 0.96})


def _task_runner() -> TaskRunner:
    state = MagicMock()
    state.get_task.side_effect = lambda name, _type, qid: CouplingTaskModel(
        name=name, qid=qid, task_id=f"task-{qid}", status=TaskStatusModel.RUNNING
    )
    result_processor = MagicMock()
    result_processor.attach_metadata.return_value = {}
    data_saver = MagicMock()
    data_saver.save_figures.return_value = ([], [])
    return TaskRunner(
        state=state,
        calib_dir="/tmp/calib",
        execution_id="exec-001",
        task_manager_id="tm-001",
        result_processor=result_processor,
        data_saver=data_saver,
        update_calibration_parameters=False,
    )


@pytest.mark.parametrize(("task_class", "saves"), [(CheckZX90, 1), (CheckJAZZ, 0)])
def test_v1_runs_a_coupling_batch_through_the_real_task(
    task_class: type[QubexTask], saves: int
) -> None:
    exp = TwoQubitExperiment()
    backend = FakeBackend(exp, _stored(task_class, PAIRS))

    _, results = _task_runner().execute_batch(task_class(), cast("Any", backend), PAIRS)

    assert {pair: result.success for pair, result in results.items()} == dict.fromkeys(PAIRS, True)
    assert exp.measured == ["Q00-Q01", "Q04-Q05"]
    # CheckZX90's run saves the note once per batch; CheckJAZZ's run never saves it.
    assert exp.saves == saves
