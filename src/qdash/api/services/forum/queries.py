"""Read queries over Forum posts shared by the thread operations."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from qdash.repository.forum import MongoForumPostRepository

if TYPE_CHECKING:
    from qdash.repository.forum import ForumPostRecord

_posts = MongoForumPostRepository()


def find_live_post(project_id: str, post_id: str) -> ForumPostRecord | None:
    """Return the undeleted post *post_id* of the project, root or reply."""
    return _posts.find_live(project_id, post_id)


def find_live_thread(project_id: str, post_id: str) -> ForumPostRecord | None:
    """Return the undeleted root thread *post_id* of the project."""
    return _posts.find_live_thread(project_id, post_id)


def search_clauses(q: str) -> list[dict[str, object]]:
    """The ``$or`` clauses of a free-text thread search; ``#12`` also matches thread 12."""
    term = q.strip()[:128]
    regex = {"$regex": re.escape(term.lstrip("#")), "$options": "i"}
    clauses: list[dict[str, object]] = [
        {field: regex}
        for field in (
            "title",
            "content",
            "chip_id",
            "target_id",
            "cooldown_id",
            "assignee_username",
            "status",
            "category",
            "labels",
        )
    ]
    number_text = term.removeprefix("#")
    if number_text.isdigit():
        clauses.append({"number": int(number_text)})
    return clauses


def reply_counts(project_id: str, root_ids: list[str]) -> dict[str, int]:
    """Return the number of undeleted replies of each given root thread."""
    return _posts.reply_counts(project_id, root_ids)
