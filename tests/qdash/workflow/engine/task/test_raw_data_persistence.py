"""Raw data is saved and referenced in history before postprocess, and its failures stay local.

These tests run the real ``TaskExecutor``, ``TaskStateManager``, ``ExecutionRecord``,
``FilesystemCalibDataSaver``, and ``TaskHistoryRecorder`` over the in-memory task result
history, so the files on disk and the history rows are the ones production would write.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast
from unittest.mock import MagicMock

import pytest
from typing_extensions import override

from qdash.datamodel.task import TaskStatusModel
from qdash.plugin_sdk import (
    OutputParameterModel,
    PostProcessResult,
    RawDataFile,
    RunResult,
    TaskWarning,
)
from qdash.repository.filesystem import (
    FIGURE_SAVE_FAILED,
    RAW_DATA_SAVE_FAILED,
    FilesystemCalibDataSaver,
)
from qdash.repository.inmemory import InMemoryTaskResultHistoryRepository
from qdash.workflow.engine.execution.record import ExecutionRecord
from qdash.workflow.engine.task.executor import TaskExecutor
from qdash.workflow.engine.task.history_recorder import TaskHistoryRecorder
from qdash.workflow.engine.task.state_manager import TaskStateManager
from qdash.workflow.engine.task.types import TaskExecutionError
from tests.qdash.workflow.engine.execution.test_record import MockExecutionRepository
from tests.qdash.workflow.engine.task.test_executor import MockSession, MockTask

if TYPE_CHECKING:
    from pathlib import Path

    from qdash.datamodel.task import BaseTaskResultModel
    from qdash.repository.inmemory.task_result_history import TaskResultHistoryEntry

TASK = "CheckRawData"
_BACKEND: Any = MockSession()


def _partial_then_fail(path: Path) -> None:
    path.write_bytes(b"half a netcdf file")
    raise OSError("disk full")


def _ok(content: bytes) -> RawDataFile:
    return RawDataFile(content=content, extension="bin")


def _failing() -> RawDataFile:
    return RawDataFile.from_writer(extension="bin", writer=_partial_then_fail)


class _RawDataTask(MockTask):
    """Task whose raw data and postprocess outcome are chosen per qid.

    Its postprocess records the history row as it stands when postprocess starts.
    """

    def __init__(
        self,
        history: InMemoryTaskResultHistoryRepository,
        raw_data: dict[str, list[Any]],
        *,
        postprocess_errors: dict[str, Exception] | None = None,
        postprocess_results: dict[str, PostProcessResult] | None = None,
        extract_error: Exception | None = None,
        extract_failing_qids: frozenset[str] = frozenset(),
    ) -> None:
        super().__init__(name=TASK)
        self._history = history
        self._raw_data = raw_data
        self._postprocess_errors = postprocess_errors or {}
        self._postprocess_results = postprocess_results or {}
        self._extract_error = extract_error
        self._extract_failing_qids = extract_failing_qids
        self.extract_calls: list[list[str]] = []
        self.postprocessed: list[str] = []
        self.history_at_postprocess: dict[str, list[str]] = {}

    @override
    def run(self, backend: Any, qid: str) -> RunResult:
        return RunResult(raw_result={})

    @override
    def batch_run(self, backend: Any, qids: list[str]) -> RunResult:
        return RunResult(raw_result={})

    @override
    def extract_raw_data(self, run_result: RunResult) -> list[Any]:
        if self._extract_error is not None:
            raise self._extract_error
        return next(iter(self._raw_data.values()))

    @override
    def extract_batch_raw_data(
        self, backend: Any, run_result: RunResult, qids: list[str]
    ) -> dict[str, list[Any]]:
        self.extract_calls.append(list(qids))
        failing = sorted(self._extract_failing_qids.intersection(qids))
        if failing:
            raise KeyError(f"no result for qid {failing[0]}")
        return {qid: self._raw_data.get(qid, []) for qid in qids}

    @override
    def postprocess(
        self, backend: Any, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        self.postprocessed.append(qid)
        self.history_at_postprocess[qid] = list(_history_entry(self._history, qid).raw_data_path)
        error = self._postprocess_errors.get(qid)
        if error is not None:
            raise error
        return self._postprocess_results.get(
            qid,
            PostProcessResult(
                output_parameters={"qubit_frequency": OutputParameterModel(value=5.0)}
            ),
        )


def _history_entry(
    history: InMemoryTaskResultHistoryRepository, qid: str
) -> TaskResultHistoryEntry:
    return [entry for entry in history._history if entry.qid == qid][-1]


class _Harness:
    def __init__(self, tmp_path: Path, qids: list[str]) -> None:
        self.state = TaskStateManager(qids=qids)
        self.raw_dir = tmp_path / "calib" / "raw_data"
        self.history = InMemoryTaskResultHistoryRepository()
        self.executor = TaskExecutor(
            state_manager=self.state,
            calib_dir=str(tmp_path / "calib"),
            execution_id="exec-1",
            task_manager_id="tm-1",
            history_recorder=TaskHistoryRecorder(
                task_result_history_repo=cast("Any", self.history),
                chip_history_repo=cast("Any", MagicMock()),
            ),
            data_saver=FilesystemCalibDataSaver(str(tmp_path / "calib")),
        )
        self.executor._backend_saver = cast("Any", MagicMock())
        self.record = ExecutionRecord.create(
            username="alice",
            execution_id="exec-1",
            calib_data_path=str(tmp_path / "calib"),
            chip_id="chip-1",
            project_id="project-1",
            repository=cast("Any", MockExecutionRepository()),
        ).save()

    def task(self, qid: str) -> BaseTaskResultModel:
        return self.state.get_task(TASK, "qubit", qid)

    def history_paths(self, qid: str) -> list[str]:
        return list(_history_entry(self.history, qid).raw_data_path)

    def files(self) -> dict[str, bytes]:
        return {path.name: path.read_bytes() for path in sorted(self.raw_dir.iterdir())}


def _codes(task: BaseTaskResultModel) -> list[str]:
    return [warning.code for warning in task.warnings]


def test_postprocess_error_keeps_raw_data_on_disk_and_in_history(tmp_path: Path) -> None:
    harness = _Harness(tmp_path, ["0"])
    task = _RawDataTask(
        harness.history,
        {"0": [_ok(b"iq")]},
        postprocess_errors={"0": RuntimeError("fit diverged")},
    )

    with pytest.raises(TaskExecutionError, match="fit diverged"):
        harness.executor.execute(task, _BACKEND, "0", harness.record)

    assert harness.files() == {f"{TASK}_0_raw_0.bin": b"iq"}
    saved = [str(harness.raw_dir / f"{TASK}_0_raw_0.bin")]
    # Referenced in history before postprocess ran, not only by the final record.
    assert task.history_at_postprocess == {"0": saved}
    assert harness.task("0").status == TaskStatusModel.FAILED
    assert harness.task("0").raw_data_path == saved
    assert _history_entry(harness.history, "0").status == TaskStatusModel.FAILED
    assert harness.history_paths("0") == saved


def test_failed_artifact_keeps_the_others_and_completes_with_a_warning(tmp_path: Path) -> None:
    harness = _Harness(tmp_path, ["0"])
    task = _RawDataTask(harness.history, {"0": [_ok(b"first"), _failing(), _ok(b"third")]})

    _, result = harness.executor.execute(task, _BACKEND, "0", harness.record)

    # No partial or temporary file is left for the failed artifact.
    assert harness.files() == {f"{TASK}_0_raw_0.bin": b"first", f"{TASK}_0_raw_2.bin": b"third"}
    saved = [str(harness.raw_dir / f"{TASK}_0_raw_{i}.bin") for i in (0, 2)]
    assert task.history_at_postprocess == {"0": saved}
    assert result.success
    assert harness.task("0").raw_data_path == saved
    assert _codes(harness.task("0")) == [RAW_DATA_SAVE_FAILED]
    assert "disk full" in harness.task("0").warnings[0].message
    assert harness.history_paths("0") == saved
    assert _history_entry(harness.history, "0").status == TaskStatusModel.COMPLETED


def test_batch_raw_data_failure_on_one_qid_spares_its_siblings(tmp_path: Path) -> None:
    harness = _Harness(tmp_path, ["0", "1"])
    task = _RawDataTask(harness.history, {"0": [_failing()], "1": [_ok(b"sibling")]})

    _, results = harness.executor.execute_batch(task, _BACKEND, ["0", "1"], harness.record)

    assert task.postprocessed == ["0", "1"]
    assert harness.files() == {f"{TASK}_1_raw_0.bin": b"sibling"}
    sibling = [str(harness.raw_dir / f"{TASK}_1_raw_0.bin")]
    assert task.history_at_postprocess == {"0": [], "1": sibling}
    assert results["0"].success
    assert results["1"].success
    assert _codes(harness.task("0")) == [RAW_DATA_SAVE_FAILED]
    assert _codes(harness.task("1")) == []
    assert harness.history_paths("0") == []
    assert harness.history_paths("1") == sibling


def test_batch_postprocess_error_keeps_each_qids_saved_raw_data(tmp_path: Path) -> None:
    harness = _Harness(tmp_path, ["0", "1"])
    task = _RawDataTask(
        harness.history,
        {"0": [_ok(b"zero")], "1": [_ok(b"one")]},
        postprocess_errors={"0": ValueError("analysis rejected")},
    )

    _, results = harness.executor.execute_batch(task, _BACKEND, ["0", "1"], harness.record)

    assert not results["0"].success
    assert results["1"].success
    for qid in ("0", "1"):
        saved = [str(harness.raw_dir / f"{TASK}_{qid}_raw_0.bin")]
        assert task.history_at_postprocess[qid] == saved
        assert harness.history_paths(qid) == saved
    assert harness.task("0").status == TaskStatusModel.FAILED


def test_batch_extraction_error_on_one_qid_spares_its_siblings(tmp_path: Path) -> None:
    harness = _Harness(tmp_path, ["0", "1"])
    task = _RawDataTask(
        harness.history,
        {"0": [_ok(b"zero")], "1": [_ok(b"one")]},
        extract_failing_qids=frozenset({"0"}),
    )

    _, results = harness.executor.execute_batch(task, _BACKEND, ["0", "1"], harness.record)

    # The batch call fails, so each qid is extracted on its own.
    assert task.extract_calls == [["0", "1"], ["0"], ["1"]]
    assert task.postprocessed == ["0", "1"]
    assert all(result.success for result in results.values())
    assert _codes(harness.task("0")) == [RAW_DATA_SAVE_FAILED]
    assert "not fully extracted" in harness.task("0").warnings[0].message
    assert _codes(harness.task("1")) == []
    assert harness.files() == {f"{TASK}_1_raw_0.bin": b"one"}
    sibling = [str(harness.raw_dir / f"{TASK}_1_raw_0.bin")]
    assert task.history_at_postprocess == {"0": [], "1": sibling}
    assert harness.history_paths("0") == []
    assert harness.history_paths("1") == sibling


def test_single_qid_extraction_error_warns_and_postprocesses(tmp_path: Path) -> None:
    harness = _Harness(tmp_path, ["0"])
    task = _RawDataTask(harness.history, {"0": []}, extract_error=KeyError("Q00"))

    _, result = harness.executor.execute(task, _BACKEND, "0", harness.record)

    assert result.success
    assert task.postprocessed == ["0"]
    assert _codes(harness.task("0")) == [RAW_DATA_SAVE_FAILED]


def test_postprocess_raw_data_is_skipped_after_a_partial_early_save(tmp_path: Path) -> None:
    """Postprocess raw data is a fallback, used only when the run saved none of its own."""
    harness = _Harness(tmp_path, ["0"])
    fallback = PostProcessResult(output_parameters={}, raw_data=[_ok(b"fallback")])
    task = _RawDataTask(
        harness.history,
        {"0": [_ok(b"early"), _failing()]},
        postprocess_results={"0": fallback},
    )

    harness.executor.execute(task, _BACKEND, "0", harness.record)

    early = [str(harness.raw_dir / f"{TASK}_0_raw_0.bin")]
    assert harness.files() == {f"{TASK}_0_raw_0.bin": b"early"}
    assert harness.task("0").raw_data_path == early
    assert harness.history_paths("0") == early
    assert _codes(harness.task("0")) == [RAW_DATA_SAVE_FAILED]


def test_postprocess_raw_data_is_saved_when_the_early_save_saved_nothing(tmp_path: Path) -> None:
    harness = _Harness(tmp_path, ["0"])
    fallback = PostProcessResult(output_parameters={}, raw_data=[_ok(b"fallback")])
    task = _RawDataTask(harness.history, {"0": [_failing()]}, postprocess_results={"0": fallback})

    harness.executor.execute(task, _BACKEND, "0", harness.record)

    saved = [str(harness.raw_dir / f"{TASK}_0_raw_0.bin")]
    assert harness.files() == {f"{TASK}_0_raw_0.bin": b"fallback"}
    assert harness.task("0").raw_data_path == saved
    assert harness.history_paths("0") == saved
    assert _codes(harness.task("0")) == [RAW_DATA_SAVE_FAILED]


class _Unsavable:
    """A figure the saver cannot handle."""


def test_retry_starts_without_the_previous_attempts_warnings_or_raw_data(
    tmp_path: Path,
) -> None:
    harness = _Harness(tmp_path, ["0"])
    quality = TaskWarning(code="low_quality_level", message="borderline peak")
    first = _RawDataTask(
        harness.history,
        {"0": [_ok(b"first"), _failing()]},
        postprocess_results={
            "0": PostProcessResult(output_parameters={}, figures=[_Unsavable()], warnings=[quality])
        },
    )

    harness.executor.execute(first, _BACKEND, "0", harness.record)

    first_task_id = harness.task("0").task_id
    first_paths = [str(harness.raw_dir / f"{TASK}_0_raw_0.bin")]
    # One attempt's warnings coexist: raw data first, then the task's, then figures.
    assert _codes(harness.task("0")) == [
        RAW_DATA_SAVE_FAILED,
        "low_quality_level",
        FIGURE_SAVE_FAILED,
    ]
    assert harness.task("0").raw_data_path == first_paths

    retry = _RawDataTask(harness.history, {"0": [_ok(b"second")]})
    harness.executor.execute(retry, _BACKEND, "0", harness.record)

    retried = harness.task("0")
    second_paths = [str(harness.raw_dir / f"{TASK}_0_raw_0_1.bin")]
    assert retried.task_id != first_task_id
    assert retried.warnings == []
    assert retried.raw_data_path == second_paths
    assert retry.history_at_postprocess == {"0": second_paths}
    rows = {entry.task_id: entry for entry in harness.history._history}
    assert rows[first_task_id].raw_data_path == first_paths
    assert rows[retried.task_id].raw_data_path == second_paths


def test_raw_data_warning_is_kept_with_the_postprocess_warnings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = _Harness(tmp_path, ["0"])
    quality = TaskWarning(code="low_quality_level", message="borderline peak")
    task = _RawDataTask(harness.history, {"0": [_failing()]})
    monkeypatch.setattr(
        task,
        "postprocess",
        MagicMock(return_value=PostProcessResult(output_parameters={}, warnings=[quality])),
    )

    harness.executor.execute(task, _BACKEND, "0", harness.record)

    assert _codes(harness.task("0")) == [RAW_DATA_SAVE_FAILED, "low_quality_level"]
