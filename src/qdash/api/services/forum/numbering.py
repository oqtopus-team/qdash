"""Project-scoped Forum thread numbers."""

from __future__ import annotations

from typing import TYPE_CHECKING

from qdash.repository.forum import MongoForumPostRepository

if TYPE_CHECKING:
    from qdash.repository.forum import ForumPostRecord

_posts = MongoForumPostRepository()


def next_thread_number(project_id: str) -> int:
    """Allocate the next project-scoped forum thread number atomically."""
    return _posts.next_thread_number(project_id)


def ensure_root_thread_number(doc: ForumPostRecord) -> int:
    """Ensure a root thread has a project-scoped display number."""
    return _posts.ensure_root_thread_number(doc)
