"""Tests for the status and ID queries of MongoExecutionHistoryRepository."""

from typing import Any

from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.execution_history import ExecutionHistoryDocument
from qdash.repository.execution_history import MongoExecutionHistoryRepository

OPEN = ("running", "scheduled")


def _execution(execution_id: str, status: str, project_id: str = "proj-1") -> None:
    ExecutionHistoryDocument(
        project_id=project_id,
        username="tester",
        name="flow",
        execution_id=execution_id,
        calib_data_path="/tmp/calib",
        note={},
        status=status,
        tags=[],
        chip_id="chip-1",
        message="",
        system_info=SystemInfoModel(),
    ).insert()


def _ids(docs: list[ExecutionHistoryDocument]) -> list[str]:
    return sorted(doc.execution_id for doc in docs)


def test_list_with_status_filters_by_project_status_and_id(init_db: Any) -> None:
    _execution("e-1", "running")
    _execution("e-2", "scheduled")
    _execution("e-3", "completed")
    _execution("e-4", "running", project_id="proj-2")
    repo = MongoExecutionHistoryRepository()

    assert _ids(repo.list_with_status(project_id="proj-1", statuses=OPEN)) == ["e-1", "e-2"]
    only = repo.list_with_status(project_id="proj-1", statuses=OPEN, execution_id="e-2")
    assert _ids(only) == ["e-2"]
    closed = repo.list_with_status(project_id="proj-1", statuses=OPEN, execution_id="e-3")
    assert closed == []


def test_list_with_status_in_projects_reads_several_projects(init_db: Any) -> None:
    _execution("e-1", "running")
    _execution("e-2", "running", project_id="proj-2")
    _execution("e-3", "running", project_id="proj-3")
    _execution("e-4", "failed", project_id="proj-2")
    repo = MongoExecutionHistoryRepository()

    docs = repo.list_with_status_in_projects(project_ids=["proj-1", "proj-2"], statuses=OPEN)

    assert _ids(docs) == ["e-1", "e-2"]


def test_list_by_ids_stays_in_the_project(init_db: Any) -> None:
    _execution("e-1", "completed")
    _execution("e-2", "running")
    _execution("e-3", "running", project_id="proj-2")
    repo = MongoExecutionHistoryRepository()

    docs = repo.list_by_ids(project_id="proj-1", execution_ids=["e-1", "e-3"])

    assert _ids(docs) == ["e-1"]
