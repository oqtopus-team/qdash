"""Project Forum: threads, categories and labels, images, and the ``@qdash`` assistant."""

from qdash.api.services.forum.normalization import normalize_forum_target
from qdash.api.services.forum.numbering import next_thread_number
from qdash.api.services.forum.service import ForumService
from qdash.api.services.forum.taxonomy import (
    LIVE_LABEL_FILTER,
    ensure_default_categories,
    ensure_default_labels,
)

__all__ = [
    "LIVE_LABEL_FILTER",
    "ForumService",
    "ensure_default_categories",
    "ensure_default_labels",
    "next_thread_number",
    "normalize_forum_target",
]
