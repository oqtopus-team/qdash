"""Versioned migrations that rename tasks and collections in stored history."""

from datetime import UTC, datetime
from typing import Any, TypeAlias

from pymongo.collection import Collection
from pymongo.database import Database
from pymongo.errors import OperationFailure

from qdash.dbmodel.migration.common import MigrationError

RENAME_CHECK_CHEVRON_MIGRATION_ID = "rename-check-chevron-to-adaptive-v1"
RENAME_CHECK_EF_CHEVRON_MIGRATION_ID = "rename-check-ef-chevron-to-adaptive-v1"
RENAME_AGENT_CANDIDATE_SET_COMMITS_MIGRATION_ID = (
    "rename-agent-campaign-commits-to-candidate-set-v1"
)
RENAME_CALIBRATION_RUN_COLLECTIONS_MIGRATION_ID = "rename-calibration-run-collections-v1"
RENAME_AGENT_CHAT_COLLECTIONS_MIGRATION_ID = "rename-agent-chat-collections-v1"
AGENT_CAMPAIGN_COMMITS_COLLECTION = "agent_campaign_commits"
AGENT_CANDIDATE_SET_COMMITS_COLLECTION = "agent_candidate_set_commits"

# Old name, new name, and the fields each unique index of the collection covers.
_CollectionRename: TypeAlias = tuple[str, str, tuple[tuple[str, ...], ...]]
_CALIBRATION_RUN_COLLECTIONS: tuple[_CollectionRename, ...] = (
    (
        "calibration_pipeline_runs",
        "calibration_runs",
        (("run_id",), ("project_id", "idempotency_scope")),
    ),
    (
        "calibration_pipeline_plans",
        "calibration_plans",
        (("plan_id",), ("project_id", "creation_scope")),
    ),
    ("pipeline_launches", "run_launches", (("project_id", "flow_run_id"),)),
)
_AGENT_CHAT_COLLECTIONS: tuple[_CollectionRename, ...] = (
    ("copilot_chat_session", "agent_chat_session", (("username", "session_id"),)),
    ("copilot_chat_turn", "agent_chat_turn", (("username", "session_id", "request_id"),)),
    # Both are keyed by the owner and store in ``_id``.
    ("copilot_store_teardown", "agent_chat_store_teardown", ()),
    ("copilot_store_generation", "agent_chat_store_generation", ()),
)
_AGENT_CHAT_TURN_COLLECTION = "agent_chat_turn"
_OLD_AGENT_CHAT_TURN_INDEX = "copilot_chat_turn_unique_idx"
_AGENT_CHAT_TURN_INDEX = "agent_chat_turn_unique_idx"
# Conflicting records an error names; the count is always complete.
_CONFLICT_SAMPLE_LIMIT = 5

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


def migrate_rename_calibration_run_collections(
    database: Database[Any], dry_run: bool = True
) -> dict[str, Any]:
    """Move runs, stored plans, and launch origins out of their pipeline-named collections.

    A collection is renamed in one step, with its records and indexes. When the new collection
    already holds records, the old ones it lacks are added, and the old collection is dropped
    once every record of it is found in the new one. A record that differs from the one the new
    collection holds under the same unique key is a conflict: a run is the authority for
    retrying its launch, so neither copy is chosen.

    Raises:
        MigrationError: A conflict exists, or another process wrote to a new collection while
            the migration ran. The old collection it concerns is kept. A conflict that exists
            from the start is found before anything changes.
    """
    return _rename_collections(database, _CALIBRATION_RUN_COLLECTIONS, dry_run=dry_run)


def migrate_rename_agent_chat_collections(
    database: Database[Any], dry_run: bool = True
) -> dict[str, Any]:
    """Move agent chats, their turns, and their store records out of the Copilot-named collections.

    Collections are renamed or merged as in ``migrate_rename_calibration_run_collections``. A
    rename keeps index names, and MongoDB refuses to create an index whose fields are already
    indexed under another name, so the unique index of the turns is replaced by one with the
    name the document model declares.

    Raises:
        MigrationError: A conflict exists, or another process wrote to a new collection while
            the migration ran. The old collection it concerns is kept. A conflict that exists
            from the start is found before anything changes.
    """
    stats = _rename_collections(database, _AGENT_CHAT_COLLECTIONS, dry_run=dry_run)
    # Checked on every run, so one that stopped after the rename is finished by the next.
    stats["index_replaced"] = not dry_run and _replace_index_name(
        database, _AGENT_CHAT_TURN_COLLECTION, _OLD_AGENT_CHAT_TURN_INDEX, _AGENT_CHAT_TURN_INDEX
    )
    return stats


def _replace_index_name(
    database: Database[Any], collection_name: str, old_name: str, new_name: str
) -> bool:
    """Recreate a unique index under another name; False when the old name is not in use."""
    if collection_name not in database.list_collection_names():
        return False
    collection = database[collection_name]
    index = collection.index_information().get(old_name)
    if index is None:
        return False
    # MongoDB cannot hold both names at once, nor rename an index.
    collection.drop_index(old_name)
    collection.create_index(index["key"], unique=True, name=new_name)
    return True


def _rename_collections(
    database: Database[Any], collections: tuple[_CollectionRename, ...], *, dry_run: bool
) -> dict[str, Any]:
    """Rename or merge each old collection, after checking all of them for conflicts."""
    stats: dict[str, Any] = {"collections": {}, "matched": 0, "moved": 0}
    renames: set[str] = set()
    conflicts: list[str] = []
    for old_name, new_name, unique_keys in collections:
        old, new = database[old_name], database[new_name]
        conflicting: list[Any] = []
        if _is_empty(new):
            renames.add(old_name)
        else:
            _, conflicting = _compare_records(old, new, unique_keys)
        conflicts += [f"{old_name}/{record_id}" for record_id in conflicting]
        matched = old.count_documents({})
        stats["collections"][old_name] = {
            "renamed_to": new_name,
            "matched": matched,
            "moved": 0,
            "renamed": False,
            "conflicts": len(conflicting),
        }
        stats["matched"] += matched
    if dry_run:
        return stats
    if conflicts:
        sample = ", ".join(conflicts[:_CONFLICT_SAMPLE_LIMIT])
        raise MigrationError(
            f"{len(conflicts)} record(s) differ between an old collection and its renamed one: "
            f"{sample}. Nothing was changed; keep one copy of each record and start QDash again."
        )
    for old_name, new_name, unique_keys in collections:
        if old_name not in database.list_collection_names():
            continue
        entry = stats["collections"][old_name]
        if old_name in renames:
            _rename_to_empty(database, old_name, new_name)
            entry["renamed"] = True
            entry["moved"] = entry["matched"]
        else:
            entry["moved"] = _merge_and_drop(database[old_name], database[new_name], unique_keys)
        stats["moved"] += entry["moved"]
    return stats


def _is_empty(collection: Collection[Any]) -> bool:
    return collection.find_one({}, {"_id": 1}) is None


def _rename_to_empty(database: Database[Any], old_name: str, new_name: str) -> None:
    """Rename a collection to a name that is free, or taken by a collection without records.

    An API or worker may have created the new collection, empty but for its indexes. The rename
    itself never replaces a collection, so one created meanwhile fails it.
    """
    changed = (
        f"Another process wrote to {new_name} while {old_name} was being renamed to it. "
        f"{old_name} was kept; stop every other QDash process and start QDash again."
    )
    if new_name in database.list_collection_names():
        if not _is_empty(database[new_name]):
            raise MigrationError(changed)
        database[new_name].drop()
    try:
        database[old_name].rename(new_name)
    except OperationFailure as exc:
        if new_name in database.list_collection_names():
            raise MigrationError(changed) from exc
        raise


def _merge_and_drop(
    old: Collection[Any], new: Collection[Any], unique_keys: tuple[tuple[str, ...], ...]
) -> int:
    """Add the old records ``new`` lacks, then drop ``old`` once ``new`` holds all of them."""
    moved = 0
    missing, _ = _compare_records(old, new, unique_keys)
    for record_id in missing:
        record = old.find_one({"_id": record_id})
        if record is None:
            # A stored plan's TTL index deleted it since it was listed.
            continue
        new.insert_one(record)
        moved += 1
    missing, conflicting = _compare_records(old, new, unique_keys)
    if missing or conflicting:
        raise MigrationError(
            f"{len(missing)} record(s) of {old.name} are not in {new.name} and "
            f"{len(conflicting)} differ from it after the copy. {old.name} was kept; stop every "
            "other QDash process and start QDash again."
        )
    old.drop()
    return moved


def _compare_records(
    old: Collection[Any], new: Collection[Any], unique_keys: tuple[tuple[str, ...], ...]
) -> tuple[list[Any], list[Any]]:
    """The IDs of the old records ``new`` lacks, and of those it holds with other content.

    A record past its ``delete_after`` is left out: the TTL index of either collection may
    delete it at any time.
    """
    missing: list[Any] = []
    conflicting: list[Any] = []
    for record in old.find({"delete_after": {"$not": {"$lte": datetime.now(UTC)}}}):
        same_record = [{"_id": record["_id"]}]
        same_record += [
            {field: record[field] for field in fields}
            for fields in unique_keys
            if all(record.get(field) is not None for field in fields)
        ]
        held = list(new.find({"$or": same_record}))
        if len(held) == 0:
            missing.append(record["_id"])
        elif held != [record]:
            conflicting.append(record["_id"])
    return missing, conflicting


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
