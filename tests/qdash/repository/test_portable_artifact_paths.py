"""Calibration artifact paths are stored relative to the calibration data root."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from qdash.datamodel.execution import ExecutionModel, ExecutionStatusModel
from qdash.datamodel.system_info import SystemInfoModel
from qdash.datamodel.task import QubitTaskModel, TaskStatusModel
from qdash.dbmodel.execution.execution_history import ExecutionHistoryDocument
from qdash.dbmodel.execution.task_result_history import TaskResultHistoryDocument
from qdash.repository.execution import MongoExecutionRepository
from qdash.repository.filesystem import FilesystemCalibDataSaver
from qdash.repository.task_result_history import MongoTaskResultHistoryRepository

if TYPE_CHECKING:
    from pathlib import Path

RUN = "projects/proj-1/chips/chip-1/executions/20261226/001"
PNG = b"\x89PNG\r\n\x1a\nPNG"


@pytest.fixture
def calib_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, init_db: Any) -> Path:
    base = tmp_path / "calib_data"
    base.mkdir()
    monkeypatch.setenv("CALIB_DATA_PATH", str(base))
    return base.resolve()


def _execution(path: str) -> ExecutionModel:
    return ExecutionModel(
        project_id="proj-1",
        username="alice",
        name="run",
        execution_id="20261226-001",
        calib_data_path=path,
        note={},
        status=ExecutionStatusModel.RUNNING,
        tags=[],
        chip_id="chip-1",
        start_at=None,
        end_at=None,
        elapsed_time=None,
        message="",
        system_info=SystemInfoModel(),
    )


def _stored_execution() -> dict[str, Any]:
    document = ExecutionHistoryDocument.get_collection().find_one({"execution_id": "20261226-001"})
    assert document is not None
    return document


def _stored_task(task_id: str) -> dict[str, Any]:
    document = TaskResultHistoryDocument.get_collection().find_one({"task_id": task_id})
    assert document is not None
    return document


def test_a_task_result_stores_relative_paths_on_insert_and_update(calib_data: Path) -> None:
    saver = FilesystemCalibDataSaver(str(calib_data / RUN))
    task = QubitTaskModel(name="CheckRabi", qid="0", status=TaskStatusModel.RUNNING)
    execution = _execution(str(calib_data / RUN))
    repository = MongoTaskResultHistoryRepository()

    task.figure_path, task.json_figure_path = saver.save_figures(
        [PNG, {"data": [], "layout": {}}], "CheckRabi", "qubit", "0"
    )
    repository.save(task, execution)
    inserted = _stored_task(task.task_id)
    raw_path = calib_data / RUN / "raw_data" / "CheckRabi_0_0.nc"
    repository.update_raw_data_path(
        project_id="proj-1", task_id=task.task_id, raw_data_path=[str(raw_path)]
    )
    progressed = _stored_task(task.task_id)
    task.raw_data_path = [str(raw_path)]
    repository.save(task, execution)
    updated = _stored_task(task.task_id)

    assert inserted["figure_path"] == [f"{RUN}/fig/CheckRabi_0_0.png"]
    assert inserted["json_figure_path"] == [f"{RUN}/fig/CheckRabi_0_1.json"]
    assert progressed["raw_data_path"] == [f"{RUN}/raw_data/CheckRabi_0_0.nc"]
    for field in ("figure_path", "json_figure_path", "raw_data_path"):
        assert updated[field] == progressed[field]
    # The workflow keeps working with the files it wrote.
    assert (calib_data / RUN / "fig" / "CheckRabi_0_0.png").is_file()
    assert task.figure_path == [str(calib_data / RUN / "fig" / "CheckRabi_0_0.png")]


def test_a_path_outside_the_root_is_stored_unchanged(calib_data: Path, tmp_path: Path) -> None:
    outside = str(tmp_path / "elsewhere" / "a.png")
    task = QubitTaskModel(
        name="CheckRabi", qid="0", status=TaskStatusModel.COMPLETED, figure_path=[outside]
    )

    MongoTaskResultHistoryRepository().save(task, _execution(str(calib_data / RUN)))

    assert _stored_task(task.task_id)["figure_path"] == [outside]


def test_an_execution_stores_a_relative_path_and_reads_back_an_absolute_one(
    calib_data: Path,
) -> None:
    repository = MongoExecutionRepository()
    repository.save(_execution(str(calib_data / RUN)))
    assert _stored_execution()["calib_data_path"] == RUN

    repository.save(_execution(str(calib_data / RUN)))
    assert _stored_execution()["calib_data_path"] == RUN

    model = repository.find_by_id("20261226-001")
    assert model is not None
    assert model.calib_data_path == str(calib_data / RUN)


@pytest.mark.parametrize("existing", [True, False])
def test_an_optimistic_update_stores_a_relative_path(calib_data: Path, existing: bool) -> None:
    repository = MongoExecutionRepository()
    initial = _execution(str(calib_data / RUN))
    if existing:
        repository.save(initial)

    def finish(model: ExecutionModel) -> None:
        model.message = "done"

    repository.update_with_optimistic_lock("20261226-001", finish, initial_model=initial)

    stored = _stored_execution()
    assert stored["message"] == "done"
    assert stored["calib_data_path"] == RUN


def test_an_execution_recorded_with_a_container_path_reads_unchanged(calib_data: Path) -> None:
    """Older documents keep absolute paths; nothing migrates them."""
    legacy = f"/app/calib_data/{RUN}"
    MongoExecutionRepository().save(_execution(""))
    ExecutionHistoryDocument.get_collection().update_one(
        {"execution_id": "20261226-001"}, {"$set": {"calib_data_path": legacy}}
    )

    model = MongoExecutionRepository().find_by_id("20261226-001")
    assert model is not None
    assert model.calib_data_path == legacy

    (calib_data / RUN).mkdir(parents=True)
    model = MongoExecutionRepository().find_by_id("20261226-001")
    assert model is not None
    assert model.calib_data_path == str(calib_data / RUN)
