"""The ``note_event`` log: every note write is appended here and mentions are notified."""

from __future__ import annotations

from typing import TYPE_CHECKING

from qdash.api.schemas.note import ListNoteEventsResponse, NoteEventResponse

if TYPE_CHECKING:
    from qdash.api.services.notification_service import NotificationService
    from qdash.dbmodel.note_event import NoteEventDocument
    from qdash.repository.note_event import MongoNoteEventRepository


def _note_target_url(*, scope: str, chip_id: str, target_id: str) -> str:
    if scope == "task_result":
        return f"/task-results/{target_id}"
    return f"/chip?chip_id={chip_id}"


def _event_to_response(doc: NoteEventDocument) -> NoteEventResponse:
    return NoteEventResponse(
        project_id=doc.project_id,
        chip_id=doc.chip_id,
        scope=doc.scope,
        target_id=doc.target_id,
        metric_key=doc.metric_key,
        action=doc.action,
        actor_user_id=doc.actor_user_id,
        actor=doc.actor,
        content=doc.content,
        extra=doc.extra,
        created_at=doc.created_at,
    )


class NoteEventLog:
    """Audit log and knowledge feed shared by every note writer."""

    def __init__(
        self,
        repo: MongoNoteEventRepository,
        notifications: NotificationService | None,
    ) -> None:
        self._repo = repo
        self._notifications = notifications

    def record(
        self,
        *,
        project_id: str,
        chip_id: str,
        scope: str,
        target_id: str,
        metric_key: str,
        action: str,
        actor: str,
        content: str,
        extra: dict[str, str] | None = None,
    ) -> NoteEventDocument:
        event = self._repo.append(
            project_id=project_id,
            chip_id=chip_id,
            scope=scope,
            target_id=target_id,
            metric_key=metric_key,
            action=action,
            actor=actor,
            content=content,
            extra=extra or {},
        )
        if action == "upsert":
            self._notify_mentions(
                event_id=str(event.id),
                project_id=project_id,
                chip_id=chip_id,
                scope=scope,
                target_id=target_id,
                actor=actor,
                content=content,
            )
        return event

    def _notify_mentions(
        self,
        *,
        event_id: str,
        project_id: str,
        chip_id: str,
        scope: str,
        target_id: str,
        actor: str,
        content: str,
    ) -> None:
        if not self._notifications or not content:
            return
        label = scope.replace("_", " ")
        self._notifications.notify_note_mentions(
            project_id=project_id,
            note_event_id=event_id,
            actor_username=actor,
            content=content,
            target_url=_note_target_url(scope=scope, chip_id=chip_id, target_id=target_id),
            title=f"{actor} mentioned you in a {label} note",
        )

    def list_chip_events(
        self, *, project_id: str, chip_id: str, skip: int, limit: int
    ) -> ListNoteEventsResponse:
        docs = self._repo.list_by_chip(
            project_id=project_id, chip_id=chip_id, skip=skip, limit=limit
        )
        return ListNoteEventsResponse(events=[_event_to_response(d) for d in docs])

    def list_target_events(
        self, *, project_id: str, scope: str, target_id: str, skip: int, limit: int
    ) -> ListNoteEventsResponse:
        docs = self._repo.list_by_target(
            project_id=project_id,
            scope=scope,
            target_id=target_id,
            skip=skip,
            limit=limit,
        )
        return ListNoteEventsResponse(events=[_event_to_response(d) for d in docs])

    def search_events(
        self, *, project_id: str, query: str, skip: int, limit: int
    ) -> ListNoteEventsResponse:
        docs = self._repo.search(project_id=project_id, query=query, skip=skip, limit=limit)
        return ListNoteEventsResponse(events=[_event_to_response(d) for d in docs])
