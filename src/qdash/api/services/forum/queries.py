"""Read queries over Forum posts shared by the thread operations."""

from __future__ import annotations

import re
from typing import cast

from bson import ObjectId

from qdash.dbmodel.forum import ForumPostDocument


def find_live_post(project_id: str, post_id: str) -> ForumPostDocument | None:
    """Return the undeleted post *post_id* of the project, root or reply."""
    return cast(
        "ForumPostDocument | None",
        ForumPostDocument.find_one(
            {"_id": ObjectId(post_id), "project_id": project_id, "is_deleted": False}
        ).run(),
    )


def find_live_thread(project_id: str, post_id: str) -> ForumPostDocument | None:
    """Return the undeleted root thread *post_id* of the project."""
    return cast(
        "ForumPostDocument | None",
        ForumPostDocument.find_one(
            {
                "_id": ObjectId(post_id),
                "project_id": project_id,
                "parent_id": None,
                "is_deleted": False,
            }
        ).run(),
    )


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
    if not root_ids:
        return {}
    pipeline = [
        {
            "$match": {
                "project_id": project_id,
                "parent_id": {"$in": root_ids},
                "is_deleted": False,
            }
        },
        {"$group": {"_id": "$parent_id", "count": {"$sum": 1}}},
    ]
    return {item["_id"]: item["count"] for item in ForumPostDocument.aggregate(pipeline).to_list()}
