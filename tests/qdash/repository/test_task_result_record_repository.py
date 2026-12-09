"""Tests for the repository of API reads and edits of stored task results."""

from datetime import UTC, datetime, timedelta
from typing import Any

from qdash.dbmodel.task_result_history import TaskResultHistoryDocument
from qdash.repository.task_result_record import MongoTaskResultRecordRepository

PROJECT_ID = "proj-1"
DAY = datetime(2026, 5, 5, tzinfo=UTC)


def _insert(task_id: str, **fields: Any) -> None:
    start_at = fields.pop("start_at", DAY.replace(hour=9))
    row: dict[str, Any] = {
        "project_id": PROJECT_ID,
        "username": "alice",
        "task_id": task_id,
        "name": "CheckRabi",
        "upstream_id": "",
        "status": "completed",
        "message": "",
        "stack_trace": "",
        "input_parameters": {},
        "output_parameters": {},
        "output_parameter_names": [],
        "note": {},
        "figure_path": [],
        "start_at": start_at,
        "end_at": start_at + timedelta(minutes=1),
        "elapsed_time": 60.0,
        "task_type": "qubit",
        "system_info": {},
        "qid": "0",
        "execution_id": "exec-1",
        "tags": [],
        "chip_id": "chip-1",
        **fields,
    }
    TaskResultHistoryDocument.get_collection().insert_one(row)


def _stored(task_id: str) -> TaskResultHistoryDocument:
    doc = TaskResultHistoryDocument.find_one({"task_id": task_id}).run()
    assert doc is not None
    return doc


def test_list_rows_pages_newest_first_and_breaks_ties_by_task_id(init_db: Any) -> None:
    _insert("old", start_at=DAY.replace(hour=1))
    _insert("tie-b", start_at=DAY.replace(hour=5))
    _insert("tie-a", start_at=DAY.replace(hour=5))
    _insert("other-project", project_id="proj-2", start_at=DAY.replace(hour=9))
    repo = MongoTaskResultRecordRepository()

    first = repo.list_rows({"project_id": PROJECT_ID}, skip=0, limit=2)
    rest = repo.list_rows({"project_id": PROJECT_ID}, skip=2, limit=2)

    assert [row.task_id for row in first] == ["tie-a", "tie-b"]
    assert [row.task_id for row in rest] == ["old"]


def test_count_by_status_groups_every_match(init_db: Any) -> None:
    _insert("ok-1")
    _insert("ok-2")
    _insert("bad", status="failed")
    _insert("elsewhere", project_id="proj-2", status="failed")

    counts = MongoTaskResultRecordRepository().count_by_status({"project_id": PROJECT_ID})

    assert counts == {"completed": 2, "failed": 1}


def test_list_re_executions_returns_children_of_the_source_in_the_project(
    init_db: Any,
) -> None:
    _insert("source")
    _insert("child", source_task_id="source")
    _insert("unrelated", source_task_id="another")
    _insert("foreign-child", project_id="proj-2", source_task_id="source")

    children = MongoTaskResultRecordRepository().list_re_executions(
        project_id=PROJECT_ID, task_id="source"
    )

    assert [child.task_id for child in children] == ["child"]


def test_find_latest_in_window_keeps_the_newest_result_per_qid(init_db: Any) -> None:
    _insert("q0-early", start_at=DAY.replace(hour=1))
    _insert("q0-late", start_at=DAY.replace(hour=5))
    _insert("q1", qid="1", start_at=DAY.replace(hour=3))
    _insert("q1-next-day", qid="1", start_at=DAY + timedelta(days=1))
    _insert("q0-other-task", name="CheckT1", start_at=DAY.replace(hour=9))

    rows = MongoTaskResultRecordRepository().find_latest_in_window(
        project_id=PROJECT_ID,
        chip_id="chip-1",
        task="CheckRabi",
        qids=["0", "1"],
        start_time=DAY,
        end_time=DAY + timedelta(days=1),
    )

    assert sorted(row.task_id for row in rows) == ["q0-late", "q1"]


def test_set_excluded_records_the_editor_and_drops_the_reason_on_restore(init_db: Any) -> None:
    _insert("task-1")
    repo = MongoTaskResultRecordRepository()

    excluded = repo.set_excluded(
        project_id=PROJECT_ID,
        task_id="task-1",
        excluded=True,
        reason="drifted",
        user_id="u-1",
        username="alice",
    )
    assert excluded is not None
    stored = _stored("task-1")
    assert (stored.excluded, stored.excluded_reason, stored.excluded_by) == (
        True,
        "drifted",
        "alice",
    )
    assert stored.excluded_at is not None

    repo.set_excluded(
        project_id=PROJECT_ID,
        task_id="task-1",
        excluded=False,
        reason="ignored",
        user_id="u-2",
        username="bob",
    )
    stored = _stored("task-1")
    assert (stored.excluded, stored.excluded_reason, stored.excluded_by) == (False, "", "bob")


def test_set_excluded_is_scoped_to_the_project(init_db: Any) -> None:
    _insert("task-1")

    result = MongoTaskResultRecordRepository().set_excluded(
        project_id="proj-2",
        task_id="task-1",
        excluded=True,
        reason="",
        user_id="u-1",
        username="alice",
    )

    assert result is None
    assert _stored("task-1").excluded is False


def test_find_by_name_and_status_matches_all_three(init_db: Any) -> None:
    _insert("edit", name="ManualParameterEdit")
    _insert("failed-edit", name="ManualParameterEdit", status="failed")
    repo = MongoTaskResultRecordRepository()

    def find(task_id: str) -> TaskResultHistoryDocument | None:
        return repo.find_by_name_and_status(
            project_id=PROJECT_ID, task_id=task_id, name="ManualParameterEdit", status="completed"
        )

    found = find("edit")
    assert found is not None
    assert found.task_id == "edit"
    assert find("failed-edit") is None


def test_insert_then_save_writes_the_record(init_db: Any) -> None:
    _insert("template")
    record = _stored("template").model_copy(update={"id": None, "task_id": "new"})
    repo = MongoTaskResultRecordRepository()

    repo.insert(record)
    record.status = "failed"
    repo.save(record)

    assert _stored("new").status == "failed"
