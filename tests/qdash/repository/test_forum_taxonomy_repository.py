"""Tests for the forum category and label repositories."""

from typing import Any

from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.workspace.forum import ForumCategoryDocument, ForumLabelDocument
from qdash.repository.forum_taxonomy import (
    ForumLabelPresence,
    MongoForumCategoryRepository,
    MongoForumLabelRepository,
)

PROJECT_ID = "proj-1"


def _category(key: str, sort_order: int, *, is_archived: bool = False) -> ForumCategoryDocument:
    return ForumCategoryDocument(
        project_id=PROJECT_ID, key=key, name=key, sort_order=sort_order, is_archived=is_archived
    )


def _label(key: str, *, is_deleted: bool = False) -> ForumLabelDocument:
    doc = ForumLabelDocument(
        project_id=PROJECT_ID, key=key, name=key, color="#000000", is_deleted=is_deleted
    )
    doc.insert()
    return doc


def test_category_insert_if_absent_rejects_a_taken_key(init_db: Any) -> None:
    repo = MongoForumCategoryRepository()

    assert not repo.has_any(PROJECT_ID)
    assert repo.insert_if_absent(_category("qubit", 10))
    assert not repo.insert_if_absent(_category("qubit", 20))
    assert repo.has_any(PROJECT_ID)


def test_category_reads_respect_archive_and_order(init_db: Any) -> None:
    repo = MongoForumCategoryRepository()
    assert repo.max_sort_order(PROJECT_ID) is None
    for doc in (_category("b", 20), _category("a", 10), _category("old", 30, is_archived=True)):
        repo.insert_if_absent(doc)

    assert [c.key for c in repo.list_ordered(PROJECT_ID, include_archived=False)] == ["a", "b"]
    assert [c.key for c in repo.list_ordered(PROJECT_ID, include_archived=True)] == [
        "a",
        "b",
        "old",
    ]
    assert repo.max_sort_order(PROJECT_ID) == 30
    assert repo.count_active(PROJECT_ID) == 2
    assert repo.find(PROJECT_ID, "old") is not None
    assert repo.find(PROJECT_ID, "old", active_only=True) is None


def test_label_presence_lists_live_and_deleted_rows(init_db: Any) -> None:
    _label("agent")
    _label("question", is_deleted=True)

    rows = MongoForumLabelRepository().list_presence(PROJECT_ID)

    assert sorted(rows, key=lambda row: row.key) == [
        ForumLabelPresence(key="agent", name="agent", is_deleted=False),
        ForumLabelPresence(key="question", name="question", is_deleted=True),
    ]


def test_label_live_reads_skip_deleted_rows(init_db: Any) -> None:
    _label("agent")
    _label("question", is_deleted=True)
    repo = MongoForumLabelRepository()

    assert repo.find_live(PROJECT_ID, "question") is None
    assert [d.key for d in repo.list_live_by_keys(PROJECT_ID, ["agent", "question"])] == ["agent"]
    assert [d.key for d in repo.list_live(PROJECT_ID)] == ["agent"]
    assert {d.key for d in repo.list_all(PROJECT_ID)} == {"agent", "question"}
    assert not repo.insert_if_absent(
        ForumLabelDocument(project_id=PROJECT_ID, key="question", name="q", color="#111111")
    )


def test_restore_deleted_only_restores_a_deleted_row(init_db: Any) -> None:
    _label("agent", is_deleted=True)
    repo = MongoForumLabelRepository()
    restore = {
        "project_id": PROJECT_ID,
        "key": "agent",
        "name": "Agent",
        "description": "Ours",
        "color": "#abcdef",
        "system_info": SystemInfoModel(),
    }

    assert repo.restore_deleted(**restore)
    assert not repo.restore_deleted(**restore)
    restored = repo.find_live(PROJECT_ID, "agent")
    assert restored is not None
    assert (restored.name, restored.description, restored.color) == ("Agent", "Ours", "#abcdef")


def test_update_live_fields_does_not_write_a_deleted_label(init_db: Any) -> None:
    label = _label("agent")
    repo = MongoForumLabelRepository()
    label.name = "Renamed"

    assert repo.update_live_fields(label)
    assert repo.mark_deleted(PROJECT_ID, "agent")
    label.name = "Later"
    assert not repo.update_live_fields(label)
    [row] = ForumLabelDocument.get_collection().find({"key": "agent"})
    assert (row["name"], row["is_deleted"]) == ("Renamed", True)


def test_mark_deleted_keeps_the_row_and_remove_drops_it(init_db: Any) -> None:
    _label("agent")
    _label("custom")
    repo = MongoForumLabelRepository()

    assert repo.mark_deleted(PROJECT_ID, "agent")
    assert not repo.mark_deleted(PROJECT_ID, "agent")
    first_remove = repo.remove(PROJECT_ID, "custom")
    second_remove = repo.remove(PROJECT_ID, "custom")
    assert first_remove
    assert not second_remove
    assert {d.key for d in repo.list_all(PROJECT_ID)} == {"agent"}
