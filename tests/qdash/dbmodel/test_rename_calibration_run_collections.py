"""The startup migration that renames the run, plan, and launch origin collections.

Runs on mongomock, or on the MongoDB at ``QDASH_MIGRATION_TEST_MONGO_URI`` when it is set, in a
database of its own that is dropped afterwards.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import mongomock
import pytest
from pymongo import ASCENDING, MongoClient

from qdash.dbmodel.calibration.calibration_plan import PLAN_COLLECTION
from qdash.dbmodel.calibration.run import RUN_COLLECTION
from qdash.dbmodel.calibration.run_launch import RunLaunchDocument
from qdash.dbmodel.migration import (
    RENAME_CALIBRATION_RUN_COLLECTIONS_MIGRATION_ID,
    MigrationError,
    migrate_rename_calibration_run_collections,
    renames,
    run_pending_database_migrations,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Generator

    from pymongo.database import Database

OLD_RUNS = "calibration_pipeline_runs"
OLD_PLANS = "calibration_pipeline_plans"
OLD_LAUNCHES = "pipeline_launches"
RENAMED = {
    OLD_RUNS: "calibration_runs",
    OLD_PLANS: "calibration_plans",
    OLD_LAUNCHES: "run_launches",
}


@pytest.fixture
def db() -> Generator[Database[Any], None, None]:
    uri = os.getenv("QDASH_MIGRATION_TEST_MONGO_URI", "")
    client: Any = MongoClient(uri) if uri else mongomock.MongoClient()
    name = f"qdash_rename_run_collections_{uuid4().hex[:12]}"
    try:
        yield client[name]
    finally:
        client.drop_database(name)
        client.close()


def _run(run_id: str, **fields: Any) -> dict[str, Any]:
    return {
        "_id": f"id-{run_id}",
        "run_id": run_id,
        "project_id": "p",
        "idempotency_scope": f"key:{run_id}",
        "status": "dispatched",
        **fields,
    }


def _plan(plan_id: str, **fields: Any) -> dict[str, Any]:
    return {
        "_id": f"id-{plan_id}",
        "plan_id": plan_id,
        "project_id": "p",
        "creation_scope": f"alice:{plan_id}",
        **fields,
    }


def _launch(flow_run_id: str) -> dict[str, Any]:
    return {"_id": f"id-{flow_run_id}", "project_id": "p", "flow_run_id": flow_run_id}


def _old_database(db: Database[Any]) -> None:
    db[OLD_RUNS].insert_many([_run("r1"), _run("r2")])
    db[OLD_PLANS].insert_one(_plan("p1"))
    db[OLD_LAUNCHES].insert_one(_launch("f1"))


def _contents(db: Database[Any]) -> dict[str, list[dict[str, Any]]]:
    names = [*RENAMED, *RENAMED.values()]
    return {name: list(db[name].find({}).sort("_id", ASCENDING)) for name in names}


def test_the_models_use_the_new_names() -> None:
    models = [RUN_COLLECTION, PLAN_COLLECTION, RunLaunchDocument.Settings.name]
    assert models == list(RENAMED.values())


def test_a_dry_run_reports_and_changes_nothing(db: Database[Any]) -> None:
    _old_database(db)
    before = _contents(db)

    stats = migrate_rename_calibration_run_collections(db)

    assert (stats["matched"], stats["moved"]) == (4, 0)
    assert stats["collections"][OLD_RUNS] == {
        "renamed_to": "calibration_runs",
        "matched": 2,
        "moved": 0,
        "renamed": False,
        "conflicts": 0,
    }
    assert _contents(db) == before
    assert not set(RENAMED.values()) & set(db.list_collection_names())


def test_the_startup_runner_renames_all_three_once(db: Database[Any]) -> None:
    _old_database(db)
    before = _contents(db)

    first = run_pending_database_migrations(db, dry_run=False)
    stats = first[RENAME_CALIBRATION_RUN_COLLECTIONS_MIGRATION_ID]["stats"]

    assert (stats["matched"], stats["moved"]) == (4, 4)
    assert all(entry["renamed"] for entry in stats["collections"].values())
    after = _contents(db)
    for old_name, new_name in RENAMED.items():
        assert after[new_name] == before[old_name]
        assert old_name not in db.list_collection_names()

    again = run_pending_database_migrations(db, dry_run=False)
    assert again[RENAME_CALIBRATION_RUN_COLLECTIONS_MIGRATION_ID]["already_completed"] is True
    assert _contents(db) == after


def test_a_rename_keeps_the_indexes(db: Database[Any]) -> None:
    db[OLD_RUNS].create_index([("run_id", ASCENDING)], unique=True, name="run_id_1")
    db[OLD_RUNS].insert_one(_run("r1"))

    migrate_rename_calibration_run_collections(db, dry_run=False)

    assert db["calibration_runs"].index_information()["run_id_1"]["unique"] is True


def test_an_empty_new_collection_is_replaced(db: Database[Any]) -> None:
    """An API or worker that started first created it with its indexes and no records."""
    _old_database(db)
    db["calibration_runs"].create_index([("run_id", ASCENDING)], unique=True)

    stats = migrate_rename_calibration_run_collections(db, dry_run=False)

    assert stats["collections"][OLD_RUNS]["renamed"] is True
    assert [run["run_id"] for run in _contents(db)["calibration_runs"]] == ["r1", "r2"]


def test_a_new_database_needs_nothing(db: Database[Any]) -> None:
    stats = migrate_rename_calibration_run_collections(db, dry_run=False)

    assert (stats["matched"], stats["moved"]) == (0, 0)
    assert db.list_collection_names() == []


def test_a_rerun_finishes_an_interrupted_rename(db: Database[Any]) -> None:
    _old_database(db)
    db[OLD_RUNS].rename("calibration_runs")

    migrate_rename_calibration_run_collections(db, dry_run=False)
    repeated = migrate_rename_calibration_run_collections(db, dry_run=False)

    after = _contents(db)
    assert [len(after[name]) for name in RENAMED.values()] == [2, 1, 1]
    assert not set(RENAMED) & set(db.list_collection_names())
    assert (repeated["matched"], repeated["moved"]) == (0, 0)


def test_records_only_the_old_collection_holds_are_added(db: Database[Any]) -> None:
    """Also what finishes an interrupted merge: ``r1`` was copied already."""
    db[OLD_RUNS].insert_many([_run("r1"), _run("r2")])
    db["calibration_runs"].insert_many([_run("r1"), _run("r3")])

    stats = migrate_rename_calibration_run_collections(db, dry_run=False)

    entry = stats["collections"][OLD_RUNS]
    assert (entry["matched"], entry["moved"], entry["renamed"]) == (2, 1, False)
    assert [run["run_id"] for run in _contents(db)["calibration_runs"]] == ["r1", "r2", "r3"]
    assert OLD_RUNS not in db.list_collection_names()


@pytest.mark.parametrize(
    "held",
    [
        pytest.param(_run("r1", status="unknown"), id="the same run changed"),
        pytest.param(_run("r9", idempotency_scope="key:r1"), id="another run of the same key"),
        pytest.param(_run("r1", _id="other", idempotency_scope=None), id="another copy of the run"),
    ],
)
def test_a_conflict_stops_the_migration_before_anything_changes(
    db: Database[Any], held: dict[str, Any]
) -> None:
    _old_database(db)
    db["calibration_runs"].insert_one(held)
    before = _contents(db)

    dry_run = migrate_rename_calibration_run_collections(db)
    assert dry_run["collections"][OLD_RUNS]["conflicts"] == 1
    with pytest.raises(MigrationError, match=r"1 record.*calibration_pipeline_runs/id-r1"):
        migrate_rename_calibration_run_collections(db, dry_run=False)

    # The plans and launch origins, which have no conflict, stay too.
    assert _contents(db) == before


def test_a_conflict_fails_the_startup_run_and_a_later_one_completes(db: Database[Any]) -> None:
    _old_database(db)
    db["calibration_runs"].insert_one(_run("r1", status="unknown"))

    with pytest.raises(MigrationError):
        run_pending_database_migrations(db, dry_run=False)
    entry = db["migration_ledger"].find_one(
        {"migration_id": RENAME_CALIBRATION_RUN_COLLECTIONS_MIGRATION_ID}
    )
    assert entry is not None
    assert entry["status"] == "failed"

    db["calibration_runs"].delete_one({"run_id": "r1"})
    result = run_pending_database_migrations(db, dry_run=False)
    assert result[RENAME_CALIBRATION_RUN_COLLECTIONS_MIGRATION_ID]["stats"]["moved"] == 4


def test_runs_without_a_scope_do_not_conflict_with_each_other(db: Database[Any]) -> None:
    """Runs recorded before scopes existed have none; a missing value identifies nothing."""
    db[OLD_RUNS].insert_one(_run("r1", idempotency_scope=None))
    db["calibration_runs"].insert_one(_run("r2", idempotency_scope=None))

    migrate_rename_calibration_run_collections(db, dry_run=False)

    assert [run["run_id"] for run in _contents(db)["calibration_runs"]] == ["r1", "r2"]


def _before(monkeypatch: pytest.MonkeyPatch, name: str, action: Callable[[], object]) -> None:
    """Run ``action`` once, right before the migration calls its step ``name``."""
    step = getattr(renames, name)
    pending = [action]

    def wrapped(*args: Any) -> Any:
        if pending:
            pending.pop()()
        return step(*args)

    monkeypatch.setattr(renames, name, wrapped)


@pytest.mark.parametrize("created_before", [True, False], ids=["empty", "absent"])
def test_a_write_to_an_empty_new_collection_stops_its_rename(
    db: Database[Any], monkeypatch: pytest.MonkeyPatch, created_before: bool
) -> None:
    _old_database(db)
    if created_before:
        db["calibration_runs"].create_index([("run_id", ASCENDING)], unique=True)
    before = _contents(db)
    _before(monkeypatch, "_rename_to_empty", lambda: db["calibration_runs"].insert_one(_run("new")))

    with pytest.raises(MigrationError, match="wrote to calibration_runs"):
        migrate_rename_calibration_run_collections(db, dry_run=False)

    assert _contents(db) == {**before, "calibration_runs": [_run("new")]}

    # The next start finds records in both, so it merges them.
    migrate_rename_calibration_run_collections(db, dry_run=False)
    runs = _contents(db)["calibration_runs"]
    assert [run["run_id"] for run in runs] == ["new", "r1", "r2"]


def test_a_rename_never_replaces_a_collection_created_after_the_last_check(
    db: Database[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _old_database(db)
    collection_type = type(db[OLD_RUNS])
    rename = collection_type.rename

    def raced(self: Any, new_name: str, **options: Any) -> Any:
        db[new_name].insert_one(_run("new"))
        return rename(self, new_name, **options)

    monkeypatch.setattr(collection_type, "rename", raced)

    with pytest.raises(MigrationError, match="wrote to calibration_runs"):
        migrate_rename_calibration_run_collections(db, dry_run=False)

    after = _contents(db)
    assert [run["run_id"] for run in after[OLD_RUNS]] == ["r1", "r2"]
    assert after["calibration_runs"] == [_run("new")]


def test_a_new_collection_emptied_before_the_merge_still_receives_every_record(
    db: Database[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _old_database(db)
    db["calibration_runs"].insert_many([_run("r1"), _run("r3")])
    _before(monkeypatch, "_merge_and_drop", lambda: db["calibration_runs"].delete_many({}))

    migrate_rename_calibration_run_collections(db, dry_run=False)

    assert [run["run_id"] for run in _contents(db)["calibration_runs"]] == ["r1", "r2"]


def test_a_merge_keeps_the_old_collection_when_a_copy_is_lost(
    db: Database[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    db[OLD_RUNS].insert_many([_run("r1"), _run("r2")])
    db["calibration_runs"].insert_one(_run("r3"))
    compare = renames._compare_records
    calls: list[int] = []

    def losing(*args: Any) -> Any:
        calls.append(1)
        # Preflight, then what to copy, then the check of what was copied.
        if len(calls) == 3:
            db["calibration_runs"].delete_one({"run_id": "r2"})
        return compare(*args)

    monkeypatch.setattr(renames, "_compare_records", losing)

    with pytest.raises(MigrationError, match=r"1 record.*calibration_pipeline_runs was kept"):
        migrate_rename_calibration_run_collections(db, dry_run=False)

    assert [run["run_id"] for run in _contents(db)[OLD_RUNS]] == ["r1", "r2"]


def test_a_plan_that_expires_while_plans_are_merged_is_skipped(
    db: Database[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    db[OLD_PLANS].insert_many([_plan("p1"), _plan("p2")])
    db["calibration_plans"].insert_one(_plan("p3"))
    compare = renames._compare_records
    calls: list[int] = []

    def expiring(*args: Any) -> Any:
        calls.append(1)
        result = compare(*args)
        # Listed as missing, then deleted by the TTL index before it is copied.
        if len(calls) == 2:
            assert result == (["id-p1", "id-p2"], [])
            db[OLD_PLANS].delete_one({"plan_id": "p1"})
        return result

    monkeypatch.setattr(renames, "_compare_records", expiring)

    stats = migrate_rename_calibration_run_collections(db, dry_run=False)

    assert stats["collections"][OLD_PLANS]["moved"] == 1
    assert [plan["plan_id"] for plan in _contents(db)["calibration_plans"]] == ["p2", "p3"]
    assert OLD_PLANS not in db.list_collection_names()


def test_a_merge_leaves_expired_plans_behind(db: Database[Any]) -> None:
    """The new collection's TTL index may delete a copy first, which is not a lost record."""
    now = datetime.now(UTC).replace(microsecond=0)
    db[OLD_PLANS].insert_many(
        [
            _plan("expired", delete_after=now - timedelta(minutes=1)),
            _plan("valid", delete_after=now + timedelta(days=1)),
        ]
    )
    db["calibration_plans"].insert_one(_plan("p3"))

    migrate_rename_calibration_run_collections(db, dry_run=False)

    assert [plan["plan_id"] for plan in _contents(db)["calibration_plans"]] == ["p3", "valid"]
