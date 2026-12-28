"""Forum post repository: threads, replies, thread numbers, and reply counts."""

import time
from typing import Any, TypeAlias

from bson import ObjectId
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from qdash.common.utils.datetime import now
from qdash.dbmodel.forum import (
    FORUM_THREAD_STATUSES,
    AgentFeedbackMetadata,
    ForumCounterDocument,
    ForumPostDocument,
)

__all__ = [
    "FORUM_THREAD_STATUSES",
    "AgentFeedbackRecord",
    "ForumPostRecord",
    "MongoForumPostRepository",
]

# The stored forum post, and the agent feedback on it, this repository returns and accepts.
# Services name them through these aliases so they depend on the repository's contract, not on
# the persistence model.
ForumPostRecord: TypeAlias = ForumPostDocument
AgentFeedbackRecord: TypeAlias = AgentFeedbackMetadata


def _live_replies_query(project_id: str, root_id: str) -> dict[str, Any]:
    return {"project_id": project_id, "parent_id": root_id, "is_deleted": False}


class MongoForumPostRepository:
    """MongoDB access to project forum posts and their thread-number counter."""

    def find_live(self, project_id: str, post_id: str) -> ForumPostDocument | None:
        """Return the undeleted post *post_id* of the project, root or reply."""
        return ForumPostDocument.find_one(
            {"_id": ObjectId(post_id), "project_id": project_id, "is_deleted": False}
        ).run()

    def find_live_thread(self, project_id: str, post_id: str) -> ForumPostDocument | None:
        """Return the undeleted root thread *post_id* of the project."""
        return ForumPostDocument.find_one(
            {
                "_id": ObjectId(post_id),
                "project_id": project_id,
                "parent_id": None,
                "is_deleted": False,
            }
        ).run()

    def count(self, query: dict[str, Any]) -> int:
        """Return the number of posts matching *query*."""
        return ForumPostDocument.find(query).count()

    def list_newest_first(
        self, query: dict[str, Any], *, skip: int, limit: int
    ) -> list[ForumPostDocument]:
        """Return a page of posts matching *query*, newest first."""
        return (
            ForumPostDocument.find(query)
            .sort("-system_info.created_at")
            .skip(skip)
            .limit(limit)
            .to_list()
        )

    def count_live_replies(self, project_id: str, root_id: str) -> int:
        """Return the number of undeleted replies of the root thread *root_id*."""
        return ForumPostDocument.find(_live_replies_query(project_id, root_id)).count()

    def list_live_replies(
        self, project_id: str, root_id: str, *, skip: int = 0, limit: int | None = None
    ) -> list[ForumPostDocument]:
        """Return the undeleted replies of *root_id*, oldest first."""
        finder = ForumPostDocument.find(_live_replies_query(project_id, root_id)).sort(
            "system_info.created_at"
        )
        if skip:
            finder = finder.skip(skip)
        if limit is not None:
            finder = finder.limit(limit)
        return finder.to_list()

    def reply_counts(self, project_id: str, root_ids: list[str]) -> dict[str, int]:
        """Return the number of undeleted replies of each given root thread, in one query."""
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
        rows = ForumPostDocument.aggregate(pipeline).to_list()
        return {item["_id"]: item["count"] for item in rows}

    def insert(self, post: ForumPostDocument) -> None:
        """Insert a new post."""
        post.insert()

    def find_agent_thread(self, project_id: str, intervention_id: str) -> ForumPostDocument | None:
        """The thread opened for an agent intervention, archived or deleted or not."""
        return ForumPostDocument.find_one(
            {"project_id": project_id, "agent_intervention_id": intervention_id}
        ).run()

    def insert_agent_thread(self, post: ForumPostDocument) -> ForumPostDocument:
        """Insert an agent intervention's thread, or return the one inserted first.

        The intervention's thread is unique; when another attempt inserted it first, that
        thread is returned. Re-raises the duplicate-key error when no thread of the
        intervention is found, so a collision on another unique field is not hidden.
        """
        try:
            post.insert()
        except DuplicateKeyError:
            existing = (
                self.find_agent_thread(post.project_id, post.agent_intervention_id)
                if post.agent_intervention_id is not None
                else None
            )
            if existing is None:
                raise
            return existing
        return post

    def save(self, post: ForumPostDocument) -> None:
        """Replace a stored post with *post*."""
        post.save()

    def archive_live_replies(self, project_id: str, root_id: str) -> None:
        """Mark every undeleted reply of *root_id* deleted, stamping each one's update time."""
        replies = ForumPostDocument.find(_live_replies_query(project_id, root_id)).to_list()
        for reply in replies:
            reply.is_deleted = True
            reply.system_info.update_time()
            reply.save()

    def pull_label(self, project_id: str, key: str) -> None:
        """Remove label *key* from every post of the project."""
        ForumPostDocument.get_collection().update_many(
            {"project_id": project_id, "labels": key},
            {"$pull": {"labels": key}},
        )

    def thread_number_seed(self, project_id: str) -> int:
        """Return a safe current counter value for an existing project."""
        root_filter: dict[str, Any] = {"project_id": project_id, "parent_id": None}
        collection = ForumPostDocument.get_collection()
        root_count = collection.count_documents(root_filter)
        max_docs = list(
            collection.aggregate(
                [
                    {"$match": {**root_filter, "number": {"$type": "int"}}},
                    {"$group": {"_id": None, "max_number": {"$max": "$number"}}},
                ]
            )
        )
        max_number = int(max_docs[0].get("max_number") or 0) if max_docs else 0
        return max(max_number, root_count)

    def next_thread_number(self, project_id: str) -> int:
        """Allocate the next project-scoped forum thread number atomically."""
        for attempt in range(5):
            counter = ForumCounterDocument.find_one({"project_id": project_id}).run()
            if counter is None:
                try:
                    ForumCounterDocument(
                        project_id=project_id,
                        value=self.thread_number_seed(project_id),
                    ).insert()
                except DuplicateKeyError:
                    time.sleep(0.01 * (attempt + 1))
                    continue

            result = ForumCounterDocument.get_collection().find_one_and_update(
                {"project_id": project_id},
                {"$inc": {"value": 1}},
                return_document=ReturnDocument.AFTER,
            )
            if result is not None:
                return int(result["value"])
            time.sleep(0.01 * (attempt + 1))

        raise RuntimeError("Failed to allocate forum thread number")

    def ensure_root_thread_number(self, post: ForumPostDocument) -> int:
        """Ensure a root thread has a project-scoped display number and return it."""
        if post.number is not None:
            return post.number

        new_number = self.next_thread_number(post.project_id)
        result = ForumPostDocument.get_collection().find_one_and_update(
            {
                "_id": post.id,
                "project_id": post.project_id,
                "parent_id": None,
                "$or": [{"number": {"$exists": False}}, {"number": None}],
            },
            {"$set": {"number": new_number, "system_info.updated_at": now()}},
            return_document=ReturnDocument.AFTER,
        )
        if result is not None:
            post.number = int(result["number"])
            return post.number

        existing = ForumPostDocument.find_one(
            {"_id": post.id, "project_id": post.project_id, "parent_id": None}
        ).run()
        if isinstance(existing, ForumPostDocument) and existing.number is not None:
            post.number = existing.number
            return existing.number
        raise RuntimeError("Failed to persist forum thread number")
