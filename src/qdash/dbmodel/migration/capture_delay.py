"""Versioned migration that renames QuEL-3 ``capture_delay`` records to ``capture_delay_ns``.

QuEL-1 stores ``capture_delay`` in 128 ns blocks (unit ``ndelay``), while QuEL-3 used to
store the same name in ns. The QuEL-3 value is now published as ``capture_delay_ns``, so
historical records whose unit is ``ns`` move to the new name. Records in any other unit,
including every QuEL-1 record, stay as they are.

A target that already holds ``capture_delay_ns`` is never overwritten: such a record is
counted as a conflict and left for an operator to resolve. Writers may keep running while the
migration does: every write compares against the exact values it read, and a version chain
that a concurrent writer extends under the new name is returned whole to the old name.
An execute run takes an exclusive ``execution_lock`` claim on every project it rewrites and
holds it until it finishes, so no calibration execution starts meanwhile. It also records each version chain it is renaming in ``migration_lock`` so a crash part-way through
a chain is found and finished or undone on the next run.
"""

import dataclasses
import re
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from pymongo import ASCENDING, ReturnDocument
from pymongo.collection import Collection
from pymongo.database import Database
from pymongo.errors import DuplicateKeyError

from qdash.dbmodel.migration.common import (
    MIGRATION_EXECUTION_LOCK_PREFIX,
    MIGRATION_LOCK_LEASE,
    MigrationError,
)

RENAME_QUEL3_CAPTURE_DELAY_MIGRATION_ID = "rename-quel3-capture-delay-ns-v1"

OLD_PARAMETER_NAME = "capture_delay"
NEW_PARAMETER_NAME = "capture_delay_ns"
QUEL3_UNIT = "ns"

# (collection, field holding a ``{parameter_name: parameter}`` mapping)
_PARAMETER_MAP_FIELDS: tuple[tuple[str, str], ...] = (
    ("qubit", "data"),
    ("qubit_history", "data"),
    ("task_result_history", "output_parameters"),
    ("task_result_history", "input_parameters"),
)
_OUTPUT_NAMES_FIELD = "output_parameter_names"
_PARAMETER_VERSIONS = "parameter_versions"
# A renamed version keeps its ``capture_delay:`` entity_id, while a version written under the
# new name gets ``capture_delay_ns:``; the prefix tells migrated versions from native ones.
_MIGRATED_ENTITY_PREFIX = f"{OLD_PARAMETER_NAME}:"
_MAX_MOVE_ATTEMPTS = 5
# Chains being renamed are recorded here; the runner's own lease uses the migration id.
_CHAIN_MARKERS = "migration_lock"
_CHAIN_SCOPE_FIELDS = ("project_id", "chip_id", "qid")
_EXECUTION_LOCK = "execution_lock"
# Each run claims under its own owner id, so a run never releases another run's claim.
_MIGRATION_OWNER_PREFIX = (
    f"{MIGRATION_EXECUTION_LOCK_PREFIX}{RENAME_QUEL3_CAPTURE_DELAY_MIGRATION_ID}:"
)
_MIGRATION_OWNER_PATTERN = f"^{re.escape(_MIGRATION_OWNER_PREFIX)}"
_LOCKED_MESSAGE = "Cannot run capture_delay migration while an execution holds execution_lock"
_LOST_MESSAGE = "Lost execution_lock ownership during capture_delay migration"


def migrate_rename_quel3_capture_delay_ns(
    database: Database[Any], dry_run: bool = True
) -> dict[str, Any]:
    """Rename QuEL-3 ``capture_delay`` (unit ``ns``) records to ``capture_delay_ns``."""
    if dry_run:
        return _run(database, lease=None)
    with _hold_project_execution_locks(database, _affected_project_ids(database)) as lease:
        return _run(database, lease=lease)


@dataclasses.dataclass
class _ProjectLockLease:
    """The ``execution_lock`` claims one migration run holds, renewed before each write."""

    database: Database[Any]
    owner_id: str
    held: list[str] = dataclasses.field(default_factory=list)

    def ensure_held(self, project_id: str | None) -> None:
        """Renew every held claim, or raise if any was lost, before writing ``project_id``.

        Renewing keeps ``claimed_at`` inside ``MIGRATION_LOCK_LEASE`` during a long run, so
        neither lock reconciliation nor another run reclaims it. A claim that was released
        or taken over while this run paused stops the run before it writes anything more.
        """
        if project_id is not None and project_id not in self.held:
            raise MigrationError(
                f"capture_delay migration does not hold execution_lock for project {project_id}"
            )
        timestamp = datetime.now(UTC)
        collection = self.database[_EXECUTION_LOCK]
        for held_project in self.held:
            renewed = collection.update_one(
                {
                    "project_id": held_project,
                    "$and": [
                        {"claims": {"$size": 1}},
                        {"claims": {"$elemMatch": {"execution_id": self.owner_id}}},
                    ],
                },
                {
                    "$set": {
                        "claims.0.claimed_at": timestamp,
                        "system_info.updated_at": timestamp,
                    }
                },
            )
            if renewed.matched_count != 1:
                raise MigrationError(_LOST_MESSAGE)
        if project_id is None:
            # A record without a project is guarded only by every other project being idle.
            _ensure_writers_quiesced(self.database, self.held)


def _ensure_held(lease: _ProjectLockLease | None, project_id: Any) -> None:
    if lease is None:
        raise MigrationError("capture_delay migration writes only while holding execution_lock")
    lease.ensure_held(project_id if isinstance(project_id, str) and project_id else None)


def _run(database: Database[Any], *, lease: _ProjectLockLease | None) -> dict[str, Any]:
    """Migrate every target; without a lease (a dry run) nothing is written."""
    stats: dict[str, Any] = {"targets": {}, "matched": 0, "updated": 0, "conflicts": 0}
    for collection_name, field in _PARAMETER_MAP_FIELDS:
        target_stats = _migrate_parameter_map(database, collection_name, field, lease=lease)
        _accumulate(stats, f"{collection_name}.{field}", target_stats)
    _accumulate(stats, _PARAMETER_VERSIONS, _migrate_parameter_versions(database, lease=lease))
    return stats


def _ensure_writers_quiesced(database: Database[Any], held: list[str]) -> None:
    """Refuse to run while an execution in a project this run does not hold is active.

    Records without a project cannot be locked per project, so any other active
    execution may be writing them.
    """
    active = database[_EXECUTION_LOCK].find_one(
        {
            "project_id": {"$nin": held},
            "$or": [{"locked": True}, {"claims.0": {"$exists": True}}],
        },
        {"_id": 1},
    )
    if active is not None:
        raise MigrationError(_LOCKED_MESSAGE)


def _affected_project_ids(database: Database[Any]) -> list[str]:
    """Projects owning a record this migration may rewrite, in a fixed lock order."""
    project_ids: set[Any] = set()
    for collection_name, field in _PARAMETER_MAP_FIELDS:
        query = {f"{field}.{OLD_PARAMETER_NAME}.unit": QUEL3_UNIT}
        project_ids.update(database[collection_name].distinct("project_id", query))
    project_ids.update(
        database[_PARAMETER_VERSIONS].distinct(
            "project_id", {"parameter_name": OLD_PARAMETER_NAME, "unit": QUEL3_UNIT}
        )
    )
    for marker in database[_CHAIN_MARKERS].find({"kind": RENAME_QUEL3_CAPTURE_DELAY_MIGRATION_ID}):
        project_ids.add(marker["scope"].get("project_id"))
    # A run that crashed after its last write still holds its claim; retaking it releases it.
    project_ids.update(
        database[_EXECUTION_LOCK].distinct(
            "project_id", {"claims.execution_id": {"$regex": _MIGRATION_OWNER_PATTERN}}
        )
    )
    return sorted(pid for pid in project_ids if isinstance(pid, str) and pid)


@contextmanager
def _hold_project_execution_locks(
    database: Database[Any], project_ids: list[str]
) -> Generator[_ProjectLockLease]:
    """Hold an exclusive ``execution_lock`` claim on each project for the whole migration.

    The claim has the shape ``MongoExecutionLockRepository.try_lock`` writes, so an execution's
    own ``try_lock`` sees it as a conflict. Its owner id starts with
    ``MIGRATION_EXECUTION_LOCK_PREFIX``, which lock reconciliation keeps for
    ``MIGRATION_LOCK_LEASE`` instead of treating it as an unrecorded execution. It is
    released like ``release_claims``: only this run's claim is pulled, and the record
    unlocks once no claim remains.
    """
    collection = database[_EXECUTION_LOCK]
    owner_id = f"{_MIGRATION_OWNER_PREFIX}{uuid4().hex}"
    # A busy record is rejected through this index (the one ExecutionLockDocument declares);
    # the migration may run before the ODM creates it, and an upsert would then duplicate.
    collection.create_index([("project_id", ASCENDING)], unique=True)
    lease = _ProjectLockLease(database, owner_id)
    try:
        for project_id in project_ids:
            if not _claim_project(collection, project_id, owner_id):
                raise MigrationError(_LOCKED_MESSAGE)
            lease.held.append(project_id)
        _ensure_writers_quiesced(database, lease.held)
        yield lease
    finally:
        for project_id in lease.held:
            _release_project(collection, project_id, owner_id)


def _claim_project(collection: Collection[Any], project_id: str, owner_id: str) -> bool:
    """Take this run's exclusive claim on an idle record or one a crashed run left behind.

    A claim from another migration run is taken over only once it outlived
    ``MIGRATION_LOCK_LEASE``; a live run's claim and any execution's claim are never touched.
    """
    timestamp = datetime.now(UTC)
    claim = {
        "execution_id": owner_id,
        "chip_id": "",
        "resources": [],
        "exclusive": True,
        "claimed_at": timestamp,
    }
    owned = {
        "locked": True,
        "execution_id": owner_id,
        "claims": [claim],
        "system_info.updated_at": timestamp,
    }
    taken_over = collection.update_one(
        {
            "project_id": project_id,
            "$and": [
                {"claims": {"$size": 1}},
                {
                    "claims": {
                        "$elemMatch": {
                            "execution_id": {"$regex": _MIGRATION_OWNER_PATTERN},
                            "claimed_at": {"$lt": timestamp - MIGRATION_LOCK_LEASE},
                        }
                    }
                },
            ],
        },
        {"$set": owned},
    )
    if taken_over.modified_count == 1:
        return True
    idle = {
        "project_id": project_id,
        "locked": {"$ne": True},
        "$or": [{"claims": {"$exists": False}}, {"claims": {"$size": 0}}],
    }
    try:
        collection.update_one(
            idle,
            {"$set": owned, "$setOnInsert": {"system_info.created_at": timestamp}},
            upsert=True,
        )
    except DuplicateKeyError:
        # The record exists but is not idle: an execution or a live migration run holds it.
        return False
    return True


def _release_project(collection: Collection[Any], project_id: str, owner_id: str) -> None:
    pulled = collection.update_one(
        {"project_id": project_id},
        {"$pull": {"claims": {"execution_id": owner_id}}},
    )
    if pulled.modified_count:
        collection.update_one(
            {
                "project_id": project_id,
                "$or": [{"claims": {"$exists": False}}, {"claims": {"$size": 0}}],
            },
            {"$set": {"locked": False, "execution_id": None}},
        )


def _accumulate(stats: dict[str, Any], key: str, target_stats: dict[str, int]) -> None:
    stats["targets"][key] = target_stats
    for name in ("matched", "updated", "conflicts"):
        stats[name] += target_stats[name]


def _renamed_parameter(parameter: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of a stored parameter whose self-references use the new name."""
    renamed = dict(parameter)
    if renamed.get("parameter_name") == OLD_PARAMETER_NAME:
        renamed["parameter_name"] = NEW_PARAMETER_NAME
    updates = renamed.get("database_updates")
    if isinstance(updates, list):
        renamed["database_updates"] = [
            {**update, "parameter_name": NEW_PARAMETER_NAME}
            if isinstance(update, dict) and update.get("parameter_name") == OLD_PARAMETER_NAME
            else update
            for update in updates
        ]
    return renamed


def _migrate_parameter_map(
    database: Database[Any],
    collection_name: str,
    field: str,
    *,
    lease: _ProjectLockLease | None,
) -> dict[str, int]:
    """Move ``<field>.capture_delay`` in ns to ``<field>.capture_delay_ns`` in one collection."""
    collection = database[collection_name]
    old_path = f"{field}.{OLD_PARAMETER_NAME}"
    new_path = f"{field}.{NEW_PARAMETER_NAME}"
    matched_query: dict[str, Any] = {f"{old_path}.unit": QUEL3_UNIT}
    movable_query: dict[str, Any] = {**matched_query, new_path: {"$exists": False}}
    conflict_query: dict[str, Any] = {**matched_query, new_path: {"$exists": True}}
    matched = collection.count_documents(matched_query)
    updated = 0
    if lease is not None and matched:
        doc_ids = [doc["_id"] for doc in collection.find(movable_query, {"_id": 1})]
        updated = sum(
            _move_parameter(collection, doc_id, field, movable_query, lease) for doc_id in doc_ids
        )
    # Counted last so a target that a concurrent writer created during the run is reported.
    conflicts = collection.count_documents(conflict_query)
    return {"matched": matched, "updated": updated, "conflicts": conflicts}


def _move_parameter(
    collection: Collection[Any],
    doc_id: Any,
    field: str,
    movable_query: dict[str, Any],
    lease: _ProjectLockLease,
) -> int:
    """Move one document's parameter, retrying when a concurrent writer changes it first.

    The update matches the exact source value (and ``output_parameter_names``) that was read,
    so a value written in between is never replaced by the stale copy.
    """
    old_path = f"{field}.{OLD_PARAMETER_NAME}"
    new_path = f"{field}.{NEW_PARAMETER_NAME}"
    track_output_names = field == "output_parameters"
    projection = {
        "project_id": 1,
        old_path: 1,
        **({_OUTPUT_NAMES_FIELD: 1} if track_output_names else {}),
    }
    for _ in range(_MAX_MOVE_ATTEMPTS):
        doc = collection.find_one({"_id": doc_id, **movable_query}, projection)
        if doc is None:
            # Moved, re-unitted, or given a target by another writer: nothing left to move.
            return 0
        source = doc[field][OLD_PARAMETER_NAME]
        guard: dict[str, Any] = {"_id": doc_id, old_path: source, new_path: {"$exists": False}}
        to_set: dict[str, Any] = {new_path: _renamed_parameter(source)}
        names = doc.get(_OUTPUT_NAMES_FIELD)
        if track_output_names and isinstance(names, list) and OLD_PARAMETER_NAME in names:
            guard[_OUTPUT_NAMES_FIELD] = names
            to_set[_OUTPUT_NAMES_FIELD] = _renamed_output_names(names)
        _ensure_held(lease, doc.get("project_id"))
        result = collection.update_one(guard, {"$set": to_set, "$unset": {old_path: ""}})
        if result.modified_count:
            return 1
    raise MigrationError(
        f"{collection.name} document {doc_id} kept changing while moving {old_path}; "
        "rerun the migration once writers settle"
    )


def _renamed_output_names(names: list[Any]) -> list[Any]:
    renamed: list[Any] = []
    for name in names:
        candidate = NEW_PARAMETER_NAME if name == OLD_PARAMETER_NAME else name
        if candidate not in renamed:
            renamed.append(candidate)
    return renamed


def _migrate_parameter_versions(
    database: Database[Any], *, lease: _ProjectLockLease | None
) -> dict[str, int]:
    """Rename ns ``capture_delay`` version chains to ``capture_delay_ns``.

    Versions are numbered per (project_id, chip_id, parameter_name, qid) under a unique
    index, so a chain moves to the new name only as a whole and only while no native
    ``capture_delay_ns`` version exists for the same qubit; otherwise the version numbers
    could collide. A chain that also holds versions in another unit (QuEL-1 ``ndelay``) is
    left alone too, because splitting it would break its ``valid_until`` succession. Both
    cases count as conflicts.

    ``entity_id`` keeps its old ``capture_delay:`` prefix: it is an opaque key that
    provenance relations reference, so rewriting it would orphan the provenance graph.
    """
    collection = database[_PARAMETER_VERSIONS]
    markers = database[_CHAIN_MARKERS]
    source_query: dict[str, Any] = {"parameter_name": OLD_PARAMETER_NAME, "unit": QUEL3_UNIT}
    stats = {
        "matched": collection.count_documents(source_query),
        "updated": 0,
        "conflicts": 0,
        "rolled_back": 0,
    }

    scopes: dict[tuple[Any, ...], dict[str, Any]] = {}
    # A leftover marker is a chain a crashed run was renaming. Its old-name versions may all
    # be gone already, so the source query alone would never revisit it.
    for marker in markers.find({"kind": RENAME_QUEL3_CAPTURE_DELAY_MIGRATION_ID}):
        _add_scope(scopes, marker["scope"])
    for chain in collection.aggregate(
        [
            {"$match": source_query},
            {
                "$group": {
                    "_id": {"project_id": "$project_id", "chip_id": "$chip_id", "qid": "$qid"}
                }
            },
        ]
    ):
        _add_scope(scopes, chain["_id"])

    for scope in scopes.values():
        chain_stats = _migrate_version_chain(collection, markers, scope, lease=lease)
        for name, count in chain_stats.items():
            stats[name] += count
    return stats


def _add_scope(scopes: dict[tuple[Any, ...], dict[str, Any]], key: dict[str, Any]) -> None:
    scope = {name: key.get(name) for name in _CHAIN_SCOPE_FIELDS}
    scopes.setdefault(tuple(scope.values()), scope)


def _chain_marker_id(scope: dict[str, Any]) -> str:
    return (
        f"{RENAME_QUEL3_CAPTURE_DELAY_MIGRATION_ID}:chain:"
        f"{scope['project_id']}:{scope['chip_id']}:{scope['qid']}"
    )


def _migrate_version_chain(
    collection: Collection[Any],
    markers: Collection[Any],
    scope: dict[str, Any],
    *,
    lease: _ProjectLockLease | None,
) -> dict[str, int]:
    """Rename one qubit's ns chain, resuming or undoing a run that stopped part-way."""
    source_query: dict[str, Any] = {
        **scope,
        "parameter_name": OLD_PARAMETER_NAME,
        "unit": QUEL3_UNIT,
    }
    marker_id = _chain_marker_id(scope)
    project_id = scope["project_id"]
    if lease is None:
        resumed_ids, has_conflict = _chain_has_conflict(collection, scope)
        conflicts = collection.count_documents(source_query) + len(resumed_ids)
        return {"updated": 0, "conflicts": conflicts if has_conflict else 0, "rolled_back": 0}

    # Record the chain before touching it. ``$setOnInsert`` keeps the head a crashed run
    # saw: by now a native writer may already have closed that version's ``valid_until``.
    head = collection.find_one(
        {
            **scope,
            "unit": QUEL3_UNIT,
            "parameter_name": {"$in": [OLD_PARAMETER_NAME, NEW_PARAMETER_NAME]},
            "entity_id": {"$regex": f"^{_MIGRATED_ENTITY_PREFIX}"},
            "valid_until": None,
        },
        {"_id": 1},
    )
    _ensure_held(lease, project_id)
    marker = markers.find_one_and_update(
        {"_id": marker_id},
        {
            "$setOnInsert": {
                "kind": RENAME_QUEL3_CAPTURE_DELAY_MIGRATION_ID,
                "scope": scope,
                "head_id": head["_id"] if head is not None else None,
            }
        },
        upsert=True,
        return_document=ReturnDocument.AFTER,
    )
    # An upsert that returns the updated document always yields one.
    head_id = marker.get("head_id") if marker is not None else None

    def undo(ids: list[Any]) -> dict[str, int]:
        rolled_back = _roll_back(collection, ids, scope=scope, head_id=head_id, lease=lease)
        conflicts = collection.count_documents(source_query)
        _ensure_held(lease, project_id)
        markers.delete_one({"_id": marker_id})
        return {"updated": 0, "conflicts": conflicts, "rolled_back": rolled_back}

    resumed_ids, has_conflict = _chain_has_conflict(collection, scope)
    if has_conflict:
        return undo(resumed_ids)

    moved: list[Any] = []
    for doc in collection.find(source_query, {"_id": 1}, sort=[("version", 1)]):
        _ensure_held(lease, project_id)
        try:
            result = collection.update_one(
                {"_id": doc["_id"], "parameter_name": OLD_PARAMETER_NAME, "unit": QUEL3_UNIT},
                {"$set": {"parameter_name": NEW_PARAMETER_NAME}},
            )
        except DuplicateKeyError:
            # A concurrent writer took this version number under the new name. Return the
            # renamed part of the chain so it stays whole under the old name.
            return undo(resumed_ids + moved)
        if result.modified_count:
            moved.append(doc["_id"])

    # A writer that added a non-colliding native version or an ndelay version during the
    # loop raised no error, but the chain would now be merged or split; restore it whole.
    _, has_conflict = _chain_has_conflict(collection, scope)
    if has_conflict:
        return undo(resumed_ids + moved)
    _ensure_held(lease, project_id)
    markers.delete_one({"_id": marker_id})
    return {"updated": len(moved), "conflicts": 0, "rolled_back": 0}


def _chain_has_conflict(
    collection: Collection[Any], scope: dict[str, Any]
) -> tuple[list[Any], bool]:
    """Return the chain's migrated version ids and whether it must stay under the old name.

    A chain conflicts when the qubit has a native ``capture_delay_ns`` version or a
    ``capture_delay`` version in another unit.
    """
    targets = list(
        collection.find({**scope, "parameter_name": NEW_PARAMETER_NAME}, {"entity_id": 1})
    )
    migrated_ids = [doc["_id"] for doc in targets if _is_migrated_version(doc)]
    has_native_target = len(migrated_ids) < len(targets)
    has_other_unit = (
        collection.find_one(
            {**scope, "parameter_name": OLD_PARAMETER_NAME, "unit": {"$ne": QUEL3_UNIT}},
            {"_id": 1},
        )
        is not None
    )
    return migrated_ids, has_native_target or has_other_unit


def _is_migrated_version(doc: dict[str, Any]) -> bool:
    entity_id = doc.get("entity_id")
    return isinstance(entity_id, str) and entity_id.startswith(_MIGRATED_ENTITY_PREFIX)


def _roll_back(
    collection: Collection[Any],
    doc_ids: list[Any],
    *,
    scope: dict[str, Any],
    head_id: Any = None,
    lease: _ProjectLockLease | None,
) -> int:
    """Return migrated versions to the old name; the entity_id check spares native ones.

    A native writer that appended to the renamed chain closed the old head's
    ``valid_until``; reopening it leaves the restored chain with a current version again.
    A head superseded by a newer ``capture_delay`` version (an ndelay writer) stays closed.
    """
    migrated_only = {"entity_id": {"$regex": f"^{_MIGRATED_ENTITY_PREFIX}"}}
    rolled_back = 0
    if doc_ids:
        _ensure_held(lease, scope["project_id"])
        result = collection.update_many(
            {"_id": {"$in": doc_ids}, "parameter_name": NEW_PARAMETER_NAME, **migrated_only},
            {"$set": {"parameter_name": OLD_PARAMETER_NAME}},
        )
        rolled_back = result.modified_count
    head = (
        collection.find_one(
            {"_id": head_id, "parameter_name": OLD_PARAMETER_NAME, **migrated_only},
            {"version": 1},
        )
        if head_id is not None
        else None
    )
    superseded = (
        head is not None
        and collection.find_one(
            {**scope, "parameter_name": OLD_PARAMETER_NAME, "version": {"$gt": head["version"]}},
            {"_id": 1},
        )
        is not None
    )
    if head is not None and not superseded:
        _ensure_held(lease, scope["project_id"])
        collection.update_one(
            {
                "_id": head_id,
                "parameter_name": OLD_PARAMETER_NAME,
                "valid_until": {"$ne": None},
                **migrated_only,
            },
            {"$set": {"valid_until": None}},
        )
    return rolled_back
