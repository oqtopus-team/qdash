"""Providers of the forum, note, and notification services."""

from qdash.api.dependencies.cache import cached_dependency_provider
from qdash.api.services.forum import ForumService
from qdash.api.services.forum.agent_feedback import AgentFeedbackForumService
from qdash.api.services.note import NoteService
from qdash.api.services.notification_service import NotificationService


@cached_dependency_provider
def get_forum_service() -> ForumService:
    """Get the forum service instance."""
    return ForumService(notification_service=get_notification_service())


@cached_dependency_provider
def get_agent_feedback_forum_service() -> AgentFeedbackForumService:
    """Get the service that records agent feedback as forum threads."""
    return AgentFeedbackForumService()


@cached_dependency_provider
def get_note_service() -> NoteService:
    """Get the unified note service instance."""
    return NoteService(notification_service=get_notification_service())


@cached_dependency_provider
def get_notification_service() -> NotificationService:
    """Get the notification service instance."""
    return NotificationService()
