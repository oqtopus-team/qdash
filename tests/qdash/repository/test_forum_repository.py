"""Tests for the forum post repository: replies, reply counts, labels, and thread numbers."""

from typing import Any

from qdash.dbmodel.workspace.forum import ForumCounterDocument, ForumPostDocument
from qdash.repository.forum import MongoForumPostRepository

PROJECT_ID = "proj-1"


def _post(**fields: Any) -> ForumPostDocument:
    values: dict[str, Any] = {
        "project_id": PROJECT_ID,
        "category": "other",
        "username": "alice",
        "content": "body",
    }
    values.update(fields)
    doc = ForumPostDocument(**values)
    doc.insert()
    return doc


def test_find_live_and_find_live_thread_skip_deleted_and_replies(init_db: Any) -> None:
    root = _post(title="Root")
    reply = _post(parent_id=str(root.id))
    archived = _post(title="Gone", is_deleted=True)
    repo = MongoForumPostRepository()

    found_root = repo.find_live(PROJECT_ID, str(root.id))
    assert found_root is not None
    assert found_root.id == root.id
    assert repo.find_live(PROJECT_ID, str(reply.id)) is not None
    assert repo.find_live_thread(PROJECT_ID, str(reply.id)) is None
    assert repo.find_live(PROJECT_ID, str(archived.id)) is None
    assert repo.find_live("other-project", str(root.id)) is None


def test_reply_queries_count_and_order_live_replies(init_db: Any) -> None:
    root = _post(title="Root")
    other = _post(title="Other")
    first = _post(parent_id=str(root.id), content="first")
    second = _post(parent_id=str(root.id), content="second")
    _post(parent_id=str(root.id), content="gone", is_deleted=True)
    _post(parent_id=str(other.id), content="elsewhere")
    repo = MongoForumPostRepository()

    assert repo.count_live_replies(PROJECT_ID, str(root.id)) == 2
    assert [r.id for r in repo.list_live_replies(PROJECT_ID, str(root.id))] == [
        first.id,
        second.id,
    ]
    assert [r.id for r in repo.list_live_replies(PROJECT_ID, str(root.id), skip=1, limit=1)] == [
        second.id
    ]
    assert repo.reply_counts(PROJECT_ID, [str(root.id), str(other.id)]) == {
        str(root.id): 2,
        str(other.id): 1,
    }
    assert repo.reply_counts(PROJECT_ID, []) == {}


def test_archive_live_replies_marks_each_reply_deleted(init_db: Any) -> None:
    root = _post(title="Root")
    _post(parent_id=str(root.id))
    _post(parent_id=str(root.id))
    repo = MongoForumPostRepository()

    repo.archive_live_replies(PROJECT_ID, str(root.id))

    assert repo.count_live_replies(PROJECT_ID, str(root.id)) == 0
    assert ForumPostDocument.find({"parent_id": str(root.id), "is_deleted": True}).count() == 2


def test_pull_label_removes_the_key_only_in_the_project(init_db: Any) -> None:
    tagged = _post(title="Tagged", labels=["agent", "question"])
    foreign = _post(title="Foreign", project_id="other", labels=["agent"])

    MongoForumPostRepository().pull_label(PROJECT_ID, "agent")

    stored = ForumPostDocument.find_one({"_id": tagged.id}).run()
    untouched = ForumPostDocument.find_one({"_id": foreign.id}).run()
    assert stored is not None
    assert untouched is not None
    assert stored.labels == ["question"]
    assert untouched.labels == ["agent"]


def test_next_thread_number_seeds_from_existing_threads_then_increments(init_db: Any) -> None:
    _post(title="Numbered", number=7)
    _post(title="Unnumbered")
    repo = MongoForumPostRepository()

    assert repo.thread_number_seed(PROJECT_ID) == 7
    assert repo.next_thread_number(PROJECT_ID) == 8
    assert repo.next_thread_number(PROJECT_ID) == 9
    counter = ForumCounterDocument.find_one({"project_id": PROJECT_ID}).run()
    assert counter is not None
    assert counter.value == 9


def test_ensure_root_thread_number_assigns_once(init_db: Any) -> None:
    root = _post(title="Root")
    repo = MongoForumPostRepository()

    number = repo.ensure_root_thread_number(root)

    assert number == 2
    assert root.number == 2
    stored = ForumPostDocument.find_one({"_id": root.id}).run()
    assert stored is not None
    assert stored.number == 2
    assert repo.ensure_root_thread_number(root) == 2


def test_insert_agent_thread_returns_the_thread_inserted_first(init_db: Any) -> None:
    repo = MongoForumPostRepository()
    first = ForumPostDocument(
        project_id=PROJECT_ID,
        category="other",
        username="qdash",
        content="first",
        agent_intervention_id="int-1",
        agent_session_id="s-1",
    )
    assert repo.insert_agent_thread(first) is first

    again = repo.insert_agent_thread(
        ForumPostDocument(
            project_id=PROJECT_ID,
            category="other",
            username="qdash",
            content="second",
            agent_intervention_id="int-1",
            agent_session_id="s-1",
        )
    )

    assert again.id == first.id
    found = repo.find_agent_thread(PROJECT_ID, "int-1")
    assert found is not None
    assert found.id == first.id
    assert repo.find_agent_thread("other-project", "int-1") is None
