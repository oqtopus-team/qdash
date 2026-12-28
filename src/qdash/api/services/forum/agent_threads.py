"""Shared rules of the Forum threads QDash writes on an agent's behalf.

QDash opens a thread for an agent intervention and for an agent's product feedback. Both quote
text the agent wrote, so it is backslash-escaped until Markdown renders no links, images, HTML,
headings, or code from it, and shortened before it is escaped so no escape sequence is split.
Both also follow the project's own categories and labels instead of creating any.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from qdash.api.services.forum.taxonomy import ensure_default_categories, ensure_default_labels

if TYPE_CHECKING:
    from collections.abc import Sequence

    from qdash.repository.forum_taxonomy import (
        MongoForumCategoryRepository,
        MongoForumLabelRepository,
    )

# The system author of QDash-generated Forum content; the Forum UI shows it as the bot.
AGENT_THREAD_AUTHOR = "qdash"
# Categories tried after the caller's preferred ones, before the first active one.
FALLBACK_CATEGORIES = ("system", "other")
MAX_TITLE_CHARS = 200
MAX_TEXT_CHARS = 2000
MAX_FIELD_CHARS = 200
# The Forum's limit on a post's Markdown content (ForumPostCreate and ForumPostUpdate).
MAX_CONTENT_CHARS = 8000

# Every character that can start Markdown or GFM syntax: emphasis, code, links, images,
# HTML, headings, lists, tables, entities, and autolinks (``:``, ``.``, and ``@``).
_MARKDOWN_SYNTAX = re.compile(r"([\\`*_{}\[\]()<>#+\-.!|~:@&$=])")


def bounded(value: str, limit: int) -> str:
    """*value* trimmed and, when longer than *limit*, cut with an ellipsis."""
    text = value.strip()
    if len(text) <= limit:
        return text
    return f"{text[: limit - 3].rstrip()}..."


def escape_inline(value: str | None, limit: int = MAX_FIELD_CHARS) -> str:
    """One line of untrusted text, escaped so Markdown renders it literally."""
    text = " ".join((value or "").split())
    return _MARKDOWN_SYNTAX.sub(r"\\\1", bounded(text, limit)) if text else "-"


def escape_block(value: str | None, limit: int = MAX_TEXT_CHARS) -> str:
    """Multi-line untrusted text, escaped line by line, keeping its paragraphs."""
    lines = [" ".join(line.split()) for line in bounded(value or "", limit).splitlines()]
    escaped = [_MARKDOWN_SYNTAX.sub(r"\\\1", line) for line in lines]
    text = "\n".join(escaped).strip()
    # Collapse runs of blank lines; keep single line breaks as hard breaks.
    paragraphs = [p.replace("\n", "  \n") for p in re.split(r"\n\s*\n", text) if p.strip()]
    return "\n\n".join(paragraphs) if paragraphs else "-"


def fit_block(value: str, budget: int) -> str | None:
    """``escape_block`` of the longest prefix of *value* whose rendering fits *budget*.

    The text is cut before it is escaped, so no escape sequence or Markdown is split.
    ``None`` when not even a short prefix fits.
    """
    if len(escape_block(value)) <= budget:
        return escape_block(value)
    low, high, best = 4, min(len(value.strip()), MAX_TEXT_CHARS), None
    while low <= high:
        middle = (low + high) // 2
        rendered = escape_block(value, middle)
        if len(rendered) <= budget:
            best, low = rendered, middle + 1
        else:
            high = middle - 1
    return best


def share_budget(needs: list[int], total: int) -> list[int]:
    """Split *total* between parts fairly; a part needing less than its share frees the rest."""
    shares = [0] * len(needs)
    open_parts = [i for i, need in enumerate(needs) if need > 0]
    left = max(total, 0)
    while open_parts:
        each = left // len(open_parts)
        satisfied = [i for i in open_parts if needs[i] <= each]
        if not satisfied:
            for i in open_parts:
                shares[i] = each
            break
        for i in satisfied:
            shares[i] = needs[i]
            left -= needs[i]
        open_parts = [i for i in open_parts if i not in satisfied]
    return shares


def active_category(
    project_id: str, preferred: Sequence[str], *, categories: MongoForumCategoryRepository
) -> str:
    """An active category of the project: a preferred one, then a fallback, then the first.

    Categories are the project's to edit, so none is created or unarchived here, except the
    defaults of a project that has no category at all, as the Forum itself does.
    """
    ensure_default_categories(project_id)
    active = [
        str(category.key)
        for category in categories.list_ordered(project_id, include_archived=False)
    ]
    for key in [*preferred, *FALLBACK_CATEGORIES]:
        if key in active:
            return key
    if not active:
        raise RuntimeError("The project has no active Forum category")
    return active[0]


def live_labels(
    project_id: str, keys: Sequence[str], *, labels: MongoForumLabelRepository
) -> list[str]:
    """Those of *keys* that are live labels of the project; a deleted one is left off."""
    # Insert-only, so a deleted or renamed default stays as the project left it.
    ensure_default_labels(project_id)
    live = {label.key for label in labels.list_live_by_keys(project_id, list(keys))}
    return [key for key in keys if key in live]
