"""Tests for MongoNotificationRepository."""

from datetime import timedelta
from typing import Any

import pytest
from bson.errors import InvalidId

from qdash.common.utils.datetime import now
from qdash.dbmodel.workspace.notification import NotificationDocument
from qdash.repository.notification import (
    MongoNotificationRepository,
    NotificationFilter,
    NotificationRecord,
)


def _notification(
    key: str,
    *,
    recipient: str = "usr-alice",
    project_id: str = "proj-1",
    read: bool = False,
    age_minutes: int = 0,
) -> NotificationRecord:
    return NotificationRecord(
        project_id=project_id,
        recipient_user_id=recipient,
        recipient_username="alice",
        actor_username="bob",
        kind="forum_mention",
        source_type="forum_post",
        source_id=key,
        target_url="/forum/1",
        title=key,
        dedupe_key=key,
        read_at=now() if read else None,
        created_at=now() - timedelta(minutes=age_minutes),
    )


def test_filter_query_matches_every_project_when_project_is_empty() -> None:
    assert NotificationFilter(recipient_user_id="u", project_id="").to_query() == {
        "recipient_user_id": "u"
    }
    assert NotificationFilter(
        recipient_user_id="u", project_id="p", unread_only=True
    ).to_query() == {
        "recipient_user_id": "u",
        "project_id": "p",
        "read_at": None,
    }


def test_insert_unless_duplicate_rejects_a_repeated_dedupe_key(init_db: Any) -> None:
    repo = MongoNotificationRepository()

    assert repo.insert_unless_duplicate(_notification("n-1")) is True
    assert repo.insert_unless_duplicate(_notification("n-1")) is False
    assert NotificationDocument.find_all().count() == 1


def test_count_and_list_page_scope_to_the_recipient_newest_first(init_db: Any) -> None:
    repo = MongoNotificationRepository()
    for key, age in (("old", 30), ("new", 0), ("mid", 10)):
        repo.insert_unless_duplicate(_notification(key, age_minutes=age))
    repo.insert_unless_duplicate(_notification("read", read=True, age_minutes=5))
    repo.insert_unless_duplicate(_notification("other-project", project_id="proj-2"))
    repo.insert_unless_duplicate(_notification("other-user", recipient="usr-bob"))

    selection = NotificationFilter(recipient_user_id="usr-alice", project_id="proj-1")
    unread = NotificationFilter(
        recipient_user_id="usr-alice", project_id="proj-1", unread_only=True
    )

    assert repo.count(selection) == 4
    assert repo.count(unread) == 3
    page = repo.list_page(selection, skip=1, limit=2)
    assert [doc.dedupe_key for doc in page] == ["read", "mid"]


def test_find_for_recipient_hides_other_recipients_notifications(init_db: Any) -> None:
    repo = MongoNotificationRepository()
    doc = _notification("n-1")
    repo.insert_unless_duplicate(doc)

    assert repo.find_for_recipient(str(doc.id), "usr-alice") is not None
    assert repo.find_for_recipient(str(doc.id), "usr-bob") is None
    with pytest.raises(InvalidId):
        repo.find_for_recipient("not-an-object-id", "usr-alice")


def test_mark_read_updates_only_matching_unread_notifications(init_db: Any) -> None:
    repo = MongoNotificationRepository()
    repo.insert_unless_duplicate(_notification("a"))
    repo.insert_unless_duplicate(_notification("b", read=True))
    repo.insert_unless_duplicate(_notification("c", project_id="proj-2"))

    updated = repo.mark_read(
        NotificationFilter(recipient_user_id="usr-alice", project_id="proj-1"), now()
    )

    assert updated == 1
    unread = NotificationDocument.find({"read_at": None}).to_list()
    assert [doc.dedupe_key for doc in unread] == ["c"]
