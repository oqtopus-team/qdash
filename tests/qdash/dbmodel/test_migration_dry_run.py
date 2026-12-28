"""A dry run of the startup migrations leaves the database as it was.

Runs on mongomock, or on the MongoDB at ``QDASH_MIGRATION_TEST_MONGO_URI`` when it is set, in a
database of its own that is dropped afterwards.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import mongomock
import pytest
from pymongo import ASCENDING, MongoClient

from qdash.dbmodel.migration import run_pending_database_migrations
from qdash.dbmodel.project_calibration_migration import (
    migrate_calibration_files,
    migrate_project_scoped_calibration,
)

if TYPE_CHECKING:
    from collections.abc import Generator
    from pathlib import Path

    from pymongo.database import Database


@pytest.fixture
def db() -> Generator[Database[Any], None, None]:
    uri = os.getenv("QDASH_MIGRATION_TEST_MONGO_URI", "")
    client: Any = MongoClient(uri) if uri else mongomock.MongoClient()
    name = f"qdash_migration_dry_run_{uuid4().hex[:12]}"
    try:
        yield client[name]
    finally:
        client.drop_database(name)
        client.close()


def _state(db: Database[Any]) -> dict[str, Any]:
    """Every collection with its indexes and records."""
    return {
        name: (db[name].index_information(), list(db[name].find({}).sort("_id", ASCENDING)))
        for name in sorted(db.list_collection_names())
    }


def _old_database(db: Database[Any]) -> None:
    db["copilot_chat_turn"].create_index(
        [("username", ASCENDING), ("session_id", ASCENDING), ("request_id", ASCENDING)],
        unique=True,
        name="copilot_chat_turn_unique_idx",
    )
    db["copilot_chat_turn"].insert_one(
        {"_id": 1, "username": "alice", "session_id": "s1", "request_id": "r1"}
    )
    db["calibration_pipeline_runs"].insert_one({"_id": 1, "run_id": "r1", "project_id": "p"})
    db["task_result_history"].insert_one({"_id": 1, "name": "CheckChevron"})
    db["execution_counter"].insert_many(
        [
            {
                "_id": index,
                "project_id": "p",
                "date": "20260501",
                "chip_id": "c",
                "username": username,
                "index": index,
            }
            for index, username in enumerate(("alice", "bob"))
        ]
    )
    db["execution_history"].insert_one(
        {
            "_id": 1,
            "project_id": "p",
            "chip_id": "c",
            "username": "alice",
            "execution_id": "20260501-001",
        }
    )


@pytest.mark.parametrize("populated", [False, True], ids=["empty", "earlier release"])
def test_a_full_dry_run_changes_no_collection_index_or_record(
    db: Database[Any], tmp_path: Path, populated: bool
) -> None:
    if populated:
        _old_database(db)
    before = _state(db)

    migrate_project_scoped_calibration(db, dry_run=True)
    migrate_calibration_files(db, base_path=tmp_path, dry_run=True)
    stats = run_pending_database_migrations(db, dry_run=True)

    assert not any(entry["already_completed"] for entry in stats.values())
    assert _state(db) == before
    assert bool(before) is populated


def test_an_executed_run_still_creates_the_ledger_and_archive_indexes(db: Database[Any]) -> None:
    migrate_project_scoped_calibration(db, dry_run=False)
    run_pending_database_migrations(db, dry_run=False)

    for name in ("migration_ledger", "migration_archive"):
        assert set(db[name].index_information()) > {"_id_"}, name
