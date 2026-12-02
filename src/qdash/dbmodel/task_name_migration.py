"""Migrate task names across collections that store historical references."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pymongo.database import Database

_TASK_NAME_HISTORY_FIELDS: tuple[tuple[str, str], ...] = (
    ("task_result_history", "name"),
    ("parameter_versions", "task_name"),
    ("provenance_activities", "task_name"),
    ("issue_knowledge", "task_name"),
    ("note_event", "extra.task_name"),
    ("agent_candidate_commits", "task_name"),
    ("agent_actions", "task_name"),
)


def migrate_task_name(
    database: Database[Any], *, old_name: str, new_name: str, dry_run: bool
) -> dict[str, Any]:
    """Rename a task in historical records without touching the task catalog."""
    stats: dict[str, Any] = {"collections": {}, "matched": 0, "updated": 0}
    for collection_name, field_name in _TASK_NAME_HISTORY_FIELDS:
        collection = database[collection_name]
        query = {field_name: old_name}
        matched = collection.count_documents(query)
        updated = 0
        if not dry_run and matched:
            result = collection.update_many(
                query,
                {"$set": {field_name: new_name}},
            )
            updated = result.modified_count
        stats["collections"][collection_name] = {
            "field": field_name,
            "matched": matched,
            "updated": updated,
        }
        stats["matched"] += matched
        stats["updated"] += updated
    return stats
