"""Forum writes reach external channels only as plugin hook events."""

from __future__ import annotations

import pytest
from fastapi import BackgroundTasks

from qdash.api.services.forum import ForumService
from qdash.api.services.forum import notifications as forum_notifications
from qdash.config import get_settings
from qdash.datamodel.project import ProjectRole
from qdash.plugin_sdk import (
    ForumPostCreatedEvent,
    ForumReplyCreatedEvent,
    ForumStatusChangedEvent,
    PluginEvent,
)


@pytest.fixture
def emitted(monkeypatch: pytest.MonkeyPatch) -> list[PluginEvent]:
    monkeypatch.setattr(get_settings(), "client_url", "https://example.org/qdash/")
    events: list[PluginEvent] = []

    def record(event: PluginEvent) -> None:
        events.append(event)

    monkeypatch.setattr(forum_notifications, "emit_event", record)
    return events


def _create_root(service: ForumService) -> str:
    root = service.create_post(
        project_id="project-1",
        username="alice",
        category="qubit",
        title="T1 drift",
        content="Root content",
        parent_id=None,
    )
    return root.id


def test_create_root_post_emits_one_post_event(init_db, emitted: list[PluginEvent]) -> None:
    root_id = _create_root(ForumService())

    assert emitted == [
        ForumPostCreatedEvent(
            url=f"https://example.org/qdash/forum/{root_id}?project=project-1",
            project_id="project-1",
            post_id=root_id,
            title="T1 drift",
            content="Root content",
            author="alice",
            category="qubit",
        )
    ]


def test_create_reply_emits_one_reply_event(init_db, emitted: list[PluginEvent]) -> None:
    service = ForumService()
    root_id = _create_root(service)
    emitted.clear()

    reply = service.create_post(
        project_id="project-1",
        username="bob",
        category="qubit",
        title=None,
        content="Reply content",
        parent_id=root_id,
    )

    assert emitted == [
        ForumReplyCreatedEvent(
            url=f"https://example.org/qdash/forum/{root_id}?project=project-1",
            project_id="project-1",
            post_id=reply.id,
            thread_id=root_id,
            title="T1 drift",
            content="Reply content",
            author="bob",
            category="qubit",
        )
    ]


def test_save_ai_reply_emits_a_reply_event_from_qdash(init_db, emitted: list[PluginEvent]) -> None:
    service = ForumService()
    root_id = _create_root(service)
    emitted.clear()

    service.save_ai_reply(project_id="project-1", parent_id=root_id, content="AI reply")

    assert len(emitted) == 1
    event = emitted[0]
    assert isinstance(event, ForumReplyCreatedEvent)
    assert event.thread_id == root_id
    assert event.url == f"https://example.org/qdash/forum/{root_id}?project=project-1"
    assert event.author == "qdash"
    assert event.content == "AI reply"


def test_close_and_reopen_emit_status_events(init_db, emitted: list[PluginEvent]) -> None:
    service = ForumService()
    root_id = _create_root(service)
    emitted.clear()

    service.close_post(
        project_id="project-1", post_id=root_id, username="alice", role=ProjectRole.OWNER
    )
    service.reopen_post(
        project_id="project-1", post_id=root_id, username="alice", role=ProjectRole.OWNER
    )

    assert [(type(e), getattr(e, "status", None)) for e in emitted] == [
        (ForumStatusChangedEvent, "resolved"),
        (ForumStatusChangedEvent, "open"),
    ]


def test_update_post_status_change_is_queued_on_background_tasks(
    init_db, emitted: list[PluginEvent]
) -> None:
    service = ForumService()
    root_id = _create_root(service)
    emitted.clear()

    background_tasks = BackgroundTasks()
    service.update_post(
        project_id="project-1",
        post_id=root_id,
        username="alice",
        category=None,
        title=None,
        content="Root content",
        status="investigating",
        update_status_context=True,
        role=ProjectRole.OWNER,
        background_tasks=background_tasks,
    )

    assert emitted == []
    (task,) = background_tasks.tasks
    assert task.kwargs["event"] == ForumStatusChangedEvent(
        url=f"https://example.org/qdash/forum/{root_id}?project=project-1",
        project_id="project-1",
        post_id=root_id,
        title="T1 drift",
        status="investigating",
        username="alice",
    )


def test_update_post_without_status_change_emits_nothing(
    init_db, emitted: list[PluginEvent]
) -> None:
    service = ForumService()
    root_id = _create_root(service)
    emitted.clear()

    service.update_post(
        project_id="project-1",
        post_id=root_id,
        username="alice",
        category=None,
        title=None,
        content="Edited content",
        status="open",
        update_status_context=True,
        role=ProjectRole.OWNER,
    )

    assert emitted == []
