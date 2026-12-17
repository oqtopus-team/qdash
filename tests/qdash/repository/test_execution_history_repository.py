"""Tests for the status and ID queries of MongoExecutionHistoryRepository."""

from datetime import UTC, datetime, timedelta
from typing import Any

from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.execution_history import ExecutionHistoryDocument
from qdash.repository.execution_history import ExecutionListRow, MongoExecutionHistoryRepository
from qdash.repository.types import SortDirection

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


def _started(execution_id: str, start_at: datetime, project_id: str = "proj-1") -> None:
    _execution(execution_id, "completed", project_id=project_id)
    ExecutionHistoryDocument.get_collection().update_one(
        {"execution_id": execution_id}, {"$set": {"start_at": start_at}}
    )


def test_heads_and_counts_by_chip_leave_out_excluded_executions(init_db: Any) -> None:
    day = datetime(2026, 12, 1, tzinfo=UTC)
    _started("e-1", day + timedelta(hours=1))
    _started("e-2", day + timedelta(hours=2))
    _started("e-3", day + timedelta(hours=2))
    _started("e-4", day + timedelta(hours=3))
    _started("e-5", day + timedelta(days=1))
    _started("e-6", day + timedelta(hours=4), project_id="proj-2")
    repo = MongoExecutionHistoryRepository()
    window = (day, day + timedelta(days=1))

    heads = repo.list_heads_by_chip(
        project_id="proj-1", chip_id="chip-1", started_between=window, excluding=["e-4"], limit=2
    )

    assert [head["execution_id"] for head in heads] == ["e-3", "e-2"]
    assert set(heads[0]) == {"execution_id", "start_at"}
    assert repo.count_by_chip(project_id="proj-1", chip_id="chip-1", started_between=window) == 4
    assert (
        repo.count_by_chip(
            project_id="proj-1", chip_id="chip-1", started_between=window, excluding=["e-4"]
        )
        == 3
    )
    assert repo.count_by_chip(project_id="proj-1", chip_id="chip-1") == 5


def test_list_rows_by_ids_reads_list_rows_of_the_project(init_db: Any) -> None:
    _execution("e-1", "completed")
    _execution("e-2", "completed", project_id="proj-2")
    repo = MongoExecutionHistoryRepository()

    rows = repo.list_rows_by_ids(project_id="proj-1", execution_ids=["e-1", "e-2"])

    assert [row.execution_id for row in rows] == ["e-1"]
    assert isinstance(rows[0], ExecutionListRow)


def test_find_runs_a_service_built_query(init_db: Any) -> None:
    _execution("e-1", "completed")
    _execution("e-2", "failed")
    repo = MongoExecutionHistoryRepository()

    assert _ids(repo.find({"project_id": "proj-1", "status": "failed"})) == ["e-2"]


def test_find_sorts_only_when_asked(init_db: Any) -> None:
    start = datetime(2026, 12, 1, tzinfo=UTC)
    _started("e-b", start)
    _started("e-a", start)
    _started("e-c", start - timedelta(minutes=1))

    found = MongoExecutionHistoryRepository().find(
        {"project_id": "proj-1"},
        sort=[("start_at", SortDirection.ASCENDING), ("execution_id", SortDirection.ASCENDING)],
    )

    assert [e.execution_id for e in found] == ["e-c", "e-a", "e-b"]
    assert _ids(MongoExecutionHistoryRepository().find({"project_id": "proj-1"})) == [
        "e-a",
        "e-b",
        "e-c",
    ]


def test_find_on_chip_requires_the_chip_and_the_project(init_db: Any) -> None:
    _execution("e-1", "completed")
    _execution("e-2", "completed", project_id="proj-2")
    repo = MongoExecutionHistoryRepository()

    found = repo.find_on_chip("proj-1", "chip-1", "e-1")

    assert found is not None
    assert found.execution_id == "e-1"
    assert repo.find_on_chip("proj-1", "chip-2", "e-1") is None
    assert repo.find_on_chip("proj-1", "chip-1", "e-2") is None
