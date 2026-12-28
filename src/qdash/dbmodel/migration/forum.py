"""Migrations for forum thread numbering and status."""

import logging
from typing import Any

from qdash.dbmodel.migration.common import MigrationError

logger = logging.getLogger(__name__)


def migrate_backfill_forum_thread_numbers(dry_run: bool = True) -> dict[str, Any]:
    """Backfill project-scoped forum thread numbers for existing posts.

    Root threads receive stable ``#N`` numbers within each project. Replies share
    their root thread number so API responses can display a single discussion ID.
    Existing numbers are preserved and deleted root threads are included to avoid
    future number reuse.
    """
    from qdash.dbmodel.workspace.forum import ForumCounterDocument, ForumPostDocument

    collection = ForumPostDocument.get_collection()
    counter_collection = ForumCounterDocument.get_collection()
    project_ids = sorted(
        project_id
        for project_id in collection.distinct("project_id", {"parent_id": None})
        if isinstance(project_id, str) and project_id
    )
    stats: dict[str, Any] = {
        "projects_found": len(project_ids),
        "root_threads_missing_number": 0,
        "root_threads_updated": 0,
        "replies_updated": 0,
        "orphan_replies_found": 0,
        "duplicate_root_numbers": {},
        "counters_updated": 0,
        "projects": [],
    }

    for project_id in project_ids:
        roots = list(
            collection.find({"project_id": project_id, "parent_id": None}).sort(
                [("system_info.created_at", 1), ("_id", 1)]
            )
        )
        root_ids = {str(root["_id"]) for root in roots}
        existing_numbers: dict[int, list[str]] = {}
        for root in roots:
            current_number = root.get("number")
            if isinstance(current_number, int) and current_number > 0:
                existing_numbers.setdefault(current_number, []).append(str(root["_id"]))

        duplicate_numbers = {
            str(number): ids for number, ids in existing_numbers.items() if len(ids) > 1
        }
        if duplicate_numbers:
            stats["duplicate_root_numbers"][project_id] = duplicate_numbers
            if not dry_run:
                raise MigrationError(
                    "Duplicate forum root thread numbers already exist for "
                    f"project {project_id}: {duplicate_numbers}"
                )

        used_numbers = set(existing_numbers)
        next_number = 1
        assignments: list[tuple[Any, int]] = []
        root_number_by_id: dict[str, int] = {}
        for root in roots:
            current_number = root.get("number")
            if isinstance(current_number, int) and current_number > 0:
                root_number = current_number
            else:
                while next_number in used_numbers:
                    next_number += 1
                root_number = next_number
                used_numbers.add(root_number)
                assignments.append((root["_id"], root_number))
                next_number += 1
            root_number_by_id[str(root["_id"])] = root_number

        reply_updates = 0
        for root_id, root_number in root_number_by_id.items():
            reply_filter = {
                "project_id": project_id,
                "parent_id": root_id,
                "$or": [
                    {"number": {"$exists": False}},
                    {"number": None},
                    {"number": {"$ne": root_number}},
                ],
            }
            if dry_run:
                reply_updates += collection.count_documents(reply_filter)
            else:
                result = collection.update_many(reply_filter, {"$set": {"number": root_number}})
                reply_updates += result.modified_count

        orphan_reply_filter = {
            "project_id": project_id,
            "parent_id": {"$nin": [None, *root_ids]},
            "is_deleted": False,
        }
        orphan_replies = collection.count_documents(orphan_reply_filter)
        stats["orphan_replies_found"] += orphan_replies

        max_number = max(used_numbers) if used_numbers else 0
        current_counter = counter_collection.find_one({"project_id": project_id})
        current_counter_value = (
            int(current_counter.get("value") or 0) if isinstance(current_counter, dict) else 0
        )
        counter_value = max(max_number, current_counter_value)
        project_info = {
            "project_id": project_id,
            "root_threads": len(roots),
            "root_threads_missing_number": len(assignments),
            "replies_to_update": reply_updates,
            "orphan_replies": orphan_replies,
            "duplicate_root_numbers": duplicate_numbers,
            "max_number": max_number,
            "counter_value": counter_value,
            "action": "blocked_duplicate_numbers"
            if duplicate_numbers
            else ("dry_run" if dry_run else "updated"),
        }
        stats["root_threads_missing_number"] += len(assignments)
        stats["replies_updated"] += reply_updates

        if not dry_run:
            for root_id, root_number in assignments:
                result = collection.update_one({"_id": root_id}, {"$set": {"number": root_number}})
                stats["root_threads_updated"] += result.modified_count
            counter_collection.update_one(
                {"project_id": project_id},
                {"$max": {"value": counter_value}, "$setOnInsert": {"project_id": project_id}},
                upsert=True,
            )
            stats["counters_updated"] += 1

        stats["projects"].append(project_info)

    logger.info("Forum thread number migration: %s", stats)
    return stats


def migrate_forum_status(dry_run: bool = True) -> dict[str, Any]:
    """Migrate forum threads from ``is_closed`` and legacy labels to ``status``.

    The forum workflow now uses a dedicated status field. Existing closed
    threads and threads with a ``resolved`` label become ``status=resolved``.
    Legacy topic labels are collapsed to a small allowed set:
    ``discussion``/``info``/``mtg`` become ``review`` and ``resolved`` is removed.
    The deprecated ``is_closed`` field is unset when executing the migration.
    """
    from qdash.dbmodel.workspace.forum import FORUM_THREAD_STATUSES, ForumPostDocument

    allowed_labels = {"review", "anomaly"}
    label_aliases = {"discussion": "review", "info": "review", "mtg": "review"}
    collection = ForumPostDocument.get_collection()
    docs = list(collection.find({}))
    stats: dict[str, Any] = {
        "posts_found": len(docs),
        "posts_to_update": 0,
        "status_from_is_closed": 0,
        "status_from_resolved_label": 0,
        "status_defaulted_open": 0,
        "labels_changed": 0,
        "is_closed_removed": 0,
    }

    for doc in docs:
        current_status = doc.get("status")
        stored_labels = doc.get("labels")
        labels = stored_labels if isinstance(stored_labels, list) else []
        normalized_labels: list[str] = []
        has_resolved_label = False
        labels_changed = False

        for raw_label in labels:
            if not isinstance(raw_label, str):
                labels_changed = True
                continue
            label = raw_label.strip().lower()
            if label == "resolved":
                has_resolved_label = True
                labels_changed = True
                continue
            label = label_aliases.get(label, label)
            if label not in allowed_labels:
                label = "review"
                labels_changed = True
            if label not in normalized_labels:
                normalized_labels.append(label)
            if label != raw_label:
                labels_changed = True

        if len(normalized_labels) > 1:
            normalized_labels = normalized_labels[:1]
            labels_changed = True

        next_status = current_status if current_status in FORUM_THREAD_STATUSES else None
        if has_resolved_label:
            if next_status != "resolved":
                stats["status_from_resolved_label"] += 1
            next_status = "resolved"
        elif doc.get("is_closed") is True:
            if next_status != "resolved":
                stats["status_from_is_closed"] += 1
            next_status = "resolved"
        elif next_status is None:
            next_status = "open"
            stats["status_defaulted_open"] += 1

        update: dict[str, Any] = {}
        unset: dict[str, str] = {}
        if current_status != next_status:
            update["status"] = next_status
        if labels_changed or labels != normalized_labels:
            update["labels"] = normalized_labels
            stats["labels_changed"] += 1
        if "is_closed" in doc:
            unset["is_closed"] = ""
            stats["is_closed_removed"] += 1

        if update or unset:
            stats["posts_to_update"] += 1
            if not dry_run:
                operation: dict[str, Any] = {}
                if update:
                    operation["$set"] = update
                if unset:
                    operation["$unset"] = unset
                collection.update_one({"_id": doc["_id"]}, operation)

    logger.info("Forum status migration: %s", stats)
    return stats
