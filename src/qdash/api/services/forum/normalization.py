"""Normalization of user-supplied Forum thread fields."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from starlette.exceptions import HTTPException

from qdash.repository.forum import FORUM_THREAD_STATUSES
from qdash.repository.project_membership import MongoProjectMembershipRepository
from qdash.repository.task_result_history import MongoTaskResultHistoryRepository

if TYPE_CHECKING:
    from qdash.api.schemas.forum import ForumThreadStatus
    from qdash.repository.task_result_history import TaskResultHistoryRecord


def normalize_forum_target(
    *,
    chip_id: str | None,
    target_type: str | None,
    target_id: str | None,
) -> tuple[str | None, str | None, str | None]:
    """Return a complete (chip, kind, target) triple, or all ``None`` when any part is unusable."""
    chip = chip_id.strip() if isinstance(chip_id, str) and chip_id.strip() else None
    kind = (
        target_type.strip().lower()
        if isinstance(target_type, str) and target_type.strip()
        else None
    )
    target = target_id.strip() if isinstance(target_id, str) and target_id.strip() else None
    if kind not in {"qubit", "coupling", None}:
        kind = None
    if chip is None or kind is None or target is None:
        return None, None, None
    return chip[:128], kind, target[:128]


def linked_task_result(project_id: str, task_id: str | None) -> TaskResultHistoryRecord | None:
    """The task result a thread is about, when one is named; unknown ids are rejected."""
    value = task_id.strip() if isinstance(task_id, str) and task_id.strip() else None
    if value is None:
        return None
    doc = MongoTaskResultHistoryRepository().find_by_task_id(project_id=project_id, task_id=value)
    if doc is None:
        raise HTTPException(status_code=404, detail=f"Task result {value} not found")
    return doc


def normalize_forum_cooldown(cooldown_id: str | None) -> str | None:
    """Return a trimmed cooldown id, or ``None`` when blank."""
    value = cooldown_id.strip() if isinstance(cooldown_id, str) and cooldown_id.strip() else None
    return value[:128] if value is not None else None


def normalize_forum_assignee(assignee_username: str | None) -> str | None:
    """Return a trimmed assignee username, or ``None`` when blank."""
    value = assignee_username.strip() if isinstance(assignee_username, str) else ""
    return value[:64] if value != "" else None


def ensure_project_assignee(project_id: str, assignee_username: str | None) -> str | None:
    """Return a normalized assignee username or raise when it is not assignable."""
    assignee = normalize_forum_assignee(assignee_username)
    if assignee is None:
        return None
    membership = MongoProjectMembershipRepository().find_one(
        {"project_id": project_id, "username": assignee, "status": "active"}
    )
    if membership is None:
        raise HTTPException(status_code=422, detail="Assignee must be an active project member")
    return assignee


def dedupe_forum_label_keys(labels: list[str] | None) -> list[str]:
    """Strip, lowercase, and dedupe raw label strings while preserving order."""
    normalized: list[str] = []
    seen: set[str] = set()
    for label in labels or []:
        value = label.strip().lower()
        if not value or value in seen:
            continue
        seen.add(value)
        normalized.append(value)
    return normalized


def normalize_forum_status(
    status: str | None, *, default: ForumThreadStatus = "open"
) -> ForumThreadStatus:
    """Return a known thread status, raising HTTP 422 for an unknown one."""
    value = status.strip().lower() if isinstance(status, str) and status.strip() else default
    if value not in FORUM_THREAD_STATUSES:
        raise HTTPException(status_code=422, detail="Unknown forum status")
    return cast("ForumThreadStatus", value)


def forum_thread_accepts_replies(status: str | None) -> bool:
    """Return whether a thread in *status* can take new replies."""
    return (status or "open") != "resolved"
