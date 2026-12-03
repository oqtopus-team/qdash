"""Project-scoped Forum thread numbers."""

from __future__ import annotations

import time

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from qdash.common.utils.datetime import now
from qdash.dbmodel.forum import ForumCounterDocument, ForumPostDocument


def thread_number_seed(project_id: str) -> int:
    """Return a safe current counter value for an existing project."""
    root_filter = {"project_id": project_id, "parent_id": None}
    root_count = ForumPostDocument.get_motor_collection().count_documents(root_filter)
    max_docs = list(
        ForumPostDocument.get_motor_collection().aggregate(
            [
                {"$match": {**root_filter, "number": {"$type": "int"}}},
                {"$group": {"_id": None, "max_number": {"$max": "$number"}}},
            ]
        )
    )
    max_number = int(max_docs[0].get("max_number") or 0) if max_docs else 0
    return max(max_number, root_count)


def next_thread_number(project_id: str) -> int:
    """Allocate the next project-scoped forum thread number atomically."""
    for attempt in range(5):
        counter = ForumCounterDocument.find_one({"project_id": project_id}).run()
        if counter is None:
            try:
                ForumCounterDocument(
                    project_id=project_id,
                    value=thread_number_seed(project_id),
                ).insert()
            except DuplicateKeyError:
                time.sleep(0.01 * (attempt + 1))
                continue

        result = ForumCounterDocument.get_motor_collection().find_one_and_update(
            {"project_id": project_id},
            {"$inc": {"value": 1}},
            return_document=ReturnDocument.AFTER,
        )
        if result is not None:
            return int(result["value"])
        time.sleep(0.01 * (attempt + 1))

    raise RuntimeError("Failed to allocate forum thread number")


def ensure_root_thread_number(doc: ForumPostDocument) -> int:
    """Ensure a root thread has a project-scoped display number."""
    if doc.number is not None:
        return doc.number

    new_number = next_thread_number(doc.project_id)
    result = ForumPostDocument.get_motor_collection().find_one_and_update(
        {
            "_id": doc.id,
            "project_id": doc.project_id,
            "parent_id": None,
            "$or": [{"number": {"$exists": False}}, {"number": None}],
        },
        {"$set": {"number": new_number, "system_info.updated_at": now()}},
        return_document=ReturnDocument.AFTER,
    )
    if result is not None:
        doc.number = int(result["number"])
        return doc.number

    existing = ForumPostDocument.find_one(
        {"_id": doc.id, "project_id": doc.project_id, "parent_id": None}
    ).run()
    if isinstance(existing, ForumPostDocument) and existing.number is not None:
        doc.number = existing.number
        return existing.number
    raise RuntimeError("Failed to persist forum thread number")
