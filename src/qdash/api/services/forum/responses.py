"""Assembly of Forum post API responses."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from qdash.api.schemas.forum import (
    AgentFeedbackSummary,
    ForumPostResponse,
    ForumTaskResultSummary,
)
from qdash.api.services.forum.agent_threads import AGENT_THREAD_AUTHOR
from qdash.api.services.forum.normalization import normalize_forum_status
from qdash.api.services.forum.taxonomy import defined_label_keys
from qdash.repository.task_result_history import MongoTaskResultHistoryRepository
from qdash.repository.user import MongoUserRepository

if TYPE_CHECKING:
    from qdash.repository.forum import AgentFeedbackRecord, ForumPostRecord


def task_result_summaries(
    project_id: str, task_ids: list[str | None]
) -> dict[str, ForumTaskResultSummary]:
    """Summaries of the task results the given threads are about, in one query."""
    wanted = sorted({task_id for task_id in task_ids if task_id is not None and task_id != ""})
    if not wanted:
        return {}
    docs = MongoTaskResultHistoryRepository().find(
        {"project_id": project_id, "task_id": {"$in": wanted}}
    )
    return {
        doc.task_id: ForumTaskResultSummary(
            task_id=doc.task_id,
            task_name=doc.name,
            qid=doc.qid or "",
            chip_id=doc.chip_id,
            status=doc.status,
            end_at=doc.end_at,
            figure_path=list(doc.figure_path or []),
            json_figure_path=list(doc.json_figure_path or []),
        )
        for doc in docs
    }


def as_utc(value: datetime) -> datetime:
    """*value* with its offset: MongoDB returns naive UTC, which a browser reads as local time."""
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def agent_feedback_summary(feedback: AgentFeedbackRecord | None) -> AgentFeedbackSummary | None:
    """The part of a thread's agent feedback the API returns; reporters stay out of it."""
    if feedback is None:
        return None
    return AgentFeedbackSummary(
        category=feedback.category,
        fingerprint=feedback.fingerprint,
        occurrence_count=feedback.occurrence_count,
        first_reported_at=as_utc(feedback.first_reported_at),
        last_reported_at=as_utc(feedback.last_reported_at),
        related_tools=list(feedback.related_tools),
        mcp_versions=list(feedback.mcp_versions),
        client_names=list(feedback.client_names),
        linked_issue_url=feedback.linked_issue_url,
        resolved_in_version=feedback.resolved_in_version,
    )


def post_to_response(
    doc: ForumPostRecord,
    reply_count: int = 0,
    task_result: ForumTaskResultSummary | None = None,
    label_keys: set[str] | None = None,
) -> ForumPostResponse:
    """Convert a document to an API response, omitting label keys that have no definition.

    *label_keys* is the set of defined keys when the caller already looked them up for a
    batch of posts; otherwise this post's keys are looked up.
    """
    # A system-authored thread keeps its reporter's user_id, but shows no user's avatar.
    user_id = "" if doc.username == AGENT_THREAD_AUTHOR else (doc.user_id or "")
    user = MongoUserRepository().find_one({"user_id": user_id}) if user_id != "" else None
    labels = list(doc.labels)
    if labels:
        defined = (
            label_keys if label_keys is not None else defined_label_keys(doc.project_id, [doc])
        )
        labels = [key for key in labels if key in defined]
    return ForumPostResponse(
        id=str(doc.id),
        project_id=doc.project_id,
        number=doc.number,
        category=doc.category,
        user_id=doc.user_id,
        username=doc.username,
        avatar_key=user.avatar_key if user else None,
        title=doc.title,
        content=doc.content,
        content_blocks=list(doc.content_blocks),
        parent_id=doc.parent_id,
        labels=labels,
        assignee_username=doc.assignee_username,
        chip_id=doc.chip_id,
        target_type=doc.target_type,
        target_id=doc.target_id,
        cooldown_id=doc.cooldown_id,
        task_id=doc.task_id,
        task_result=task_result,
        reply_count=reply_count,
        status=normalize_forum_status(doc.status),
        is_deleted=doc.is_deleted,
        is_ai_reply=doc.is_ai_reply,
        agent_feedback=agent_feedback_summary(doc.agent_feedback),
        created_at=doc.system_info.created_at,
        updated_at=doc.system_info.updated_at,
    )
