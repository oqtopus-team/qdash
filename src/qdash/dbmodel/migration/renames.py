"""Versioned migrations that rename tasks and collections in stored history."""

from typing import Any

from pymongo.database import Database

RENAME_CHECK_CHEVRON_MIGRATION_ID = "rename-check-chevron-to-adaptive-v1"
RENAME_CHECK_EF_CHEVRON_MIGRATION_ID = "rename-check-ef-chevron-to-adaptive-v1"
RENAME_AGENT_CANDIDATE_SET_COMMITS_MIGRATION_ID = (
    "rename-agent-campaign-commits-to-candidate-set-v1"
)
AGENT_CAMPAIGN_COMMITS_COLLECTION = "agent_campaign_commits"
AGENT_CANDIDATE_SET_COMMITS_COLLECTION = "agent_candidate_set_commits"

_TASK_NAME_HISTORY_FIELDS: tuple[tuple[str, str], ...] = (
    ("task_result_history", "name"),
    ("parameter_versions", "task_name"),
    ("provenance_activities", "task_name"),
    ("issue_knowledge", "task_name"),
    ("note_event", "extra.task_name"),
    ("agent_candidate_commits", "task_name"),
    ("agent_actions", "task_name"),
)


def migrate_rename_check_chevron(database: Database[Any], dry_run: bool = True) -> dict[str, Any]:
    """Rename historical adaptive CheckChevron references without touching the task catalog."""
    return _migrate_task_name(
        database,
        old_name="CheckChevron",
        new_name="CheckAdaptiveChevron",
        dry_run=dry_run,
    )


def migrate_rename_check_ef_chevron(
    database: Database[Any], dry_run: bool = True
) -> dict[str, Any]:
    """Rename historical adaptive EF-chevron references."""
    return _migrate_task_name(
        database,
        old_name="CheckEFChevron",
        new_name="CheckAdaptiveEFChevron",
        dry_run=dry_run,
    )


def migrate_rename_agent_candidate_set_commits(
    database: Database[Any], dry_run: bool = True
) -> dict[str, Any]:
    """Move audited agent candidate-set commits from the old campaign-named collection."""
    old_name = AGENT_CAMPAIGN_COMMITS_COLLECTION
    new_name = AGENT_CANDIDATE_SET_COMMITS_COLLECTION
    stats: dict[str, Any] = {"matched": 0, "moved": 0, "renamed": False}
    if old_name not in database.list_collection_names():
        return stats
    old = database[old_name]
    new = database[new_name]
    stats["matched"] = old.count_documents({})
    if dry_run:
        return stats
    # The API creates the new collection (with its indexes) at start-up, so an
    # empty target is the common case: drop it and rename, keeping the records
    # and indexes as they are. Only a target that already holds commits is merged.
    if new_name not in database.list_collection_names() or new.count_documents({}) == 0:
        if new_name in database.list_collection_names():
            new.drop()
        old.rename(new_name)
        stats["renamed"] = True
        stats["moved"] = stats["matched"]
        return stats
    for doc in old.find({}):
        if new.find_one({"commit_id": doc.get("commit_id")}, {"_id": 1}) is None:
            new.insert_one(doc)
            stats["moved"] += 1
    old.drop()
    return stats


def _migrate_task_name(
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
