"""Service layer for unified note CRUD across qubits, couplings, task results."""

from __future__ import annotations

from typing import TYPE_CHECKING

from starlette.exceptions import HTTPException

from qdash.api.schemas.success import SuccessResponse
from qdash.api.services.note.comments import TargetNoteComments
from qdash.api.services.note.events import NoteEventLog
from qdash.api.services.note.scope import (
    apply_scope,
    make_note,
    resolve_metric_note_scope,
    resolve_target_note_scope,
    scope_extra,
    scope_fields,
)
from qdash.api.services.note.summary import chip_notes_summary
from qdash.api.services.note.targets import (
    ensure_target_document,
    find_metric_note,
    find_target_document,
    find_target_note,
)
from qdash.datamodel.note import NoteCommentModel, NoteModel
from qdash.datamodel.user import SystemRole
from qdash.repository.note import MetricNoteRecord, MongoNoteRepository, TargetNoteRecord
from qdash.repository.note_event import MongoNoteEventRepository
from qdash.repository.task_result_history import MongoTaskResultHistoryRepository
from qdash.repository.task_result_record import MongoTaskResultRecordRepository

if TYPE_CHECKING:
    from datetime import datetime

    from qdash.api.schemas.note import ChipNotesSummaryResponse, ListNoteEventsResponse
    from qdash.api.services.notification_service import NotificationService
    from qdash.repository.task_result_history import TaskResultHistoryRecord


class NoteService:
    """Note CRUD across qubit, coupling and task result rows and scoped note rows.

    Every successful upsert/delete also appends a row to ``note_event`` (audit
    log + knowledge feed).
    """

    def __init__(
        self,
        event_repo: MongoNoteEventRepository | None = None,
        notification_service: NotificationService | None = None,
        note_repo: MongoNoteRepository | None = None,
        task_result_repo: MongoTaskResultHistoryRepository | None = None,
        task_result_record_repo: MongoTaskResultRecordRepository | None = None,
    ) -> None:
        self._notes = note_repo or MongoNoteRepository()
        self._task_results = task_result_repo or MongoTaskResultHistoryRepository()
        self._task_result_records = task_result_record_repo or MongoTaskResultRecordRepository()
        self._events = NoteEventLog(event_repo or MongoNoteEventRepository(), notification_service)
        self._comments = TargetNoteComments(self._events, self._notes)

    def _find_task_result(self, *, project_id: str, task_id: str) -> TaskResultHistoryRecord:
        doc = self._task_results.find_by_task_id(project_id=project_id, task_id=task_id)
        if doc is None:
            raise HTTPException(status_code=404, detail="Task result not found")
        return doc

    # ---------- target summary notes ----------

    def upsert_target_note(
        self,
        *,
        project_id: str,
        chip_id: str,
        target_type: str,
        target_id: str,
        content: str,
        username: str,
        cooldown_id: str | None = None,
        start_at: datetime | None = None,
        end_at: datetime | None = None,
    ) -> NoteModel:
        ensure_target_document(
            project_id=project_id, chip_id=chip_id, target_type=target_type, target_id=target_id
        )
        note = make_note(content, username)
        scope = resolve_target_note_scope(
            project_id=project_id,
            chip_id=chip_id,
            cooldown_id=cooldown_id,
            start_at=start_at,
            end_at=end_at,
        )
        if scope.scope_type == "global":
            doc = find_target_document(
                project_id=project_id, chip_id=chip_id, target_type=target_type, target_id=target_id
            )
            if doc is None:
                raise HTTPException(status_code=404, detail=f"{target_type.title()} not found")
            doc.note = note
            doc.system_info.update_time()
            self._notes.save_target(doc)
        else:
            target_note = find_target_note(
                project_id=project_id,
                chip_id=chip_id,
                target_type=target_type,
                target_id=target_id,
                scope_key=scope.scope_key,
            )
            if target_note is None:
                target_note = TargetNoteRecord(
                    project_id=project_id,
                    chip_id=chip_id,
                    target_type=target_type,
                    target_id=target_id,
                    note=note,
                    **scope_fields(scope),
                )
                self._notes.insert_note(target_note)
            else:
                target_note.note = note
                apply_scope(target_note, scope)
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
            extra=scope_extra(scope),
        )
        return note

    def delete_target_note(
        self,
        *,
        project_id: str,
        chip_id: str,
        target_type: str,
        target_id: str,
        username: str,
        cooldown_id: str | None = None,
        start_at: datetime | None = None,
        end_at: datetime | None = None,
    ) -> SuccessResponse:
        scope = resolve_target_note_scope(
            project_id=project_id,
            chip_id=chip_id,
            cooldown_id=cooldown_id,
            start_at=start_at,
            end_at=end_at,
        )
        if scope.scope_type == "global":
            doc = find_target_document(
                project_id=project_id, chip_id=chip_id, target_type=target_type, target_id=target_id
            )
            if doc is None:
                raise HTTPException(status_code=404, detail=f"{target_type.title()} not found")
            doc.note = NoteModel()
            doc.system_info.update_time()
            self._notes.save_target(doc)
        else:
            target_note = find_target_note(
                project_id=project_id,
                chip_id=chip_id,
                target_type=target_type,
                target_id=target_id,
                scope_key=scope.scope_key,
            )
            if target_note is None:
                raise HTTPException(status_code=404, detail=f"{target_type.title()} note not found")
            if target_note.comments:
                target_note.note = NoteModel()
                target_note.system_info.update_time()
                self._notes.save_note(target_note)
            else:
                self._notes.delete_note(target_note)
        self._events.record(
            project_id=project_id,
            chip_id=chip_id,
            scope=target_type,
            target_id=target_id,
            metric_key="",
            action="delete",
            actor=username,
            content="",
            extra=scope_extra(scope),
        )
        return SuccessResponse(message=f"{target_type.title()} note cleared")

    def create_target_note_comment(
        self,
        *,
        project_id: str,
        chip_id: str,
        target_type: str,
        target_id: str,
        content: str,
        username: str,
        cooldown_id: str | None = None,
        start_at: datetime | None = None,
        end_at: datetime | None = None,
    ) -> NoteCommentModel:
        return self._comments.create(
            project_id=project_id,
            chip_id=chip_id,
            target_type=target_type,
            target_id=target_id,
            content=content,
            username=username,
            cooldown_id=cooldown_id,
            start_at=start_at,
            end_at=end_at,
        )

    def update_target_note_comment(
        self,
        *,
        project_id: str,
        chip_id: str,
        target_type: str,
        target_id: str,
        comment_id: str,
        content: str,
        username: str,
        actor_system_role: SystemRole = SystemRole.USER,
        cooldown_id: str | None = None,
        start_at: datetime | None = None,
        end_at: datetime | None = None,
    ) -> NoteCommentModel:
        return self._comments.update(
            project_id=project_id,
            chip_id=chip_id,
            target_type=target_type,
            target_id=target_id,
            comment_id=comment_id,
            content=content,
            username=username,
            actor_system_role=actor_system_role,
            cooldown_id=cooldown_id,
            start_at=start_at,
            end_at=end_at,
        )

    def delete_target_note_comment(
        self,
        *,
        project_id: str,
        chip_id: str,
        target_type: str,
        target_id: str,
        comment_id: str,
        username: str,
        actor_system_role: SystemRole = SystemRole.USER,
        cooldown_id: str | None = None,
        start_at: datetime | None = None,
        end_at: datetime | None = None,
    ) -> SuccessResponse:
        return self._comments.delete(
            project_id=project_id,
            chip_id=chip_id,
            target_type=target_type,
            target_id=target_id,
            comment_id=comment_id,
            username=username,
            actor_system_role=actor_system_role,
            cooldown_id=cooldown_id,
            start_at=start_at,
            end_at=end_at,
        )

    # ---------- metric notes ----------

    def upsert_metric_note(
        self,
        *,
        project_id: str,
        chip_id: str,
        target_type: str,
        target_id: str,
        metric_key: str,
        content: str,
        username: str,
        cooldown_id: str | None = None,
        start_at: datetime | None = None,
        end_at: datetime | None = None,
    ) -> NoteModel:
        ensure_target_document(
            project_id=project_id, chip_id=chip_id, target_type=target_type, target_id=target_id
        )
        note = make_note(content, username)
        scope = resolve_metric_note_scope(
            project_id=project_id,
            chip_id=chip_id,
            cooldown_id=cooldown_id,
            start_at=start_at,
            end_at=end_at,
        )
        metric_note = find_metric_note(
            project_id=project_id,
            chip_id=chip_id,
            target_type=target_type,
            target_id=target_id,
            metric_key=metric_key,
            scope_key=scope.scope_key,
        )
        if metric_note is None:
            metric_note = MetricNoteRecord(
                project_id=project_id,
                chip_id=chip_id,
                target_type=target_type,
                target_id=target_id,
                metric_key=metric_key,
                note=note,
                **scope_fields(scope),
            )
            self._notes.insert_note(metric_note)
        else:
            metric_note.note = note
            apply_scope(metric_note, scope)
            metric_note.system_info.update_time()
            self._notes.save_note(metric_note)
        self._events.record(
            project_id=project_id,
            chip_id=chip_id,
            scope=f"{target_type}_metric",
            target_id=target_id,
            metric_key=metric_key,
            action="upsert",
            actor=username,
            content=content,
            extra=scope_extra(scope),
        )
        return note

    def delete_metric_note(
        self,
        *,
        project_id: str,
        chip_id: str,
        target_type: str,
        target_id: str,
        metric_key: str,
        username: str,
        cooldown_id: str | None = None,
        start_at: datetime | None = None,
        end_at: datetime | None = None,
    ) -> SuccessResponse:
        doc = find_target_document(
            project_id=project_id, chip_id=chip_id, target_type=target_type, target_id=target_id
        )
        if doc is None:
            raise HTTPException(status_code=404, detail="Metric note not found")
        scope = resolve_metric_note_scope(
            project_id=project_id,
            chip_id=chip_id,
            cooldown_id=cooldown_id,
            start_at=start_at,
            end_at=end_at,
        )
        metric_note = find_metric_note(
            project_id=project_id,
            chip_id=chip_id,
            target_type=target_type,
            target_id=target_id,
            metric_key=metric_key,
            scope_key=scope.scope_key,
        )
        if metric_note is None:
            if scope.scope_type != "global" or metric_key not in doc.metric_notes:
                raise HTTPException(status_code=404, detail="Metric note not found")
            del doc.metric_notes[metric_key]
            doc.system_info.update_time()
            self._notes.save_target(doc)
        else:
            self._notes.delete_note(metric_note)
        self._events.record(
            project_id=project_id,
            chip_id=chip_id,
            scope=f"{target_type}_metric",
            target_id=target_id,
            metric_key=metric_key,
            action="delete",
            actor=username,
            content="",
            extra=scope_extra(scope),
        )
        return SuccessResponse(message=f"{target_type.title()} metric note deleted")

    # ---------- task result ----------

    def get_task_note(self, *, project_id: str, task_id: str) -> NoteModel | None:
        doc = self._find_task_result(project_id=project_id, task_id=task_id)
        note = doc.user_note
        # Treat empty content + None timestamp as "no note set yet"
        if not note.content and note.updated_at is None:
            return None
        return note

    def upsert_task_note(
        self,
        *,
        project_id: str,
        task_id: str,
        content: str,
        username: str,
    ) -> NoteModel:
        doc = self._find_task_result(project_id=project_id, task_id=task_id)
        doc.user_note = make_note(content, username)
        self._task_result_records.save(doc)
        self._events.record(
            project_id=project_id,
            chip_id=doc.chip_id,
            scope="task_result",
            target_id=task_id,
            metric_key="",
            action="upsert",
            actor=username,
            content=content,
            extra={"qid": doc.qid or "", "task_name": doc.name},
        )
        return doc.user_note

    def delete_task_note(self, *, project_id: str, task_id: str, username: str) -> SuccessResponse:
        doc = self._find_task_result(project_id=project_id, task_id=task_id)
        doc.user_note = NoteModel()
        self._task_result_records.save(doc)
        self._events.record(
            project_id=project_id,
            chip_id=doc.chip_id,
            scope="task_result",
            target_id=task_id,
            metric_key="",
            action="delete",
            actor=username,
            content="",
            extra={"qid": doc.qid or "", "task_name": doc.name},
        )
        return SuccessResponse(message="Task note cleared")

    # ---------- chip-wide summary and note-event feed ----------

    def chip_notes_summary(
        self,
        *,
        project_id: str,
        chip_id: str,
        cooldown_id: str | None = None,
        start_at: datetime | None = None,
        end_at: datetime | None = None,
    ) -> ChipNotesSummaryResponse:
        return chip_notes_summary(
            project_id=project_id,
            chip_id=chip_id,
            cooldown_id=cooldown_id,
            start_at=start_at,
            end_at=end_at,
        )

    def list_chip_events(
        self,
        *,
        project_id: str,
        chip_id: str,
        skip: int = 0,
        limit: int = 50,
    ) -> ListNoteEventsResponse:
        return self._events.list_chip_events(
            project_id=project_id, chip_id=chip_id, skip=skip, limit=limit
        )

    def list_target_events(
        self,
        *,
        project_id: str,
        scope: str,
        target_id: str,
        skip: int = 0,
        limit: int = 50,
    ) -> ListNoteEventsResponse:
        return self._events.list_target_events(
            project_id=project_id, scope=scope, target_id=target_id, skip=skip, limit=limit
        )

    def search_events(
        self,
        *,
        project_id: str,
        query: str,
        skip: int = 0,
        limit: int = 50,
    ) -> ListNoteEventsResponse:
        return self._events.search_events(
            project_id=project_id, query=query, skip=skip, limit=limit
        )
