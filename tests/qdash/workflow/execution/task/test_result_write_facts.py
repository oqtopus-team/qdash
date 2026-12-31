"""A task run's result says what its calibration database write did: the task result's ID,
the write itself with the revisions it gave, and whether the result was published."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from typing_extensions import override

from qdash.repository.calibration_state import CalibrationTarget
from qdash.repository.inmemory.chip_history import InMemoryChipHistoryRepository
from qdash.workflow.execution.session import StoreCalibrationDataProvider
from qdash.workflow.execution.task.context import TaskRunContext
from qdash.workflow.execution.task.results.history_recorder import TaskHistoryRecorder
from qdash.workflow.execution.task.results.result_saver import ResultSaver

from ...core.fakes import FREQ, CheckAmplitude, CheckFreq, FakeBackend
from ..test_session import CHIP, PROJECT, USER, History, calibration, execution

if TYPE_CHECKING:
    from pathlib import Path

    from qdash.plugin_sdk import BaseBackend, PostProcessResult, RunResult
    from qdash.repository.calibration_state import InMemoryCalibrationStateStore
    from qdash.workflow.execution.task.types import TaskExecutionResult


class RejectsOne(CheckAmplitude):
    name = "RejectsOne"

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        if qid == "1":
            return self.reject("fit failed")
        return super().postprocess(backend, qid, run_result)


class FailsOne(CheckAmplitude):
    name = "FailsOne"

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        if qid == "1":
            raise RuntimeError("analysis crashed")
        return super().postprocess(backend, qid, run_result)


def context(
    store: InMemoryCalibrationStateStore, tmp_path: Path, *, update: bool
) -> TaskRunContext:
    return TaskRunContext(
        username=USER,
        execution_id="20261230-001",
        qids=["0", "1"],
        calib_dir=str(tmp_path),
        history_recorder=TaskHistoryRecorder(History(), InMemoryChipHistoryRepository()),
        update_calibration_parameters=update,
        calibration_state=store,
    )


def backend_on(store: InMemoryCalibrationStateStore) -> FakeBackend:
    backend = FakeBackend()
    backend.bind_calibration_data_provider(StoreCalibrationDataProvider(store, PROJECT, CHIP))
    return backend


def revisions(store: InMemoryCalibrationStateStore, qid: str) -> dict[str, int]:
    read = store.read_parameters_with_revisions(CalibrationTarget(PROJECT, CHIP, qid, "qubit"))
    assert read is not None
    return read[1]


def task_id(run: TaskRunContext, result: TaskExecutionResult) -> str:
    return run.state.get_task(result.task_name, result.task_type, result.qid).task_id


def test_a_published_result_carries_its_write_and_the_revision_it_gave(tmp_path: Path):
    store = calibration(q0=5.0)
    before = revisions(store, "0").get(FREQ, 0)
    run = context(store, tmp_path, update=True)
    task = CheckFreq(params={"run": {"detuning": 1.0}})
    _, result = run.runner.execute(task, backend_on(store), "0", execution())
    assert result.success and result.published
    assert result.task_id and result.task_id == task_id(run, result)
    write = result.calibration_write
    assert write is not None and write.applied
    assert write.updated_values[FREQ]["value"] == 6.0
    assert write.revisions[FREQ] == revisions(store, "0")[FREQ] > before


def test_a_staged_result_publishes_nothing_and_writes_nothing(tmp_path: Path):
    store = calibration(q0=5.0)
    before = revisions(store, "0")
    run = context(store, tmp_path, update=False)
    task = CheckFreq(params={"run": {"detuning": 1.0}})
    _, result = run.runner.execute(task, backend_on(store), "0", execution())
    assert result.success and not result.published
    assert result.calibration_write is None
    assert result.task_id == task_id(run, result)
    assert revisions(store, "0") == before


@pytest.mark.parametrize("task_cls", [RejectsOne, FailsOne], ids=["rejected", "failed"])
def test_each_qid_of_a_batch_says_whether_it_published(
    tmp_path: Path, task_cls: type[CheckAmplitude]
) -> None:
    store = calibration(q0=5.0, q1=5.0)
    run = context(store, tmp_path, update=True)
    _, results = run.runner.execute_batch(task_cls(), backend_on(store), ["0", "1"], execution())
    accepted, refused = results["0"], results["1"]
    assert accepted.success and accepted.published
    assert accepted.calibration_write is not None
    assert accepted.calibration_write.revisions["amplitude"] == revisions(store, "0")["amplitude"]
    assert not refused.success and not refused.published
    assert refused.calibration_write is None
    assert "amplitude" not in revisions(store, "1")
    assert accepted.task_id == task_id(run, accepted)
    assert refused.task_id == task_id(run, refused) != accepted.task_id


def test_a_failure_after_the_write_keeps_it_on_the_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = calibration(q0=5.0, q1=5.0)
    original = ResultSaver._new_export_record

    def breaks_on_one(saver: ResultSaver, task: Any, record: Any, qid: str, *args: Any) -> Any:
        if qid == "1":
            raise RuntimeError("export record could not be built")
        return original(saver, task, record, qid, *args)

    monkeypatch.setattr(ResultSaver, "_new_export_record", breaks_on_one)
    run = context(store, tmp_path, update=True)
    _, results = run.runner.execute_batch(
        CheckAmplitude(), backend_on(store), ["0", "1"], execution()
    )
    failed = results["1"]
    assert not failed.success and not failed.published
    # The database holds the write, and the result says so.
    write = failed.calibration_write
    assert write is not None and write.applied
    assert write.revisions["amplitude"] == revisions(store, "1")["amplitude"]
    assert results["0"].published


def test_a_failure_right_after_the_write_keeps_it_on_the_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = calibration(q0=5.0, q1=5.0)
    original = ResultSaver._attach_previous_database_values

    def breaks_on_one(task_model: Any, *args: Any) -> None:
        if task_model.qid == "1":
            raise RuntimeError("previous values could not be attached")
        original(task_model, *args)

    monkeypatch.setattr(
        ResultSaver, "_attach_previous_database_values", staticmethod(breaks_on_one)
    )
    run = context(store, tmp_path, update=True)
    _, results = run.runner.execute_batch(
        CheckAmplitude(), backend_on(store), ["0", "1"], execution()
    )
    failed = results["1"]
    assert not failed.success and not failed.published
    write = failed.calibration_write
    assert write is not None and write.applied
    assert write.revisions["amplitude"] == revisions(store, "1")["amplitude"]
    assert results["0"].published
