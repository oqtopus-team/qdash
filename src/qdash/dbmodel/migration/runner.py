"""Ledger-tracked runner for versioned database migrations."""

import logging
import os
from datetime import UTC, datetime
from typing import Any

from pymongo import ASCENDING, ReturnDocument
from pymongo.database import Database
from pymongo.errors import DuplicateKeyError

from qdash.dbmodel.migration.capture_delay import (
    RENAME_QUEL3_CAPTURE_DELAY_MIGRATION_ID,
    migrate_rename_quel3_capture_delay_ns,
)
from qdash.dbmodel.migration.common import (
    MIGRATION_LOCK_LEASE,
    DatabaseMigration,
    MigrationError,
    _get_mongo_client,
)
from qdash.dbmodel.migration.renames import (
    RENAME_AGENT_CANDIDATE_SET_COMMITS_MIGRATION_ID,
    RENAME_AGENT_CHAT_COLLECTIONS_MIGRATION_ID,
    RENAME_CALIBRATION_RUN_COLLECTIONS_MIGRATION_ID,
    RENAME_CHECK_CHEVRON_MIGRATION_ID,
    RENAME_CHECK_EF_CHEVRON_MIGRATION_ID,
    migrate_rename_agent_candidate_set_commits,
    migrate_rename_agent_chat_collections,
    migrate_rename_calibration_run_collections,
    migrate_rename_check_chevron,
    migrate_rename_check_ef_chevron,
)
from qdash.dbmodel.migration.user_flows import (
    IMPORT_USER_FLOWS_MIGRATION_ID,
    migrate_import_user_flows,
)

logger = logging.getLogger(__name__)


def _ensure_migration_ledger_index(database: Database[Any]) -> None:
    """Ensure each versioned migration has exactly one ledger entry."""
    database["migration_ledger"].create_index(
        [("migration_id", ASCENDING)],
        name="migration_id_unique_idx",
        unique=True,
    )


def _run_versioned_migration(
    database: Database[Any],
    *,
    migration_id: str,
    migration: DatabaseMigration,
    dry_run: bool,
) -> dict[str, Any]:
    """Run one idempotent migration with completion tracking and a lease lock."""
    if not dry_run:
        _ensure_migration_ledger_index(database)
    ledger = database["migration_ledger"]
    # Before missing files kept a run retryable, such a run was recorded as completed; treat
    # that record as unfinished so the files are read once they are available.
    if ledger.find_one(
        {
            "migration_id": migration_id,
            "status": "completed",
            "stats.files_missing": {"$not": {"$gt": 0}},
        }
    ):
        return {"migration_id": migration_id, "already_completed": True}

    if dry_run:
        return {
            "migration_id": migration_id,
            "already_completed": False,
            "stats": migration(database, True),
        }

    lock = database["migration_lock"]
    # BSON stores milliseconds; truncate so the release below matches the stored lease exactly.
    now = datetime.now(UTC)
    started_at = now.replace(microsecond=now.microsecond // 1000 * 1000)
    try:
        lock.find_one_and_update(
            {
                "_id": migration_id,
                "$or": [
                    {"acquired_at": {"$lt": started_at - MIGRATION_LOCK_LEASE}},
                    {"acquired_at": {"$exists": False}},
                ],
            },
            {"$set": {"acquired_at": started_at}},
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
    except DuplicateKeyError as exc:
        raise MigrationError(f"Migration {migration_id} is already running") from exc

    ledger.update_one(
        {"migration_id": migration_id},
        {
            "$set": {
                "status": "running",
                "started_at": started_at,
            },
            "$unset": {"failed_at": "", "error": ""},
        },
        upsert=True,
    )
    try:
        stats = migration(database, False)
        finished_at = datetime.now(UTC)
        # Missing source files may become readable later (for example once a legacy
        # directory is mounted), so such a run stays retryable instead of completed.
        incomplete = isinstance(stats, dict) and stats.get("files_missing", 0) > 0
        if incomplete:
            ledger.update_one(
                {"migration_id": migration_id},
                {
                    "$set": {"status": "incomplete", "updated_at": finished_at, "stats": stats},
                    "$unset": {"completed_at": ""},
                },
            )
            logger.warning(
                "Migration %s left %s file(s) missing; it runs again on the next startup "
                "and completes once the files are readable",
                migration_id,
                stats["files_missing"],
            )
        else:
            ledger.update_one(
                {"migration_id": migration_id},
                {
                    "$set": {
                        "status": "completed",
                        "completed_at": finished_at,
                        "stats": stats,
                    }
                },
            )
    except Exception as exc:
        ledger.update_one(
            {"migration_id": migration_id},
            {
                "$set": {
                    "status": "failed",
                    "failed_at": datetime.now(UTC),
                    "error": f"{type(exc).__name__}: {exc}",
                }
            },
        )
        raise
    else:
        if incomplete:
            return {
                "migration_id": migration_id,
                "already_completed": False,
                "incomplete": True,
                "stats": stats,
            }
        return {"migration_id": migration_id, "already_completed": False, "stats": stats}
    finally:
        # Release only our own lease: a run that outlived MIGRATION_LOCK_LEASE may have been
        # taken over, and the new owner's refreshed lock must stay.
        lock.delete_one({"_id": migration_id, "acquired_at": started_at})


DATABASE_MIGRATIONS: tuple[tuple[str, DatabaseMigration], ...] = (
    (RENAME_CHECK_CHEVRON_MIGRATION_ID, migrate_rename_check_chevron),
    (RENAME_CHECK_EF_CHEVRON_MIGRATION_ID, migrate_rename_check_ef_chevron),
    (RENAME_AGENT_CANDIDATE_SET_COMMITS_MIGRATION_ID, migrate_rename_agent_candidate_set_commits),
    (IMPORT_USER_FLOWS_MIGRATION_ID, migrate_import_user_flows),
    (RENAME_QUEL3_CAPTURE_DELAY_MIGRATION_ID, migrate_rename_quel3_capture_delay_ns),
    (RENAME_CALIBRATION_RUN_COLLECTIONS_MIGRATION_ID, migrate_rename_calibration_run_collections),
    (RENAME_AGENT_CHAT_COLLECTIONS_MIGRATION_ID, migrate_rename_agent_chat_collections),
)


def run_pending_database_migrations(database: Database[Any], *, dry_run: bool) -> dict[str, Any]:
    """Run registered database migrations in their declared order."""
    return {
        migration_id: _run_versioned_migration(
            database,
            migration_id=migration_id,
            migration=migration,
            dry_run=dry_run,
        )
        for migration_id, migration in DATABASE_MIGRATIONS
    }


def run_pending_migrations_from_environment(
    *, dry_run: bool, allow_missing_artifacts: bool = False
) -> dict[str, Any]:
    """Run the existing calibration migration and all registered migrations."""
    from qdash.dbmodel.project_calibration_migration import run_from_environment

    stats = {
        "project_scoped_calibration": run_from_environment(
            dry_run=dry_run,
            allow_missing_artifacts=allow_missing_artifacts,
        )
    }
    client = _get_mongo_client()
    try:
        database = client[os.getenv("MONGO_DB_NAME", "qdash")]
        stats["database_migrations"] = run_pending_database_migrations(
            database,
            dry_run=dry_run,
        )
    finally:
        client.close()
    return stats
