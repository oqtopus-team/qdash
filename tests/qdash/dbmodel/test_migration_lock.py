"""The migration runner releases only the lease it holds."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from qdash.dbmodel.migration.runner import _run_versioned_migration

if TYPE_CHECKING:
    from pymongo.database import Database


def test_a_run_whose_lease_was_taken_over_keeps_the_new_owners_lock(
    init_db: Database[Any],
) -> None:
    newer = datetime.now(UTC).replace(microsecond=0) + timedelta(hours=1)

    def slow_migration(database: Database[Any], dry_run: bool) -> dict[str, Any]:
        # The lease expired mid-run and another worker took it over.
        database["migration_lock"].update_one(
            {"_id": "test-migration"}, {"$set": {"acquired_at": newer}}
        )
        return {"changed": 0}

    _run_versioned_migration(
        init_db, migration_id="test-migration", migration=slow_migration, dry_run=False
    )

    lock = init_db["migration_lock"].find_one({"_id": "test-migration"})
    assert lock is not None
    assert lock["acquired_at"].replace(tzinfo=UTC) == newer


def test_a_run_releases_its_own_lock(init_db: Database[Any]) -> None:
    _run_versioned_migration(
        init_db,
        migration_id="test-migration",
        migration=lambda database, dry_run: {"changed": 0},
        dry_run=False,
    )

    assert init_db["migration_lock"].find_one({"_id": "test-migration"}) is None
