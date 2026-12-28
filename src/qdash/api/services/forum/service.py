"""Forum service for QDash API."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

from starlette.exceptions import HTTPException

from qdash.api.lib.errors import ConflictError, PermissionDeniedError
from qdash.api.schemas.forum import (
    ForumCategoryResponse,
    ForumLabelResponse,
    ForumPostResponse,
    ListForumCategoriesResponse,
    ListForumLabelsResponse,
    ListForumPostsResponse,
)
from qdash.api.schemas.success import SuccessResponse
from qdash.api.services.forum import ai_reply, media, taxonomy
from qdash.api.services.forum.agent_threads import AGENT_THREAD_AUTHOR
from qdash.api.services.forum.normalization import (
    dedupe_forum_label_keys,
    ensure_project_assignee,
    forum_thread_accepts_replies,
    linked_task_result,
    normalize_forum_cooldown,
    normalize_forum_status,
    normalize_forum_target,
)
from qdash.api.services.forum.notifications import ForumNotifier
from qdash.api.services.forum.numbering import ensure_root_thread_number, next_thread_number
from qdash.api.services.forum.queries import (
    find_live_post,
    find_live_thread,
    reply_counts,
    search_clauses,
)
from qdash.api.services.forum.responses import post_to_response, task_result_summaries
from qdash.api.services.forum.taxonomy import defined_label_keys, normalize_forum_labels
from qdash.datamodel.project import ProjectRole
from qdash.repository.forum import (
    AgentFeedbackThreadExistsError,
    ForumPostRecord,
    MongoForumPostRepository,
)
from qdash.repository.user import MongoUserRepository

if TYPE_CHECKING:
    from pathlib import Path

    from fastapi import BackgroundTasks

    from qdash.api.services.notification_service import NotificationService


def _user_id_for_username(username: str) -> str | None:
    return MongoUserRepository().user_id_for_username(username)


def _is_feedback_text(doc: ForumPostRecord) -> bool:
    """Whether *doc* is a thread or reply QDash wrote for an agent's report.

    Such a reply is the only one that speaks as QDash and still names a user, its reporter.
    """
    return doc.agent_feedback is not None or (
        doc.parent_id is not None
        and doc.username == AGENT_THREAD_AUTHOR
        and not doc.is_ai_reply
        and doc.user_id is not None
    )


def _is_author(doc: ForumPostRecord, *, user_id: str | None) -> bool:
    """Return whether *user_id* is the author of *doc*."""
    return bool(user_id and doc.user_id == user_id)


class ForumService:
    """Service for project forum CRUD operations.

    Categories and labels live in :mod:`taxonomy`, image storage in :mod:`media`, the
    ``@qdash`` assistant's context in :mod:`ai_reply`, and in-app notifications and plugin
    events in :class:`ForumNotifier`; this class composes them around thread CRUD.
    """

    def __init__(self, notification_service: NotificationService | None = None) -> None:
        """Initialize the service with an optional notification dependency."""
        self._notifier = ForumNotifier(notification_service)
        self._posts = MongoForumPostRepository()

    @staticmethod
    def strip_mention(text: str) -> str:
        """Remove ``@qdash`` mention from text."""
        return ai_reply.strip_mention(text)

    @staticmethod
    def deduplicate_last_message(
        history: list[dict[str, str]],
        user_message: str,
    ) -> list[dict[str, str]]:
        """Remove the last history entry if it duplicates *user_message*."""
        return ai_reply.deduplicate_last_message(history, user_message)

    @staticmethod
    def format_ai_response_as_markdown(result: dict[str, Any]) -> str | None:
        """Convert an AI response dict to Markdown, falling back to a JSON code block."""
        return ai_reply.format_ai_response_as_markdown(result)

    @staticmethod
    def upload_image(data: bytes, content_type: str) -> str:
        """Validate and save an uploaded forum image."""
        return media.upload_image(data, content_type)

    @staticmethod
    def get_image_path(filename: str) -> tuple[Path, str]:
        """Resolve and validate a forum image filename."""
        return media.get_image_path(filename)

    def list_categories(
        self, *, project_id: str, include_archived: bool = False
    ) -> ListForumCategoriesResponse:
        """List forum categories for a project."""
        return taxonomy.list_categories(project_id=project_id, include_archived=include_archived)

    def create_category(
        self,
        *,
        project_id: str,
        key: str | None,
        name: str,
        description: str,
        color: str,
        icon: str,
        sort_order: int | None,
    ) -> ForumCategoryResponse:
        """Create a forum category."""
        return taxonomy.create_category(
            project_id=project_id,
            key=key,
            name=name,
            description=description,
            color=color,
            icon=icon,
            sort_order=sort_order,
        )

    def update_category(
        self,
        *,
        project_id: str,
        key: str,
        name: str | None,
        description: str | None,
        color: str | None,
        icon: str | None,
        sort_order: int | None,
        is_archived: bool | None,
    ) -> ForumCategoryResponse:
        """Update a forum category."""
        return taxonomy.update_category(
            project_id=project_id,
            key=key,
            name=name,
            description=description,
            color=color,
            icon=icon,
            sort_order=sort_order,
            is_archived=is_archived,
        )

    def delete_category(self, *, project_id: str, key: str) -> SuccessResponse:
        """Archive a forum category without breaking existing posts."""
        return taxonomy.delete_category(project_id=project_id, key=key)

    def list_labels(self, *, project_id: str) -> ListForumLabelsResponse:
        """List forum labels for a project."""
        return taxonomy.list_labels(project_id=project_id)

    def create_label(
        self,
        *,
        project_id: str,
        name: str,
        description: str,
        color: str,
    ) -> ForumLabelResponse:
        """Create a forum label; the key is always generated from the name, never from a client."""
        return taxonomy.create_label(
            project_id=project_id, name=name, description=description, color=color
        )

    def update_label(
        self,
        *,
        project_id: str,
        key: str,
        name: str | None,
        description: str | None,
        color: str | None,
    ) -> ForumLabelResponse:
        """Update a forum label. The label key is immutable."""
        return taxonomy.update_label(
            project_id=project_id, key=key, name=name, description=description, color=color
        )

    def delete_label(self, *, project_id: str, key: str) -> SuccessResponse:
        """Delete a forum label and remove it from every thread that used it."""
        return taxonomy.delete_label(project_id=project_id, key=key)

    def list_posts(
        self,
        *,
        project_id: str,
        skip: int = 0,
        limit: int = 50,
        category: str | None = None,
        label: str | None = None,
        chip_id: str | None = None,
        target_type: str | None = None,
        target_id: str | None = None,
        cooldown_id: str | None = None,
        task_id: str | None = None,
        number: int | None = None,
        status: str | None = "open",
        source: Literal["agent_feedback"] | None = None,
        q: str | None = None,
    ) -> ListForumPostsResponse:
        """List root forum threads with reply counts; ``status`` "all" or None lists every status.

        ``source`` "agent_feedback" lists only the threads QDash opened for agents' reports.
        """
        query: dict[str, object] = {
            "project_id": project_id,
            "parent_id": None,
            "is_deleted": False,
        }
        exact_filters = {
            "task_id": task_id,
            "category": category,
            "chip_id": chip_id,
            "target_type": target_type,
            "target_id": target_id,
            "cooldown_id": cooldown_id,
        }
        query.update(
            {
                field: value
                for field, value in exact_filters.items()
                if value is not None and value != ""
            }
        )
        if isinstance(status, str) and status.strip().lower() == "all":
            status = None
        if label is not None and label != "":
            normalized_labels = dedupe_forum_label_keys([label])
            query["labels"] = normalized_labels[0] if normalized_labels else label
        if number is not None:
            query["number"] = number
        if status is not None:
            query["status"] = normalize_forum_status(status.strip().lower())
        if source == "agent_feedback":
            query["agent_feedback"] = {"$ne": None}
        if q is not None and q.strip():
            query["$or"] = search_clauses(q)

        total = self._posts.count(query)
        docs = self._posts.list_newest_first(query, skip=skip, limit=limit)
        summaries = task_result_summaries(project_id, [doc.task_id for doc in docs])
        counts = reply_counts(project_id, [str(doc.id) for doc in docs])
        label_keys = defined_label_keys(project_id, docs)
        return ListForumPostsResponse(
            posts=[
                post_to_response(
                    doc,
                    reply_count=counts.get(str(doc.id), 0),
                    task_result=summaries.get(doc.task_id or ""),
                    label_keys=label_keys,
                )
                for doc in docs
            ],
            total=total,
            skip=skip,
            limit=limit,
        )

    def get_post(self, *, project_id: str, post_id: str) -> ForumPostResponse:
        """Get a forum post by ID."""
        doc = find_live_post(project_id, post_id)
        # A reply goes with its thread, also one written while the thread was being deleted.
        if doc is None or (
            doc.parent_id is not None and find_live_thread(project_id, doc.parent_id) is None
        ):
            raise HTTPException(status_code=404, detail="Forum post not found")

        reply_count = 0
        if doc.parent_id is None:
            reply_count = self._posts.count_live_replies(project_id, post_id)

        task_result = task_result_summaries(project_id, [doc.task_id]).get(doc.task_id or "")
        return post_to_response(doc, reply_count=reply_count, task_result=task_result)

    def get_replies(
        self, *, project_id: str, post_id: str, skip: int = 0, limit: int = 100
    ) -> list[ForumPostResponse]:
        """List replies for a forum thread."""
        if find_live_thread(project_id, post_id) is None:
            return []

        docs = self._posts.list_live_replies(project_id, post_id, skip=skip, limit=limit)
        label_keys = defined_label_keys(project_id, docs)
        return [post_to_response(doc, label_keys=label_keys) for doc in docs]

    def create_post(
        self,
        *,
        project_id: str,
        username: str,
        category: str,
        title: str | None,
        content: str,
        parent_id: str | None,
        content_blocks: list[dict[str, Any]] | None = None,
        labels: list[str] | None = None,
        chip_id: str | None = None,
        target_type: str | None = None,
        target_id: str | None = None,
        cooldown_id: str | None = None,
        task_id: str | None = None,
        assignee_username: str | None = None,
        status: str | None = "open",
        background_tasks: BackgroundTasks | None = None,
    ) -> ForumPostResponse:
        """Create a new forum thread or reply.

        A root thread may be about one task result (``task_id``); its chip and
        target are then taken from that result unless given explicitly, and
        replies inherit the link.
        """
        if parent_id is None and (title is None or title == ""):
            raise HTTPException(status_code=422, detail="Title is required for forum threads")

        root_doc = None
        if parent_id is not None:
            root_doc = find_live_post(project_id, parent_id)
            if root_doc is None:
                raise HTTPException(status_code=404, detail="Parent forum thread not found")
            if root_doc.parent_id is not None:
                raise HTTPException(status_code=422, detail="Replies must target a root thread")
            if not forum_thread_accepts_replies(root_doc.status):
                raise HTTPException(status_code=409, detail="Forum thread is closed")
            category = root_doc.category
        else:
            taxonomy.ensure_active_category(project_id, category)

        if root_doc is not None:
            doc = ForumPostRecord(
                project_id=project_id,
                number=ensure_root_thread_number(root_doc),
                category=category,
                user_id=_user_id_for_username(username),
                username=username,
                title=None,
                content=content,
                content_blocks=content_blocks or [],
                labels=list(root_doc.labels),
                status=normalize_forum_status(root_doc.status),
                chip_id=root_doc.chip_id,
                target_type=root_doc.target_type,
                target_id=root_doc.target_id,
                cooldown_id=root_doc.cooldown_id,
                task_id=root_doc.task_id,
                assignee_username=root_doc.assignee_username,
                parent_id=parent_id,
            )
        else:
            linked_task = linked_task_result(project_id, task_id)
            if linked_task is not None and (
                chip_id is None or chip_id == "" or target_id is None or target_id == ""
            ):
                chip_id = linked_task.chip_id
                target_id = linked_task.qid or None
                target_type = "coupling" if "-" in (linked_task.qid or "") else "qubit"
            normalized_chip_id, normalized_target_type, normalized_target_id = (
                normalize_forum_target(
                    chip_id=chip_id, target_type=target_type, target_id=target_id
                )
            )
            doc = ForumPostRecord(
                project_id=project_id,
                number=next_thread_number(project_id),
                category=category,
                user_id=_user_id_for_username(username),
                username=username,
                title=title,
                content=content,
                content_blocks=content_blocks or [],
                labels=normalize_forum_labels(project_id, labels),
                status=normalize_forum_status(status),
                chip_id=normalized_chip_id,
                target_type=normalized_target_type,
                target_id=normalized_target_id,
                cooldown_id=normalize_forum_cooldown(cooldown_id),
                task_id=linked_task.task_id if linked_task is not None else None,
                assignee_username=ensure_project_assignee(project_id, assignee_username),
                parent_id=None,
            )
        self._posts.insert(doc)

        self._notifier.post_created(
            doc=doc,
            root_doc=root_doc,
            actor_username=username,
            background_tasks=background_tasks,
        )

        return post_to_response(
            doc,
            task_result=task_result_summaries(project_id, [doc.task_id]).get(doc.task_id or ""),
        )

    def build_ai_reply_context(self, *, project_id: str, post_id: str) -> dict[str, Any]:
        """Build conversation context for a forum AI reply."""
        return ai_reply.build_ai_reply_context(project_id=project_id, post_id=post_id)

    def save_ai_reply(
        self,
        *,
        project_id: str,
        parent_id: str,
        content: str,
    ) -> ForumPostResponse:
        """Save an AI-generated forum reply."""
        ai_doc = ai_reply.insert_ai_reply(
            project_id=project_id, parent_id=parent_id, content=content
        )

        self._notifier.ai_reply_saved(doc=ai_doc)

        return post_to_response(ai_doc)

    def update_post(
        self,
        *,
        project_id: str,
        post_id: str,
        username: str,
        category: str | None,
        title: str | None,
        content: str,
        content_blocks: list[dict[str, Any]] | None = None,
        labels: list[str] | None = None,
        chip_id: str | None = None,
        target_type: str | None = None,
        target_id: str | None = None,
        cooldown_id: str | None = None,
        assignee_username: str | None = None,
        status: str | None = None,
        update_cooldown_context: bool = False,
        update_target_context: bool = False,
        update_assignee_context: bool = False,
        update_status_context: bool = False,
        role: ProjectRole | None = None,
        background_tasks: BackgroundTasks | None = None,
    ) -> ForumPostResponse:
        """Update a forum post."""
        doc = find_live_post(project_id, post_id)
        if doc is None:
            raise HTTPException(status_code=404, detail="Forum post not found")
        user_id = _user_id_for_username(username)
        can_edit_content = _is_author(doc, user_id=user_id) or role == ProjectRole.OWNER
        can_edit_metadata = doc.parent_id is None and role == ProjectRole.EDITOR
        content_blocks_changed = content_blocks is not None and content_blocks != doc.content_blocks
        content_changed = content != doc.content
        if not can_edit_content and not (
            can_edit_metadata and not content_changed and not content_blocks_changed
        ):
            raise HTTPException(
                status_code=403,
                detail=(
                    "Only the author or project owner can edit post content; "
                    "project editors can edit thread metadata"
                ),
            )
        if _is_feedback_text(doc) and (
            content_changed or content_blocks_changed or (title is not None and title != doc.title)
        ):
            # It speaks as QDash, and its text was redacted and freed of mentions.
            raise PermissionDeniedError(
                "The text of an agent feedback thread cannot be edited; reply to it, or delete it"
            )

        status_changed = False
        if doc.parent_id is None:
            if title is not None:
                doc.title = title
            if category is not None and category != doc.category:
                taxonomy.ensure_active_category(project_id, category)
                doc.category = category
            if labels is not None:
                doc.labels = normalize_forum_labels(project_id, labels)
            if update_target_context:
                doc.chip_id, doc.target_type, doc.target_id = normalize_forum_target(
                    chip_id=chip_id if chip_id is not None else doc.chip_id,
                    target_type=target_type if target_type is not None else doc.target_type,
                    target_id=target_id if target_id is not None else doc.target_id,
                )
            if update_cooldown_context:
                doc.cooldown_id = normalize_forum_cooldown(cooldown_id)
            if update_assignee_context:
                doc.assignee_username = ensure_project_assignee(project_id, assignee_username)
            if update_status_context:
                new_status = normalize_forum_status(status)
                status_changed = new_status != normalize_forum_status(doc.status)
                doc.status = new_status

        doc.content = content
        # None means the caller omitted the field: keep existing rich content.
        # An explicit [] clears it (e.g. a plain-Markdown edit).
        if content_blocks is not None:
            doc.content_blocks = content_blocks
        doc.system_info.update_time()
        self._save(doc)

        self._notifier.post_updated(doc=doc, actor_username=username)
        if status_changed:
            self._notifier.status_changed(
                doc=doc, actor_username=username, background_tasks=background_tasks
            )

        return post_to_response(doc)

    def _save(self, doc: ForumPostRecord) -> None:
        """Store *doc*; refuse a second unresolved thread for the same agent feedback."""
        try:
            self._posts.save(doc)
        except AgentFeedbackThreadExistsError as err:
            raise ConflictError(
                "Another unresolved thread already collects the reports of this problem; "
                "resolve or delete it first"
            ) from err

    def delete_post(
        self,
        *,
        project_id: str,
        post_id: str,
        username: str,
        role: ProjectRole | None,
    ) -> SuccessResponse:
        """Delete a forum post."""
        doc = find_live_post(project_id, post_id)
        if doc is None:
            raise HTTPException(status_code=404, detail="Forum post not found")
        user_id = _user_id_for_username(username)
        if not _is_author(doc, user_id=user_id) and role != ProjectRole.OWNER:
            raise HTTPException(
                status_code=403, detail="Only the author or project owner can delete this post"
            )

        doc.is_deleted = True
        doc.system_info.update_time()
        self._save(doc)
        if doc.parent_id is None:
            self._posts.archive_live_replies(project_id, post_id)
        return SuccessResponse(message="Forum post archived")

    def close_post(
        self,
        *,
        project_id: str,
        post_id: str,
        username: str,
        role: ProjectRole | None,
        background_tasks: BackgroundTasks | None = None,
    ) -> SuccessResponse:
        """Close a forum thread."""
        self._set_thread_status(
            project_id=project_id,
            post_id=post_id,
            username=username,
            role=role,
            status="resolved",
            action="close",
            background_tasks=background_tasks,
        )
        return SuccessResponse(message="Forum thread resolved")

    def reopen_post(
        self,
        *,
        project_id: str,
        post_id: str,
        username: str,
        role: ProjectRole | None,
        background_tasks: BackgroundTasks | None = None,
    ) -> SuccessResponse:
        """Reopen a forum thread."""
        self._set_thread_status(
            project_id=project_id,
            post_id=post_id,
            username=username,
            role=role,
            status="open",
            action="reopen",
            background_tasks=background_tasks,
        )
        return SuccessResponse(message="Forum thread reopened")

    def _set_thread_status(
        self,
        *,
        project_id: str,
        post_id: str,
        username: str,
        role: ProjectRole | None,
        status: str,
        action: str,
        background_tasks: BackgroundTasks | None,
    ) -> None:
        """Set a root thread's status as its author or the project owner, then notify plugin hooks."""
        doc = find_live_thread(project_id, post_id)
        if doc is None:
            raise HTTPException(status_code=404, detail="Forum thread not found")
        user_id = _user_id_for_username(username)
        if not _is_author(doc, user_id=user_id) and role != ProjectRole.OWNER:
            raise HTTPException(
                status_code=403,
                detail=f"Only the author or project owner can {action} this thread",
            )

        doc.status = status
        doc.system_info.update_time()
        self._save(doc)
        self._notifier.status_changed(
            doc=doc, actor_username=username, background_tasks=background_tasks
        )
