"""Figure-saving failures degrade to warnings and never bypass validation or persistence.

These tests run the real ``TaskRunner`` with a real ``TaskState``,
``ExecutionRecord``, ``FilesystemCalibDataSaver`` and ``TaskHistoryRecorder``; only the
Mongo-backed calibration writes and history repositories are recorded in memory.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import MagicMock

import numpy as np
import plotly.graph_objects as go
import pytest
from typing_extensions import override

from qdash.common.mux_mapping import MuxMapping
from qdash.datamodel.task import BaseTaskResultModel, QubitTaskModel, TaskStatusModel
from qdash.plugin_sdk import (
    PNG_SIGNATURE,
    OutputParameterModel,
    PostProcessResult,
    RunResult,
    TaskWarning,
)
from qdash.repository.filesystem import FIGURE_SAVE_FAILED, FilesystemCalibDataSaver
from qdash.workflow.execution.record.record import ExecutionRecord
from qdash.workflow.execution.task.results.history_recorder import TaskHistoryRecorder
from qdash.workflow.execution.task.runner import TaskRunner
from qdash.workflow.execution.task.state import TaskState
from tests.qdash.workflow.execution.record.test_record import MockExecutionRepository
from tests.qdash.workflow.execution.task.test_task_runner import MockSession, MockTask

if TYPE_CHECKING:
    from collections.abc import Callable

    from qdash.datamodel.execution import ExecutionModel

PNG = PNG_SIGNATURE + b"fake-png-body"
QUALITY_WARNING = TaskWarning(code="low_quality_level", message="borderline peak")


def _qid(task: BaseTaskResultModel) -> str:
    assert isinstance(task, QubitTaskModel)
    return task.qid


class _Unsupported:
    """A figure the saver cannot handle."""


class _HistoryRepository:
    """In-memory task result history keeping a copy of every recorded state."""

    def __init__(self) -> None:
        self.records: list[BaseTaskResultModel] = []

    def save(self, task: BaseTaskResultModel, execution_model: ExecutionModel) -> None:
        self.records.append(task.model_copy(deep=True))

    def set_source_task_id(self, **_kwargs: Any) -> None:
        return None

    def update_progress(self, **_kwargs: Any) -> None:
        return None

    def update_raw_data_path(self, **_kwargs: Any) -> None:
        return None

    def update_native_export(self, **_kwargs: Any) -> bool:
        return True

    def find_native_export(self, **_kwargs: Any) -> tuple[bool, None]:
        return True, None

    def insert_task_result_if_absent(
        self, task: BaseTaskResultModel, execution_model: ExecutionModel
    ) -> bool:
        return False

    def mark_native_export_resync_requested(self, **_kwargs: Any) -> bool:
        return False

    def last(self, qid: str) -> BaseTaskResultModel:
        return [record for record in self.records if _qid(record) == qid][-1]


class _ProvenanceRecorder:
    """Keep the task each provenance record was built from."""

    def __init__(self) -> None:
        self.tasks: list[BaseTaskResultModel] = []

    def record_from_task(self, task: BaseTaskResultModel, execution_model: ExecutionModel) -> None:
        self.tasks.append(task.model_copy(deep=True))


class _ResultSaver:
    """Record what reaches the result saver: saved (``True``) or only noted as rejected."""

    def __init__(self, state: TaskState) -> None:
        self._state = state
        self.saves: dict[str, tuple[bool, set[str]]] = {}

    def save(
        self, task: Any, _record: ExecutionRecord, qid: str, _backend: Any, **_kwargs: Any
    ) -> None:
        self._record(task, qid, saved=True)

    def record_rejected_note(
        self, task: Any, _record: ExecutionRecord, qid: str, _backend: Any
    ) -> None:
        self._record(task, qid, saved=False)

    def _record(self, task: Any, qid: str, *, saved: bool) -> None:
        model = self._state.get_task(task.get_name(), task.get_task_type(), qid)
        self.saves[qid] = (saved, set(model.output_parameters))


def _reporting_r2(
    result: PostProcessResult, r2: dict[str, float] | None, qid: str
) -> PostProcessResult:
    """``result`` with ``r2[qid]`` as its ``"r2"`` quality metric, when ``r2`` has one."""
    if r2 is None or qid not in r2:
        return result
    return result.model_copy(update={"quality_metrics": {**result.quality_metrics, "r2": r2[qid]}})


class _FigureTask(MockTask):
    """Task whose postprocess result per qid comes from ``postprocess_for``."""

    def __init__(
        self,
        postprocess_for: Callable[[str], PostProcessResult],
        *,
        r2: dict[str, float] | None = None,
        is_mux_level: bool = False,
    ) -> None:
        super().__init__(name="CheckFigureFaults")
        self._postprocess_for = postprocess_for
        self._r2 = r2
        self.is_mux_level = is_mux_level

    @override
    def run(self, backend: Any, qid: str) -> RunResult:
        return RunResult(raw_result={})

    @override
    def run_batch(self, backend: Any, qids: list[str]) -> RunResult:
        return RunResult(raw_result={})

    @override
    def postprocess(self, backend: Any, qid: str, run_result: RunResult) -> PostProcessResult:
        return _reporting_r2(self._postprocess_for(qid), self._r2, qid)


class _Harness:
    def __init__(self, tmp_path: Path, qids: list[str], mux_mapping: MuxMapping | None) -> None:
        self.state = TaskState(qids=qids)
        self.calib_dir = tmp_path / "calib"
        self.history = _HistoryRepository()
        self.provenance = _ProvenanceRecorder()
        self.runner = TaskRunner(
            state=self.state,
            calib_dir=str(self.calib_dir),
            execution_id="exec-1",
            task_manager_id="tm-1",
            history_recorder=TaskHistoryRecorder(
                task_result_history_repo=cast("Any", self.history),
                chip_history_repo=cast("Any", MagicMock()),
                provenance_recorder=cast("Any", self.provenance),
            ),
            data_saver=FilesystemCalibDataSaver(str(self.calib_dir)),
            mux_mapping=mux_mapping,
        )
        self.result_saver = _ResultSaver(self.state)
        self.runner._result_saver = cast("Any", self.result_saver)
        self.repository = MockExecutionRepository()
        self.record = ExecutionRecord.create(
            username="alice",
            execution_id="exec-1",
            calib_data_path=str(self.calib_dir),
            chip_id="chip-1",
            project_id="project-1",
            repository=cast("Any", self.repository),
        ).save()

    def run(self, task: _FigureTask, qid: str, mode: str) -> tuple[bool, str]:
        session: Any = MockSession()
        if mode == "single":
            try:
                _, result = self.runner.execute(task, session, qid, self.record)
            except ValueError as error:
                return False, str(error)
            return result.success, result.message
        _, results = self.runner.execute_batch(task, session, [qid], self.record)
        return results[qid].success, results[qid].message

    def task(self, qid: str) -> BaseTaskResultModel:
        return self.state.get_task("CheckFigureFaults", "qubit", qid)

    def execution_calib_data(self, qid: str) -> dict[str, Any]:
        """Calibration data merged into the execution record."""
        return dict(self.record.calib_data.qubit.get(qid, {}))


def _result(
    figures: list[Any], *, validation_error: str | None = None, qid: str = "0"
) -> PostProcessResult:
    return PostProcessResult(
        output_parameters={"qubit_frequency": OutputParameterModel(value=5.0 + int(qid))},
        figures=figures,
        raw_data=[np.array([1.0, 2.0, 3.0])],
        validation_error=validation_error,
        warnings=[QUALITY_WARNING],
    )


def _codes(task: BaseTaskResultModel) -> list[str]:
    return [warning.code for warning in task.warnings]


def _names(paths: list[str]) -> list[str]:
    return [Path(path).name for path in paths]


@pytest.fixture
def harness(tmp_path: Path) -> _Harness:
    return _Harness(tmp_path, ["0"], None)


def _assert_recorded_everywhere(harness: _Harness, qid: str, status: TaskStatusModel) -> None:
    """History and provenance see the final status, warnings and saved figures."""
    task = harness.task(qid)
    history = harness.history.last(qid)
    assert history.status == status
    assert history.warnings == task.warnings
    assert history.figure_path == task.figure_path
    assert history.raw_data_path == task.raw_data_path
    provenance = [t for t in harness.provenance.tasks if _qid(t) == qid][-1]
    assert provenance.status == status
    assert provenance.warnings == task.warnings
    assert provenance.output_parameters.keys() == task.output_parameters.keys()


@pytest.mark.parametrize("mode", ["single", "batch"])
def test_one_unsavable_figure_keeps_outputs_and_other_figures(harness: _Harness, mode: str) -> None:
    task = _FigureTask(lambda qid: _result([PNG, _Unsupported(), {"data": []}]), r2={"0": 0.95})

    success, _ = harness.run(task, "0", mode)

    model = harness.task("0")
    assert success is True
    assert model.status == TaskStatusModel.COMPLETED
    assert _codes(model) == ["low_quality_level", FIGURE_SAVE_FAILED]
    assert "Figure 1 of CheckFigureFaults" in model.warnings[1].message
    assert _names(model.figure_path) == ["CheckFigureFaults_0_0.png"]
    assert _names(model.json_figure_path) == ["CheckFigureFaults_0_2.json"]
    assert all(Path(path).is_file() for path in model.figure_path + model.json_figure_path)
    assert [Path(path).suffix for path in model.raw_data_path] == [".nc"]
    assert set(model.output_parameters) == {"qubit_frequency"}
    assert harness.state.get_qubit_calib_data("0").keys() == {"qubit_frequency"}
    assert harness.execution_calib_data("0").keys() == {"qubit_frequency"}
    assert harness.result_saver.saves["0"] == (True, {"qubit_frequency"})
    _assert_recorded_everywhere(harness, "0", TaskStatusModel.COMPLETED)


@pytest.mark.parametrize("mode", ["single", "batch"])
def test_figure_saver_crash_does_not_skip_raw_data_or_persistence(
    harness: _Harness, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    def crash(*_args: Any, **_kwargs: Any) -> tuple[list[str], list[str]]:
        raise OSError("figure volume is read-only")

    monkeypatch.setattr(harness.runner.data_saver, "save_figures", crash)
    task = _FigureTask(lambda qid: _result([go.Figure()]), r2={"0": 0.95})

    success, _ = harness.run(task, "0", mode)

    model = harness.task("0")
    assert success is True
    assert model.status == TaskStatusModel.COMPLETED
    assert _codes(model) == ["low_quality_level", FIGURE_SAVE_FAILED]
    assert "OSError: figure volume is read-only" in model.warnings[1].message
    assert model.figure_path == []
    assert model.json_figure_path == []
    assert len(model.raw_data_path) == 1
    assert harness.execution_calib_data("0").keys() == {"qubit_frequency"}
    assert harness.result_saver.saves["0"] == (True, {"qubit_frequency"})
    _assert_recorded_everywhere(harness, "0", TaskStatusModel.COMPLETED)


@pytest.mark.parametrize("mode", ["single", "batch"])
def test_rejected_result_still_rolls_back_when_a_figure_fails(harness: _Harness, mode: str) -> None:
    task = _FigureTask(
        lambda qid: _result([_Unsupported(), PNG], validation_error="frequency out of range")
    )

    success, message = harness.run(task, "0", mode)

    model = harness.task("0")
    assert (success, message) == (False, "frequency out of range")
    assert model.status == TaskStatusModel.FAILED
    assert _codes(model) == ["low_quality_level", FIGURE_SAVE_FAILED]
    assert _names(model.figure_path) == ["CheckFigureFaults_0_1.png"]
    assert len(model.raw_data_path) == 1
    assert model.output_parameters == {}
    assert harness.state.get_qubit_calib_data("0") == {}
    assert harness.execution_calib_data("0") == {}
    assert harness.result_saver.saves["0"] == (False, set())
    _assert_recorded_everywhere(harness, "0", TaskStatusModel.FAILED)


@pytest.mark.parametrize("mode", ["single", "batch"])
def test_low_r2_still_rolls_back_when_figure_saving_crashes(
    harness: _Harness, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    monkeypatch.setattr(
        harness.runner.data_saver,
        "save_figures",
        MagicMock(side_effect=RuntimeError("kaleido crashed")),
    )
    task = _FigureTask(lambda qid: _result([go.Figure()]), r2={"0": 0.2})

    success, message = harness.run(task, "0", mode)

    model = harness.task("0")
    assert success is False
    assert "R² value too low" in message
    assert model.status == TaskStatusModel.FAILED
    assert _codes(model) == ["low_quality_level", FIGURE_SAVE_FAILED]
    assert model.output_parameters == {}
    assert harness.execution_calib_data("0") == {}
    assert harness.result_saver.saves["0"] == (False, set())
    assert len(model.raw_data_path) == 1
    _assert_recorded_everywhere(harness, "0", TaskStatusModel.FAILED)


def test_mux_distribution_isolates_figure_failures_per_qid(tmp_path: Path) -> None:
    harness = _Harness(tmp_path, ["0", "1", "2"], MuxMapping.from_groups({0: ["0", "1", "2"]}))

    def postprocess_for(qid: str) -> PostProcessResult:
        rejected = "ambiguous mapping" if qid == "2" else None
        return _result([_Unsupported(), PNG], validation_error=rejected, qid=qid)

    task = _FigureTask(postprocess_for, is_mux_level=True)

    success, _ = harness.run(task, "0", "single")

    assert success is True
    for qid in ("0", "1", "2"):
        model = harness.task(qid)
        assert _codes(model) == ["low_quality_level", FIGURE_SAVE_FAILED]
        assert _names(model.figure_path) == [f"CheckFigureFaults_{qid}_1.png"]
        assert _names(model.raw_data_path) == [f"CheckFigureFaults_{qid}_raw_0.nc"]
        assert Path(model.raw_data_path[0]).is_file()
    member = harness.task("1")
    assert member.status == TaskStatusModel.COMPLETED
    assert set(member.output_parameters) == {"qubit_frequency"}
    assert harness.result_saver.saves["1"] == (True, {"qubit_frequency"})
    assert harness.result_saver.saves["2"] == (False, set())
    assert harness.execution_calib_data("1").keys() == {"qubit_frequency"}
    rejected = harness.task("2")
    assert rejected.status == TaskStatusModel.FAILED
    assert rejected.message == "ambiguous mapping"
    assert rejected.output_parameters == {}
    assert harness.execution_calib_data("2") == {}
    for qid, status in (
        ("0", TaskStatusModel.COMPLETED),
        ("1", TaskStatusModel.COMPLETED),
        ("2", TaskStatusModel.FAILED),
    ):
        _assert_recorded_everywhere(harness, qid, status)


def test_mux_distribution_survives_a_figure_saver_crash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = _Harness(tmp_path, ["0", "1"], MuxMapping.from_groups({0: ["0", "1"]}))
    monkeypatch.setattr(
        harness.runner.data_saver,
        "save_figures",
        MagicMock(side_effect=TypeError("Object of type complex is not JSON serializable")),
    )
    task = _FigureTask(lambda qid: _result([go.Figure()], qid=qid), is_mux_level=True)

    success, _ = harness.run(task, "0", "single")

    assert success is True
    member = harness.task("1")
    assert member.status == TaskStatusModel.COMPLETED
    assert _codes(member) == ["low_quality_level", FIGURE_SAVE_FAILED]
    assert member.figure_path == []
    assert _names(member.raw_data_path) == ["CheckFigureFaults_1_raw_0.nc"]
    assert harness.result_saver.saves["1"] == (True, {"qubit_frequency"})
    _assert_recorded_everywhere(harness, "1", TaskStatusModel.COMPLETED)
