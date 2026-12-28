"""Forum post repository: threads, replies, thread numbers, and reply counts."""

import time
from typing import Any, TypeAlias, cast

from bson import ObjectId
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from qdash.common.utils.datetime import now
from qdash.dbmodel.workspace.forum import (
    FORUM_THREAD_STATUSES,
    AgentFeedbackMetadata,
    ForumCounterDocument,
    ForumPostDocument,
)

__all__ = [
    "FORUM_THREAD_STATUSES",
    "AgentFeedbackRecord",
    "AgentFeedbackThreadExistsError",
    "ForumPostRecord",
    "MongoForumPostRepository",
]

# The stored forum post, and the agent feedback on it, this repository returns and accepts.
# Services name them through these aliases so they depend on the repository's contract, not on
# the persistence model.
ForumPostRecord: TypeAlias = ForumPostDocument
AgentFeedbackRecord: TypeAlias = AgentFeedbackMetadata


class AgentFeedbackThreadExistsError(Exception):
    """Another unresolved thread already collects the reports of the same problem."""


# Tries to add a report to a thread that other reports are being added to at the same time.
_MAX_OCCURRENCE_ATTEMPTS = 50


def _merged(known: list[str], new: list[str], limit: int) -> list[str]:
    """*known* followed by the values of *new* it lacks, up to *limit* in all."""
    return list(dict.fromkeys([*known, *new]))[: max(limit, len(known))]


def _unresolved_threads_query(project_id: str, fingerprint: str) -> dict[str, Any]:
    """The threads that may collect agent reports of *fingerprint*."""
    return {
        "project_id": project_id,
        "parent_id": None,
        "agent_feedback.fingerprint": fingerprint,
        "status": {"$ne": "resolved"},
        "is_deleted": {"$ne": True},
    }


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

    def add_agent_feedback_occurrence(
        self, project_id: str, report: AgentFeedbackMetadata, *, max_values: int
    ) -> ForumPostDocument | None:
        """Count *report* on the unresolved thread of its fingerprint, and return that thread.

        ``None`` when the project has no such thread. The count, the time, and the merged lists,
        each of at most *max_values*, change in one update, which applies only while the thread
        is still unresolved and as it was read; otherwise it is read again. The time never moves
        back when a report arrives late.
        """
        unresolved = _unresolved_threads_query(project_id, report.fingerprint)
        for _ in range(_MAX_OCCURRENCE_ATTEMPTS):
            thread = self._collecting_thread(unresolved, report.fingerprint)
            if thread is None or thread.agent_feedback is None:
                return None
            known = thread.agent_feedback
            merged = {
                f"agent_feedback.{field}": _merged(
                    getattr(known, field), getattr(report, field), max_values
                )
                for field in (
                    "reported_by_usernames",
                    "mcp_versions",
                    "client_names",
                    "related_tools",
                )
            }
            try:
                stored = ForumPostDocument.get_collection().find_one_and_update(
                    {
                        **unresolved,
                        "_id": thread.id,
                        "agent_feedback.occurrence_count": known.occurrence_count,
                    },
                    {
                        "$inc": {"agent_feedback.occurrence_count": 1},
                        "$max": {"agent_feedback.last_reported_at": report.last_reported_at},
                        "$set": {"agent_feedback_key": report.fingerprint, **merged},
                    },
                    return_document=ReturnDocument.AFTER,
                )
            except DuplicateKeyError:
                # A thread from before the key lost the claim to one opened meanwhile.
                continue
            if stored is not None:
                return cast("ForumPostDocument", ForumPostDocument.model_validate(stored))
        raise RuntimeError("Failed to add the report to its agent feedback thread")

    @staticmethod
    def _collecting_thread(
        unresolved: dict[str, Any], fingerprint: str
    ) -> ForumPostDocument | None:
        """The *unresolved* thread holding the key, else the oldest one stored before the key."""
        holder = ForumPostDocument.find_one({**unresolved, "agent_feedback_key": fingerprint}).run()
        if holder is not None:
            return holder
        older = ForumPostDocument.find(unresolved).sort("system_info.created_at").limit(1).to_list()
        return older[0] if older else None

    def insert_agent_feedback_thread(self, post: ForumPostDocument) -> bool:
        """Insert the thread of a new agent report; False when the problem has one by now.

        The unique ``agent_feedback_key`` decides between concurrent first reports.
        """
        if post.agent_feedback is None:
            raise ValueError("The post is not an agent feedback thread")
        post.agent_feedback_key = post.agent_feedback.fingerprint
        try:
            self.insert(post)
        except DuplicateKeyError:
            return False
        return True

    def save(self, post: ForumPostDocument) -> None:
        """Replace a stored post with *post*.

        The agent feedback of a stored thread is left as it is: a report counted since *post*
        was read must not be undone. Its key follows the status in the same update. Raises
        :class:`AgentFeedbackThreadExistsError` when reopening it would leave two unresolved
        threads for one problem.
        """
        if post.agent_feedback is None or post.id is None:
            post.save()
            return
        row = post.to_bson(include_id=False)
        del row["agent_feedback"], row["agent_feedback_key"]
        if post.status == "resolved" or post.is_deleted:
            post.set({**row, "agent_feedback_key": None})
            return
        fingerprint = post.agent_feedback.fingerprint
        unresolved = _unresolved_threads_query(post.project_id, fingerprint)
        stored = ForumPostDocument.get_collection().find_one_and_update(
            {**unresolved, "_id": post.id}, {"$set": row}, return_document=ReturnDocument.AFTER
        )
        if stored is not None:
            # It was unresolved already, so it keeps the key it has, or has none from before.
            current = ForumPostDocument.model_validate(stored)
            for field in ForumPostDocument.model_fields:
                setattr(post, field, getattr(current, field))
            return
        self._give_key_to_older_thread(unresolved, fingerprint)
        try:
            post.set({**row, "agent_feedback_key": fingerprint})
        except DuplicateKeyError as err:
            raise AgentFeedbackThreadExistsError from err

    @staticmethod
    def _give_key_to_older_thread(unresolved: dict[str, Any], fingerprint: str) -> None:
        """Let an *unresolved* thread stored before the key hold it, unless another one does."""
        try:
            ForumPostDocument.get_collection().update_one(
                {**unresolved, "agent_feedback_key": None},
                {"$set": {"agent_feedback_key": fingerprint}},
            )
        except DuplicateKeyError:
            return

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
