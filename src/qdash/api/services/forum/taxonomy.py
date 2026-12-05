"""Forum categories and labels: project defaults, keys, and CRUD."""

from __future__ import annotations

import contextlib
import re
import secrets
from typing import Any, cast

from pymongo.errors import DuplicateKeyError
from starlette.exceptions import HTTPException

from qdash.api.schemas.forum import (
    ForumCategoryResponse,
    ForumLabelResponse,
    ListForumCategoriesResponse,
    ListForumLabelsResponse,
)
from qdash.api.schemas.success import SuccessResponse
from qdash.api.services.forum.normalization import dedupe_forum_label_keys
from qdash.common.utils.datetime import now
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.forum import ForumCategoryDocument, ForumLabelDocument, ForumPostDocument
from qdash.dbmodel.odm import SortDirection

DEFAULT_FORUM_CATEGORIES = [
    {
        "key": "qubit",
        "name": "Qubit Health",
        "description": "T1, T2, readout fidelity",
        "color": "success",
        "icon": "activity",
        "sort_order": 10,
    },
    {
        "key": "coupling",
        "name": "Coupling & CR",
        "description": "Cross-resonance and pair behavior",
        "color": "info",
        "icon": "network",
        "sort_order": 20,
    },
    {
        "key": "control",
        "name": "Control Stack",
        "description": "Control devices, wiring, IMPA",
        "color": "warning",
        "icon": "circuit-board",
        "sort_order": 30,
    },
    {
        "key": "system",
        "name": "System & Policy",
        "description": "Fridge, chip, software, calibration rules",
        "color": "primary",
        "icon": "settings",
        "sort_order": 40,
    },
    {
        "key": "other",
        "name": "Other",
        "description": "General project discussions",
        "color": "secondary",
        "icon": "message-square",
        "sort_order": 50,
    },
]

# Created once per project. They are ordinary labels afterwards: users can edit or
# delete them, and a deleted default is never recreated (see ForumLabelDocument.is_deleted).
DEFAULT_FORUM_LABELS = [
    {
        "key": "agent",
        "name": "agent",
        "description": "Calibration agent activity and interventions",
        "color": "#8b5cf6",
    },
    {
        "key": "calibration",
        "name": "calibration",
        "description": "Calibration results, tasks, and parameters",
        "color": "#0ea5e9",
    },
    {
        "key": "hardware",
        "name": "hardware",
        "description": "Chip, wiring, control devices, and fridge",
        "color": "#f97316",
    },
    {
        "key": "software",
        "name": "software",
        "description": "QDash, workflows, and tooling",
        "color": "#22c55e",
    },
    {
        "key": "question",
        "name": "question",
        "description": "Questions for the team",
        "color": "#eab308",
    },
]

DEFAULT_FORUM_LABEL_KEYS = frozenset(item["key"] for item in DEFAULT_FORUM_LABELS)

# Matches labels that are not deleted; rows created before ``is_deleted`` lack the field.
LIVE_LABEL_FILTER: dict[str, Any] = {"is_deleted": {"$ne": True}}

CATEGORY_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
LABEL_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")


def category_to_response(doc: ForumCategoryDocument) -> ForumCategoryResponse:
    """Convert a category document to an API response."""
    return ForumCategoryResponse(
        id=str(doc.id),
        project_id=doc.project_id,
        key=doc.key,
        name=doc.name,
        description=doc.description,
        color=doc.color,
        icon=doc.icon,
        sort_order=doc.sort_order,
        is_archived=doc.is_archived,
    )


def make_category_key(name: str) -> str:
    """Create a stable category key from a display name."""
    key = re.sub(r"[^a-z0-9_-]+", "-", name.strip().lower())
    key = re.sub(r"-+", "-", key).strip("-_")
    if not key:
        raise HTTPException(status_code=422, detail="Category key is required")
    return key[:64]


def ensure_default_categories(project_id: str) -> None:
    """Create the default categories for a project when none exist."""
    if ForumCategoryDocument.find({"project_id": project_id}).count() > 0:
        return

    for item in DEFAULT_FORUM_CATEGORIES:
        try:
            if ForumCategoryDocument.find_one({"project_id": project_id, "key": item["key"]}).run():
                continue
            ForumCategoryDocument(project_id=project_id, **item).insert()
        except DuplicateKeyError:
            continue


def ensure_active_category(project_id: str, category: str) -> None:
    """Raise HTTP 422 unless *category* exists and is active for the project."""
    ensure_default_categories(project_id)
    doc = ForumCategoryDocument.find_one(
        {"project_id": project_id, "key": category, "is_archived": False}
    ).run()
    if doc is None:
        raise HTTPException(status_code=422, detail="Forum category is not active")


def list_categories(*, project_id: str, include_archived: bool) -> ListForumCategoriesResponse:
    """List forum categories for a project."""
    ensure_default_categories(project_id)
    query: dict[str, object] = {"project_id": project_id}
    if not include_archived:
        query["is_archived"] = False

    docs = (
        ForumCategoryDocument.find(query)
        .sort(
            [
                ("sort_order", SortDirection.ASCENDING),
                ("system_info.created_at", SortDirection.ASCENDING),
            ]
        )
        .to_list()
    )
    return ListForumCategoriesResponse(categories=[category_to_response(doc) for doc in docs])


def create_category(
    *,
    project_id: str,
    key: str | None,
    name: str,
    description: str,
    color: str,
    icon: str,
    sort_order: int | None,
) -> ForumCategoryResponse:
    """Create a forum category."""
    ensure_default_categories(project_id)
    category_key = key or make_category_key(name)
    if not CATEGORY_KEY_RE.match(category_key):
        raise HTTPException(status_code=422, detail="Invalid category key")

    if sort_order is None:
        max_docs = cast(
            "list[ForumCategoryDocument]",
            ForumCategoryDocument.find({"project_id": project_id})
            .sort("-sort_order")
            .limit(1)
            .to_list(),
        )
        sort_order = (max_docs[0].sort_order + 10) if max_docs else 10

    doc = ForumCategoryDocument(
        project_id=project_id,
        key=category_key,
        name=name,
        description=description,
        color=color,
        icon=icon,
        sort_order=sort_order,
    )
    try:
        doc.insert()
    except DuplicateKeyError as e:
        raise HTTPException(status_code=409, detail="Forum category already exists") from e
    return category_to_response(doc)


def update_category(
    *,
    project_id: str,
    key: str,
    name: str | None,
    description: str | None,
    color: str | None,
    icon: str | None,
    sort_order: int | None,
    is_archived: bool | None,
) -> ForumCategoryResponse:
    """Update a forum category."""
    ensure_default_categories(project_id)
    doc = ForumCategoryDocument.find_one({"project_id": project_id, "key": key}).run()
    if doc is None:
        raise HTTPException(status_code=404, detail="Forum category not found")

    if name is not None:
        doc.name = name
    if description is not None:
        doc.description = description
    if color is not None:
        doc.color = color
    if icon is not None:
        doc.icon = icon
    if sort_order is not None:
        doc.sort_order = sort_order
    if is_archived is not None:
        doc.is_archived = is_archived
    doc.system_info.update_time()
    doc.save()
    return category_to_response(doc)


def delete_category(*, project_id: str, key: str) -> SuccessResponse:
    """Archive a forum category without breaking existing posts."""
    ensure_default_categories(project_id)
    doc = ForumCategoryDocument.find_one({"project_id": project_id, "key": key}).run()
    if doc is None:
        raise HTTPException(status_code=404, detail="Forum category not found")
    if not doc.is_archived:
        active_count = ForumCategoryDocument.find(
            {"project_id": project_id, "is_archived": False}
        ).count()
        if active_count <= 1:
            raise HTTPException(
                status_code=409, detail="Cannot archive the last active forum category"
            )
    doc.is_archived = True
    doc.system_info.update_time()
    doc.save()
    return SuccessResponse(message="Forum category archived")


def label_to_response(doc: ForumLabelDocument) -> ForumLabelResponse:
    """Convert a label document to an API response."""
    return ForumLabelResponse(
        key=doc.key,
        name=doc.name,
        description=doc.description,
        color=doc.color,
    )


def make_label_key(name: str, existing_keys: set[str]) -> str:
    """Create a stable, project-unique label key from a display name.

    Slugifies the name; when nothing usable remains (e.g. a Japanese-only
    name), falls back to a random ``label-xxxxxx`` key. Either way, a
    collision with *existing_keys* is resolved with a ``-2``, ``-3``, ...
    suffix (or a fresh random key) rather than failing the request.
    """
    base = re.sub(r"[^a-z0-9_-]+", "-", name.strip().lower())
    base = re.sub(r"-+", "-", base).strip("-_")[:32]

    if not base:
        for _ in range(20):
            candidate = f"label-{secrets.token_hex(3)}"
            if candidate not in existing_keys:
                return candidate
        raise HTTPException(status_code=500, detail="Failed to generate a label key")

    if base not in existing_keys:
        return base

    for suffix in range(2, 1000):
        suffix_text = f"-{suffix}"
        candidate = f"{base[: 32 - len(suffix_text)]}{suffix_text}"
        if candidate not in existing_keys and LABEL_KEY_RE.match(candidate):
            return candidate
    raise HTTPException(status_code=500, detail="Failed to generate a unique label key")


def ensure_default_labels(project_id: str) -> None:
    """Insert the default labels whose key has never had a row in the project.

    Each default key gets at most one row per project, enforced by the unique
    project/key index, and this function only ever inserts. A row with the key, live
    or deleted, therefore makes the insert fail with ``DuplicateKeyError`` and keeps
    that row unchanged. Because ``delete_label`` keeps a deleted default as a row
    with ``is_deleted`` set, no seeder, however delayed, can recreate it.

    A default whose name (ignoring case) is already used by a label with another
    key is inserted as a deleted row, so it stays out of the project for good, like
    a deleted default. A request that fails part way leaves the remaining defaults
    to a later request.
    """
    rows = ForumLabelDocument.get_motor_collection().find(
        {"project_id": project_id}, {"key": 1, "name": 1, "is_deleted": 1}
    )
    present_keys: set[str] = set()
    live_names: set[str] = set()
    for row in rows:
        present_keys.add(row["key"])
        if not row.get("is_deleted"):
            live_names.add(str(row.get("name", "")).strip().lower())

    for item in DEFAULT_FORUM_LABELS:
        if item["key"] in present_keys:
            continue
        doc = ForumLabelDocument(
            project_id=project_id,
            is_deleted=item["name"].lower() in live_names,
            **item,
        )
        with contextlib.suppress(DuplicateKeyError):
            doc.insert()


def normalize_forum_labels(project_id: str, labels: list[str] | None) -> list[str]:
    """Normalize user-provided labels and require each to exist for the project."""
    normalized = dedupe_forum_label_keys(labels)
    if not normalized:
        return []

    ensure_default_labels(project_id)
    docs = ForumLabelDocument.find(
        {"project_id": project_id, "key": {"$in": normalized}, **LIVE_LABEL_FILTER}
    ).to_list()
    existing_keys = {doc.key for doc in docs}
    if any(value not in existing_keys for value in normalized):
        raise HTTPException(status_code=422, detail="Unknown forum label")
    return normalized


def defined_label_keys(project_id: str, docs: list[ForumPostDocument]) -> set[str]:
    """Return the stored label keys across docs that have a definition in the project."""
    keys = {key for doc in docs for key in doc.labels}
    if not keys:
        return set()
    return {
        label.key
        for label in ForumLabelDocument.find(
            {"project_id": project_id, "key": {"$in": list(keys)}, **LIVE_LABEL_FILTER}
        ).to_list()
    }


def list_labels(*, project_id: str) -> ListForumLabelsResponse:
    """List forum labels for a project."""
    ensure_default_labels(project_id)
    docs = (
        ForumLabelDocument.find({"project_id": project_id, **LIVE_LABEL_FILTER})
        .sort(
            [
                ("system_info.created_at", SortDirection.ASCENDING),
                ("_id", SortDirection.ASCENDING),
            ]
        )
        .to_list()
    )
    return ListForumLabelsResponse(labels=[label_to_response(doc) for doc in docs])


def create_label(
    *,
    project_id: str,
    name: str,
    description: str,
    color: str,
) -> ForumLabelResponse:
    """Create a forum label; the key is always generated from the name, never from a client."""
    ensure_default_labels(project_id)
    existing = ForumLabelDocument.find({"project_id": project_id}).to_list()
    normalized_name = name.strip().lower()
    if any(not doc.is_deleted and doc.name.strip().lower() == normalized_name for doc in existing):
        raise HTTPException(status_code=409, detail="Forum label already exists")

    doc = ForumLabelDocument(
        project_id=project_id,
        key="",
        name=name,
        description=description,
        color=color.lower(),
    )
    deleted_keys = {row.key for row in existing if row.is_deleted}
    live_keys = {row.key for row in existing if not row.is_deleted}
    preferred_key = make_label_key(name, live_keys)
    if preferred_key in deleted_keys and restore_deleted_label(doc, preferred_key):
        return label_to_response(doc)

    # Deleted rows keep their key taken, so a new row needs a key no row has.
    doc.key = make_label_key(name, live_keys | deleted_keys)
    try:
        doc.insert()
    except DuplicateKeyError as e:
        raise HTTPException(status_code=409, detail="Forum label already exists") from e
    return label_to_response(doc)


def restore_deleted_label(doc: ForumLabelDocument, key: str) -> bool:
    """Turn the deleted row with ``key`` into the label described by ``doc``.

    A user recreating a deleted default by name gets its key back. The single
    conditional update either finds the row still deleted and restores it, or
    changes nothing (another request restored it first) and returns False. No
    thread is changed, so threads tagged with the restored label keep the tag.
    """
    doc.key = key
    doc.system_info = SystemInfoModel()
    result = ForumLabelDocument.get_motor_collection().update_one(
        {"project_id": doc.project_id, "key": key, "is_deleted": True},
        {
            "$set": {
                "name": doc.name,
                "description": doc.description,
                "color": doc.color,
                "is_deleted": False,
                "system_info": {
                    "created_at": doc.system_info.created_at,
                    "updated_at": doc.system_info.updated_at,
                },
            }
        },
    )
    return cast("int", result.modified_count) == 1


def update_label(
    *,
    project_id: str,
    key: str,
    name: str | None,
    description: str | None,
    color: str | None,
) -> ForumLabelResponse:
    """Update a forum label. The label key is immutable."""
    ensure_default_labels(project_id)
    doc = ForumLabelDocument.find_one(
        {"project_id": project_id, "key": key, **LIVE_LABEL_FILTER}
    ).run()
    if doc is None:
        raise HTTPException(status_code=404, detail="Forum label not found")

    if name is not None:
        normalized_name = name.strip().lower()
        others = ForumLabelDocument.find({"project_id": project_id, **LIVE_LABEL_FILTER}).to_list()
        if any(
            other.key != key and other.name.strip().lower() == normalized_name for other in others
        ):
            raise HTTPException(status_code=409, detail="Forum label already exists")
        doc.name = name
    if description is not None:
        doc.description = description
    if color is not None:
        doc.color = color.lower()
    doc.system_info.update_time()
    # A conditional $set instead of save(): replacing the whole row could undo a
    # delete that ran after the read above.
    result = ForumLabelDocument.get_motor_collection().update_one(
        {"_id": doc.id, **LIVE_LABEL_FILTER},
        {
            "$set": {
                "name": doc.name,
                "description": doc.description,
                "color": doc.color,
                "system_info.updated_at": doc.system_info.updated_at,
            }
        },
    )
    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail="Forum label not found")
    return label_to_response(doc)


def delete_label(*, project_id: str, key: str) -> SuccessResponse:
    """Delete a forum label and remove it from every thread that used it."""
    ensure_default_labels(project_id)
    labels = ForumLabelDocument.get_motor_collection()
    label_filter = {"project_id": project_id, "key": key, **LIVE_LABEL_FILTER}
    if key in DEFAULT_FORUM_LABEL_KEYS:
        # Keep the row so its key stays taken and seeding cannot recreate the default.
        result = labels.update_one(
            label_filter,
            {"$set": {"is_deleted": True, "system_info.updated_at": now()}},
        )
        found = result.matched_count == 1
    else:
        found = labels.delete_one(label_filter).deleted_count == 1
    if not found:
        raise HTTPException(status_code=404, detail="Forum label not found")

    ForumPostDocument.get_motor_collection().update_many(
        {"project_id": project_id, "labels": key},
        {"$pull": {"labels": key}},
    )
    return SuccessResponse(message="Forum label deleted")
