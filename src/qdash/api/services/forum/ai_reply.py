"""Conversation context and stored replies for the ``@qdash`` Forum assistant."""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from bson import ObjectId
from starlette.exceptions import HTTPException

from qdash.api.services.forum.numbering import ensure_root_thread_number
from qdash.dbmodel.forum import ForumCategoryDocument, ForumPostDocument

logger = logging.getLogger(__name__)

AI_REPLY_USERNAME = "qdash"


def strip_mention(text: str) -> str:
    """Remove ``@qdash`` mention from text."""
    return re.sub(r"@qdash\b\s*", "", text).strip()


def deduplicate_last_message(
    history: list[dict[str, str]],
    user_message: str,
) -> list[dict[str, str]]:
    """Remove the last history entry if it duplicates *user_message*."""
    if history and history[-1]["role"] == "user" and history[-1]["content"] == user_message:
        return history[:-1]
    return history


def format_ai_response_as_markdown(result: dict[str, Any]) -> str | None:
    """Convert an AI response dict to Markdown via ``blocks_to_markdown``.

    Falls back to a JSON code block when the conversion returns empty.
    Returns ``None`` only if even the fallback fails.
    """
    from qdash.agent.blocks import blocks_to_markdown

    markdown_content = blocks_to_markdown(result)
    if markdown_content:
        return markdown_content

    logger.warning("blocks_to_markdown returned empty, full result=%s", result)
    try:
        raw_json = json.dumps(result, indent=2, ensure_ascii=False)
    except (TypeError, ValueError):
        return None
    return f"```json\n{raw_json}\n```"


def build_ai_reply_context(*, project_id: str, post_id: str) -> dict[str, Any]:
    """Build conversation context for a forum AI reply.

    The result always has ``root_doc``; it is ``None`` when the thread is missing, and
    otherwise ``actual_root_id``, ``conversation_history``, ``title``, and
    ``category_name`` are also set.
    """
    root_doc = ForumPostDocument.find_one(
        {"_id": ObjectId(post_id), "project_id": project_id, "is_deleted": False}
    ).run()

    if root_doc is None:
        return {"root_doc": None}

    actual_root_id = post_id if root_doc.parent_id is None else root_doc.parent_id
    if root_doc.parent_id is not None:
        root_doc = ForumPostDocument.find_one(
            {
                "_id": ObjectId(actual_root_id),
                "project_id": project_id,
                "is_deleted": False,
            }
        ).run()
        if root_doc is None:
            return {"root_doc": None}

    reply_docs = (
        ForumPostDocument.find(
            {"project_id": project_id, "parent_id": actual_root_id, "is_deleted": False}
        )
        .sort("system_info.created_at")
        .to_list()
    )

    category = ForumCategoryDocument.find_one(
        {"project_id": project_id, "key": root_doc.category}
    ).run()
    category_name = category.name if category else root_doc.category
    title = root_doc.title or "Forum thread"

    conversation_history: list[dict[str, str]] = [
        {
            "role": "user",
            "content": (
                f"Forum category: {category_name}\n"
                f"Thread title: {title}\n\n"
                f"{strip_mention(root_doc.content)}"
            ),
        }
    ]

    for reply_doc in reply_docs:
        role = "assistant" if reply_doc.is_ai_reply else "user"
        content = reply_doc.content
        if role == "user":
            content = strip_mention(content)
        conversation_history.append({"role": role, "content": content})

    return {
        "root_doc": root_doc,
        "actual_root_id": actual_root_id,
        "conversation_history": conversation_history,
        "title": title,
        "category_name": category_name,
    }


def insert_ai_reply(*, project_id: str, parent_id: str, content: str) -> ForumPostDocument:
    """Insert an AI-generated reply that inherits the thread's metadata."""
    root_doc = ForumPostDocument.find_one(
        {"_id": ObjectId(parent_id), "project_id": project_id, "is_deleted": False}
    ).run()
    if root_doc is None:
        raise HTTPException(status_code=404, detail="Forum post not found")

    ai_doc = ForumPostDocument(
        project_id=project_id,
        number=ensure_root_thread_number(root_doc),
        category=root_doc.category,
        username=AI_REPLY_USERNAME,
        title=None,
        content=content,
        labels=list(root_doc.labels),
        assignee_username=root_doc.assignee_username,
        status=root_doc.status,
        chip_id=root_doc.chip_id,
        target_type=root_doc.target_type,
        target_id=root_doc.target_id,
        cooldown_id=root_doc.cooldown_id,
        parent_id=parent_id,
        is_ai_reply=True,
    )
    ai_doc.insert()
    return ai_doc
