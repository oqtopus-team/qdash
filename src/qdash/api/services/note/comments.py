"""Comment threads attached to scoped qubit/coupling summary notes."""

from __future__ import annotations

from typing import TYPE_CHECKING

from starlette.exceptions import HTTPException

from qdash.api.schemas.success import SuccessResponse
from qdash.api.services.note.scope import (
    MetricNoteScope,
    resolve_metric_note_scope,
    scope_extra,
    scope_fields,
)
from qdash.api.services.note.targets import ensure_target_document, find_target_note
from qdash.common.utils.datetime import now
from qdash.datamodel.note import NoteCommentModel, NoteModel
from qdash.datamodel.user import SystemRole
from qdash.repository.note import MongoNoteRepository, TargetNoteRecord

if TYPE_CHECKING:
    from datetime import datetime

    from qdash.api.services.note.events import NoteEventLog


def _get_or_create_target_note(
    notes: MongoNoteRepository,
    *,
    project_id: str,
    chip_id: str,
    target_type: str,
    target_id: str,
    scope: MetricNoteScope,
) -> TargetNoteRecord:
    target_note = find_target_note(
        project_id=project_id,
        chip_id=chip_id,
        target_type=target_type,
        target_id=target_id,
        scope_key=scope.scope_key,
    )
    if target_note is not None:
        return target_note

    target_note = TargetNoteRecord(
        project_id=project_id,
        chip_id=chip_id,
        target_type=target_type,
        target_id=target_id,
        note=NoteModel(),
        comments=[],
        **scope_fields(scope),
    )
    notes.insert_note(target_note)
    return target_note


def _find_commented_target_note(
    *,
    project_id: str,
    chip_id: str,
    target_type: str,
    target_id: str,
    scope: MetricNoteScope,
) -> TargetNoteRecord:
    target_note = find_target_note(
        project_id=project_id,
        chip_id=chip_id,
        target_type=target_type,
        target_id=target_id,
        scope_key=scope.scope_key,
    )
    if target_note is None:
        raise HTTPException(status_code=404, detail="Target note comment not found")
    return target_note


def _comment_index(target_note: TargetNoteRecord, comment_id: str) -> int:
    for index, comment in enumerate(target_note.comments):
        if comment.comment_id == comment_id:
            return index
    raise HTTPException(status_code=404, detail="Target note comment not found")


def _ensure_can_modify_comment(
    *,
    comment: NoteCommentModel,
    username: str,
    actor_system_role: SystemRole,
) -> None:
    if comment.created_by == username or actor_system_role == SystemRole.ADMIN:
        return
    raise HTTPException(
        status_code=403,
        detail="Only the author or system admin can modify this target note comment",
    )


class TargetNoteComments:
    """Create, edit and delete comments on a scoped target note, logging each change."""

    def __init__(self, events: NoteEventLog, notes: MongoNoteRepository) -> None:
        self._events = events
        self._notes = notes

    def create(
        self,
        *,
        project_id: str,
        chip_id: str,
        target_type: str,
        target_id: str,
        content: str,
        username: str,
        cooldown_id: str | None,
        start_at: datetime | None,
        end_at: datetime | None,
    ) -> NoteCommentModel:
        ensure_target_document(
            project_id=project_id, chip_id=chip_id, target_type=target_type, target_id=target_id
        )
        scope = resolve_metric_note_scope(
            project_id=project_id,
            chip_id=chip_id,
            cooldown_id=cooldown_id,
            start_at=start_at,
            end_at=end_at,
        )
        target_note = _get_or_create_target_note(
            self._notes,
            project_id=project_id,
            chip_id=chip_id,
            target_type=target_type,
            target_id=target_id,
            scope=scope,
        )
        comment = NoteCommentModel(
            content=content,
            created_by=username,
            updated_by=username,
        )
        target_note.comments.append(comment)
        target_note.system_info.update_time()
        self._notes.save_note(target_note)
        self._events.record(
            project_id=project_id,
            chip_id=chip_id,
            scope=target_type,
            target_id=target_id,
            metric_key="",
            action="upsert",
            actor=username,
            content=content,
            extra={"kind": "comment", "comment_id": comment.comment_id, **scope_extra(scope)},
        )
        return comment

    def update(
        self,
        *,
        project_id: str,
        chip_id: str,
        target_type: str,
        target_id: str,
        comment_id: str,
        content: str,
        username: str,
        actor_system_role: SystemRole,
        cooldown_id: str | None,
        start_at: datetime | None,
        end_at: datetime | None,
    ) -> NoteCommentModel:
        scope = resolve_metric_note_scope(
            project_id=project_id,
            chip_id=chip_id,
            cooldown_id=cooldown_id,
            start_at=start_at,
            end_at=end_at,
        )
        target_note = _find_commented_target_note(
            project_id=project_id,
            chip_id=chip_id,
            target_type=target_type,
            target_id=target_id,
            scope=scope,
        )
        index = _comment_index(target_note, comment_id)
        current = target_note.comments[index]
        _ensure_can_modify_comment(
            comment=current,
            username=username,
            actor_system_role=actor_system_role,
        )
        updated = current.model_copy(
            update={
                "content": content,
                "updated_by": username,
                "updated_at": now(),
            }
        )
        target_note.comments[index] = updated
        target_note.system_info.update_time()
        self._notes.save_note(target_note)
        self._events.record(
            project_id=project_id,
            chip_id=chip_id,
            scope=target_type,
            target_id=target_id,
            metric_key="",
            action="upsert",
            actor=username,
            content=content,
            extra={"kind": "comment", "comment_id": comment_id, **scope_extra(scope)},
        )
        return updated

    def delete(
        self,
        *,
        project_id: str,
        chip_id: str,
        target_type: str,
        target_id: str,
        comment_id: str,
        username: str,
        actor_system_role: SystemRole,
        cooldown_id: str | None,
        start_at: datetime | None,
        end_at: datetime | None,
    ) -> SuccessResponse:
        scope = resolve_metric_note_scope(
            project_id=project_id,
            chip_id=chip_id,
            cooldown_id=cooldown_id,
            start_at=start_at,
            end_at=end_at,
        )
        target_note = _find_commented_target_note(
            project_id=project_id,
            chip_id=chip_id,
            target_type=target_type,
            target_id=target_id,
            scope=scope,
        )
        index = _comment_index(target_note, comment_id)
        _ensure_can_modify_comment(
            comment=target_note.comments[index],
            username=username,
            actor_system_role=actor_system_role,
        )
        del target_note.comments[index]
        target_note.system_info.update_time()
        self._notes.save_note(target_note)
        self._events.record(
            project_id=project_id,
            chip_id=chip_id,
            scope=target_type,
            target_id=target_id,
            metric_key="",
            action="delete",
            actor=username,
            content="",
            extra={"kind": "comment", "comment_id": comment_id, **scope_extra(scope)},
        )
        return SuccessResponse(message="Target note comment deleted")
