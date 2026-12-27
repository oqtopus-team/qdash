"""Importing the sources of flows saved as files into their flow documents."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from qdash.dbmodel.migration import (
    IMPORT_USER_FLOWS_MIGRATION_ID,
    migrate_import_user_flows,
    run_pending_database_migrations,
)
from qdash.dbmodel.migration.user_flows import LEGACY_USER_FLOW_ROOTS, find_legacy_flow_source

if TYPE_CHECKING:
    from pathlib import Path

    from pymongo.database import Database

SOURCE = "from prefect import flow\n\n\n@flow\ndef my_flow():\n    pass\n"
CONTAINER_PATH = "/app/qdash/workflow/user_flows/project-1/my_flow.py"


@pytest.fixture
def legacy_root(tmp_path: Path) -> Path:
    root = tmp_path / "user_flows"
    (root / "project-1").mkdir(parents=True)
    (root / "project-1" / "my_flow.py").write_text(SOURCE, encoding="utf-8")
    return root


def _insert(database: Database[Any], name: str = "my_flow", **fields: Any) -> None:
    document = {
        "project_id": "project-1",
        "name": name,
        "username": "alice",
        "chip_id": "chip-1",
        "flow_function_name": name,
        "file_path": CONTAINER_PATH,
        **fields,
    }
    database["flows"].insert_one(document)


def _flow(database: Database[Any], name: str = "my_flow") -> dict[str, Any]:
    found = database["flows"].find_one({"project_id": "project-1", "name": name})
    assert found is not None
    return found


def test_the_container_path_is_read_from_a_legacy_root(
    init_db: Database[Any], legacy_root: Path
) -> None:
    _insert(init_db)

    stats = migrate_import_user_flows(init_db, dry_run=False, roots=[legacy_root])

    assert stats["migrated"] == 1
    assert stats["files_missing"] == 0
    flow = _flow(init_db)
    assert flow["code"] == SOURCE
    assert flow["file_path"] == "project-1/my_flow.py"
    # The legacy file stays where it was; nothing is moved.
    assert (legacy_root / "project-1" / "my_flow.py").exists()


def test_the_compose_source_mount_is_a_default_legacy_root() -> None:
    """deploy/compose.build.yaml mounts src/qdash only at /app/source/qdash once the API runs a wheel."""
    assert [root.as_posix() for root in LEGACY_USER_FLOW_ROOTS] == [
        "/app/qdash/workflow/user_flows",
        "/app/source/qdash/workflow/user_flows",
        "src/qdash/workflow/user_flows",
    ]


def test_a_container_path_is_found_under_the_source_mount(
    legacy_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A flow stored as /app/qdash/... is read from the mount at /app/source/qdash."""
    missing = legacy_root.parent / "app-qdash" / "user_flows"
    monkeypatch.setattr(
        "qdash.dbmodel.migration.user_flows.LEGACY_USER_FLOW_ROOTS", (missing, legacy_root)
    )

    found = find_legacy_flow_source(CONTAINER_PATH)

    assert found == (legacy_root / "project-1" / "my_flow.py").resolve()


def test_a_host_path_is_read_where_it_was_saved(init_db: Database[Any], legacy_root: Path) -> None:
    _insert(init_db, file_path=str(legacy_root / "project-1" / "my_flow.py"))

    stats = migrate_import_user_flows(init_db, dry_run=False)

    assert stats["migrated"] == 1
    assert _flow(init_db)["code"] == SOURCE


def test_a_dry_run_writes_nothing(init_db: Database[Any], legacy_root: Path) -> None:
    _insert(init_db)

    stats = migrate_import_user_flows(init_db, dry_run=True, roots=[legacy_root])

    assert stats["migrated"] == 1
    assert "code" not in _flow(init_db)


def test_a_repeated_run_changes_nothing(init_db: Database[Any], legacy_root: Path) -> None:
    _insert(init_db)
    migrate_import_user_flows(init_db, dry_run=False, roots=[legacy_root])
    (legacy_root / "project-1" / "my_flow.py").write_text("# changed on disk\n")

    stats = migrate_import_user_flows(init_db, dry_run=False, roots=[legacy_root])

    assert stats["migrated"] == 0
    assert stats["already_migrated"] == 1
    assert _flow(init_db)["code"] == SOURCE


def test_a_stored_source_is_never_replaced(init_db: Database[Any], legacy_root: Path) -> None:
    _insert(init_db, code="# saved in the editor\n")

    stats = migrate_import_user_flows(init_db, dry_run=False, roots=[legacy_root])

    assert stats == {"migrated": 0, "already_migrated": 1, "files_missing": 0, "missing": []}
    assert _flow(init_db)["code"] == "# saved in the editor\n"


def test_a_missing_file_is_counted_and_the_flow_left_as_it_was(
    init_db: Database[Any], legacy_root: Path
) -> None:
    _insert(init_db, name="gone", file_path="/app/qdash/workflow/user_flows/project-1/gone.py")

    stats = migrate_import_user_flows(init_db, dry_run=False, roots=[legacy_root])

    assert stats["files_missing"] == 1
    assert stats["missing"] == ["project-1/gone"]
    flow = _flow(init_db, "gone")
    assert "code" not in flow
    assert flow["file_path"] == "/app/qdash/workflow/user_flows/project-1/gone.py"


def test_a_symlink_out_of_the_legacy_root_is_not_read(
    init_db: Database[Any], legacy_root: Path, tmp_path: Path
) -> None:
    secret = tmp_path / "secret.py"
    secret.write_text("TOKEN = 'x'\n", encoding="utf-8")
    (legacy_root / "project-1" / "leak.py").symlink_to(secret)
    _insert(init_db, name="leak", file_path="/app/qdash/workflow/user_flows/project-1/leak.py")

    stats = migrate_import_user_flows(init_db, dry_run=False, roots=[legacy_root])

    assert stats["files_missing"] == 1
    assert "code" not in _flow(init_db, "leak")


def test_a_symlink_inside_the_legacy_root_is_read(legacy_root: Path) -> None:
    (legacy_root / "project-1" / "alias.py").symlink_to(legacy_root / "project-1" / "my_flow.py")

    found = find_legacy_flow_source(CONTAINER_PATH.replace("my_flow", "alias"), [legacy_root])

    assert found == (legacy_root / "project-1" / "my_flow.py").resolve()


@pytest.mark.parametrize(
    "file_path",
    [
        "/app/qdash/workflow/user_flows/project-1",
        "/app/qdash/workflow/user_flows/project-1/../../secret.py",
        "/app/qdash/workflow/other/project-1/my_flow.py",
        "user_flows",
    ],
    ids=["directory", "dot-dot", "outside-user-flows", "root-only"],
)
def test_paths_that_name_no_regular_file_in_a_root_are_rejected(
    legacy_root: Path, file_path: str
) -> None:
    assert find_legacy_flow_source(file_path, [legacy_root]) is None


def test_the_migration_runs_once_through_the_ledger(
    init_db: Database[Any], monkeypatch: pytest.MonkeyPatch, legacy_root: Path
) -> None:
    monkeypatch.setattr("qdash.dbmodel.migration.user_flows.LEGACY_USER_FLOW_ROOTS", (legacy_root,))
    _insert(init_db)

    first = run_pending_database_migrations(init_db, dry_run=False)
    second = run_pending_database_migrations(init_db, dry_run=False)

    assert first[IMPORT_USER_FLOWS_MIGRATION_ID]["stats"]["migrated"] == 1
    assert second[IMPORT_USER_FLOWS_MIGRATION_ID] == {
        "migration_id": IMPORT_USER_FLOWS_MIGRATION_ID,
        "already_completed": True,
    }
    assert _flow(init_db)["code"] == SOURCE


def _ledger(database: Database[Any]) -> dict[str, Any]:
    entry = database["migration_ledger"].find_one({"migration_id": IMPORT_USER_FLOWS_MIGRATION_ID})
    assert entry is not None
    return entry


def test_a_run_with_missing_files_stays_retryable_until_they_are_readable(
    init_db: Database[Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path / "user_flows"
    monkeypatch.setattr("qdash.dbmodel.migration.user_flows.LEGACY_USER_FLOW_ROOTS", (root,))
    _insert(init_db, file_path=str(root / "project-1" / "my_flow.py"))

    first = run_pending_database_migrations(init_db, dry_run=False)

    assert first[IMPORT_USER_FLOWS_MIGRATION_ID]["incomplete"] is True
    assert first[IMPORT_USER_FLOWS_MIGRATION_ID]["stats"]["files_missing"] == 1
    entry = _ledger(init_db)
    assert entry["status"] == "incomplete"
    assert "completed_at" not in entry
    assert "code" not in _flow(init_db)

    (root / "project-1").mkdir(parents=True)
    (root / "project-1" / "my_flow.py").write_text(SOURCE, encoding="utf-8")
    second = run_pending_database_migrations(init_db, dry_run=False)

    assert "incomplete" not in second[IMPORT_USER_FLOWS_MIGRATION_ID]
    assert second[IMPORT_USER_FLOWS_MIGRATION_ID]["stats"]["migrated"] == 1
    entry = _ledger(init_db)
    assert entry["status"] == "completed"
    assert "completed_at" in entry
    assert _flow(init_db)["code"] == SOURCE


def test_a_run_without_missing_files_is_completed_and_then_skipped(
    init_db: Database[Any], monkeypatch: pytest.MonkeyPatch, legacy_root: Path
) -> None:
    monkeypatch.setattr("qdash.dbmodel.migration.user_flows.LEGACY_USER_FLOW_ROOTS", (legacy_root,))
    _insert(init_db)

    first = run_pending_database_migrations(init_db, dry_run=False)
    assert first[IMPORT_USER_FLOWS_MIGRATION_ID]["stats"]["files_missing"] == 0
    assert _ledger(init_db)["status"] == "completed"

    second = run_pending_database_migrations(init_db, dry_run=False)
    assert second[IMPORT_USER_FLOWS_MIGRATION_ID]["already_completed"] is True


def test_a_completed_record_with_missing_files_runs_again(
    init_db: Database[Any], monkeypatch: pytest.MonkeyPatch, legacy_root: Path
) -> None:
    monkeypatch.setattr("qdash.dbmodel.migration.user_flows.LEGACY_USER_FLOW_ROOTS", (legacy_root,))
    _insert(init_db)
    # An earlier release recorded a run that missed a file as completed.
    init_db["migration_ledger"].insert_one(
        {
            "migration_id": IMPORT_USER_FLOWS_MIGRATION_ID,
            "status": "completed",
            "stats": {"migrated": 0, "files_missing": 1},
        }
    )

    result = run_pending_database_migrations(init_db, dry_run=False)

    assert result[IMPORT_USER_FLOWS_MIGRATION_ID]["already_completed"] is False
    assert result[IMPORT_USER_FLOWS_MIGRATION_ID]["stats"]["files_missing"] == 0
    entry = _ledger(init_db)
    assert entry["status"] == "completed"
    assert entry["stats"]["files_missing"] == 0
    assert _flow(init_db)["code"] == SOURCE
    again = run_pending_database_migrations(init_db, dry_run=False)
    assert again[IMPORT_USER_FLOWS_MIGRATION_ID]["already_completed"] is True


def test_a_completed_record_without_stats_is_still_skipped(init_db: Database[Any]) -> None:
    init_db["migration_ledger"].insert_one(
        {"migration_id": IMPORT_USER_FLOWS_MIGRATION_ID, "status": "completed"}
    )

    result = run_pending_database_migrations(init_db, dry_run=False)

    assert result[IMPORT_USER_FLOWS_MIGRATION_ID] == {
        "migration_id": IMPORT_USER_FLOWS_MIGRATION_ID,
        "already_completed": True,
    }
