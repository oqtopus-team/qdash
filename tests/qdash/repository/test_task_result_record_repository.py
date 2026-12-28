"""Tests for the repository of API reads and edits of stored task results."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import mongomock
import pytest

from qdash.dbmodel.execution.task_result_history import TaskResultHistoryDocument
from qdash.repository.task_result_record import (
    MongoTaskResultRecordRepository,
    TaskResultPosition,
)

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


def test_list_rows_pages_oldest_first_and_breaks_ties_in_reverse(init_db: Any) -> None:
    _insert("new", start_at=DAY.replace(hour=8))
    _insert("tie-b", start_at=DAY.replace(hour=5))
    _insert("tie-a", start_at=DAY.replace(hour=5))
    _insert("other-project", project_id="proj-2", start_at=DAY.replace(hour=1))
    repo = MongoTaskResultRecordRepository()

    first = repo.list_rows({"project_id": PROJECT_ID}, skip=0, limit=2, sort_order="asc")
    rest = repo.list_rows({"project_id": PROJECT_ID}, skip=2, limit=2, sort_order="asc")

    assert [row.task_id for row in first] == ["tie-b", "tie-a"]
    assert [row.task_id for row in rest] == ["new"]


def _list_pipeline(
    monkeypatch: pytest.MonkeyPatch,
    query: dict[str, Any],
    *,
    skip: int = 0,
    sort_order: Literal["desc", "asc"] = "desc",
    after: TaskResultPosition | None = None,
) -> list[dict[str, Any]]:
    """The stages ``list_rows`` sends to MongoDB."""
    sent: list[list[dict[str, Any]]] = []

    def record(self: Any, pipeline: list[dict[str, Any]], **_: Any) -> Iterator[dict[str, Any]]:
        sent.append(pipeline)
        return iter(())

    monkeypatch.setattr(mongomock.Collection, "aggregate", record)
    MongoTaskResultRecordRepository().list_rows(
        query, skip=skip, limit=2, sort_order=sort_order, after=after
    )
    [pipeline] = sent
    return pipeline


@pytest.mark.parametrize(
    ("sort_order", "sort"),
    [
        ("desc", [("start_at", -1), ("task_id", 1)]),
        ("asc", [("start_at", 1), ("task_id", -1)]),
    ],
)
def test_list_rows_sorts_along_the_index_in_both_directions(
    init_db: Any,
    monkeypatch: pytest.MonkeyPatch,
    sort_order: Literal["desc", "asc"],
    sort: list[tuple[str, int]],
) -> None:
    pipeline = _list_pipeline(
        monkeypatch, {"project_id": PROJECT_ID}, skip=4, sort_order=sort_order
    )

    assert [next(iter(stage)) for stage in pipeline] == [
        "$match",
        "$sort",
        "$skip",
        "$limit",
        "$project",
    ]
    assert list(pipeline[1]["$sort"].items()) == sort


def test_list_rows_seeks_to_the_position_it_continues_from(
    init_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    query = {"project_id": PROJECT_ID, "start_at": {"$gte": DAY}}
    after = TaskResultPosition(start_at=DAY, task_id="t")

    newest_first = _list_pipeline(monkeypatch, query, after=after)
    oldest_first = _list_pipeline(monkeypatch, query, after=after, sort_order="asc")

    assert newest_first[0]["$match"] == {
        "$and": [
            query,
            {"start_at": {"$not": {"$gt": DAY}}},
            {
                "$or": [
                    {"start_at": {"$lt": DAY}},
                    {"start_at": DAY, "task_id": {"$gt": "t"}},
                    {"start_at": None},
                ]
            },
        ]
    }
    assert oldest_first[0]["$match"] == {
        "$and": [
            query,
            {"start_at": {"$gte": DAY}},
            {
                "$or": [
                    {"start_at": {"$gt": DAY}},
                    {"start_at": DAY, "task_id": {"$lt": "t"}},
                ]
            },
        ]
    }
    assert all("$skip" not in stage for stage in newest_first)


@pytest.mark.parametrize(
    ("sort_order", "expected"),
    [("desc", ["tie-b", "tie-c", "old", "undated"]), ("asc", ["new"])],
)
def test_list_rows_continues_behind_a_position_within_a_tie(
    init_db: Any, sort_order: Literal["desc", "asc"], expected: list[str]
) -> None:
    tie = DAY.replace(hour=5)
    _insert("new", start_at=DAY.replace(hour=8))
    for task_id in ("tie-a", "tie-b", "tie-c"):
        _insert(task_id, start_at=tie)
    _insert("old", start_at=DAY.replace(hour=1))
    _insert("undated")
    TaskResultHistoryDocument.get_collection().update_one(
        {"task_id": "undated"}, {"$set": {"start_at": None}}
    )
    _insert("elsewhere", project_id="proj-2", start_at=tie)

    rows = MongoTaskResultRecordRepository().list_rows(
        {"project_id": PROJECT_ID},
        skip=0,
        limit=10,
        sort_order=sort_order,
        after=TaskResultPosition(start_at=tie, task_id="tie-a"),
    )

    assert [row.task_id for row in rows] == expected


def test_list_rows_reduces_the_stack_trace_and_figures_inside_mongodb(init_db: Any) -> None:
    _insert("failed", stack_trace="Traceback", figure_path=["a.png", "", "  ", None, "b.png"])
    _insert("legacy", stack_trace=None, figure_path=None)
    _insert("plain")
    TaskResultHistoryDocument.get_collection().update_one(
        {"task_id": "plain"}, {"$unset": {"stack_trace": "", "figure_path": ""}}
    )

    rows = MongoTaskResultRecordRepository().list_rows({"project_id": PROJECT_ID}, skip=0, limit=10)

    assert [(row.task_id, row.has_stack_trace, row.figure_count) for row in rows] == [
        ("failed", True, 2),
        ("legacy", False, 0),
        ("plain", False, 0),
    ]
    # Neither the text nor the paths leave MongoDB.
    assert all((row.stack_trace, row.figure_path) == ("", []) for row in rows)


def test_count_by_status_groups_every_match(init_db: Any) -> None:
    _insert("ok-1")
    _insert("ok-2")
    _insert("bad", status="failed")
    _insert("elsewhere", project_id="proj-2", status="failed")

    counts = MongoTaskResultRecordRepository().count_by_status({"project_id": PROJECT_ID})

    assert counts == {"completed": 2, "failed": 1}


def test_get_figure_paths_is_scoped_to_the_project(init_db: Any) -> None:
    _insert("two", figure_path=["a.png", "b.png"])
    _insert("null", figure_path=None)
    _insert("elsewhere", project_id="proj-2", figure_path=["c.png"])
    repo = MongoTaskResultRecordRepository()

    assert repo.get_figure_paths(project_id=PROJECT_ID, task_id="two") == ["a.png", "b.png"]
    assert repo.get_figure_paths(project_id=PROJECT_ID, task_id="null") == []
    assert repo.get_figure_paths(project_id=PROJECT_ID, task_id="elsewhere") is None
    assert repo.get_figure_paths(project_id=PROJECT_ID, task_id="missing") is None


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
