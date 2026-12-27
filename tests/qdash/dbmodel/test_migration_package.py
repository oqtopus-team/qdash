"""Contract tests for the ``qdash.dbmodel.migration`` package layout and CLI."""

import importlib

import pytest

import qdash.dbmodel.migration as migration
from qdash.dbmodel.migration.__main__ import main

# Every name the former single-module ``qdash.dbmodel.migration`` exposed publicly.
_LEGACY_PUBLIC_NAMES = (
    "AGENT_CAMPAIGN_COMMITS_COLLECTION",
    "AGENT_CANDIDATE_SET_COMMITS_COLLECTION",
    "BATCH_SIZE",
    "DATABASE_MIGRATIONS",
    "IMPORT_USER_FLOWS_MIGRATION_ID",
    "MIGRATED_METRIC_NOTES_MARKER",
    "MIGRATED_METRIC_NOTES_TO_LATEST_CD_MARKER",
    "MIGRATION_LOCK_LEASE",
    "RENAME_AGENT_CANDIDATE_SET_COMMITS_MIGRATION_ID",
    "RENAME_CALIBRATION_RUN_COLLECTIONS_MIGRATION_ID",
    "RENAME_CHECK_CHEVRON_MIGRATION_ID",
    "RENAME_CHECK_EF_CHEVRON_MIGRATION_ID",
    "RENAME_QUEL3_CAPTURE_DELAY_MIGRATION_ID",
    "USER_ID_FIELD_MIGRATIONS",
    "DatabaseMigration",
    "MigrationError",
    "migrate_backfill_forum_thread_numbers",
    "migrate_backfill_user_id",
    "migrate_fix_invalid_fidelity",
    "migrate_forum_status",
    "migrate_import_user_flows",
    "migrate_legacy_target_notes_to_comments",
    "migrate_metric_notes_to_latest_cooldown_target_notes",
    "migrate_metric_notes_to_target_notes",
    "migrate_prepare_run_scope",
    "migrate_remove_best_data",
    "migrate_remove_coupling_from_qubit",
    "migrate_remove_node_edge_info",
    "migrate_rename_agent_candidate_set_commits",
    "migrate_rename_calibration_run_collections",
    "migrate_rename_check_chevron",
    "migrate_rename_check_ef_chevron",
    "migrate_rename_database",
    "migrate_rename_quel3_capture_delay_ns",
    "migrate_slim_execution_history",
    "run_pending_database_migrations",
    "run_pending_migrations_from_environment",
)


def test_package_reexports_every_legacy_public_name() -> None:
    assert sorted(migration.__all__) == sorted(_LEGACY_PUBLIC_NAMES)
    for name in _LEGACY_PUBLIC_NAMES:
        assert hasattr(migration, name), name
    assert callable(migration._get_mongo_client)


def test_versioned_migrations_keep_their_declared_order() -> None:
    assert [migration_id for migration_id, _ in migration.DATABASE_MIGRATIONS] == [
        migration.RENAME_CHECK_CHEVRON_MIGRATION_ID,
        migration.RENAME_CHECK_EF_CHEVRON_MIGRATION_ID,
        migration.RENAME_AGENT_CANDIDATE_SET_COMMITS_MIGRATION_ID,
        migration.IMPORT_USER_FLOWS_MIGRATION_ID,
        migration.RENAME_QUEL3_CAPTURE_DELAY_MIGRATION_ID,
        migration.RENAME_CALIBRATION_RUN_COLLECTIONS_MIGRATION_ID,
    ]


def test_submodules_share_one_migration_error() -> None:
    for name in ("forum", "run_scope", "runner", "database"):
        submodule = importlib.import_module(f"qdash.dbmodel.migration.{name}")
        assert submodule.MigrationError is migration.MigrationError


@pytest.mark.parametrize(
    "command",
    [
        "run",
        "prepare-run-scope",
        "fix-invalid-fidelity",
        "remove-best-data",
        "rename-database",
        "slim-execution-history",
        "remove-node-edge-info",
        "remove-coupling-from-qubit",
        "backfill-user-id",
        "metric-notes-to-target-notes",
        "metric-notes-to-latest-cooldown-target-notes",
        "legacy-target-notes-to-comments",
        "backfill-forum-thread-numbers",
        "migrate-forum-status",
        "import-user-flows",
        "project-scoped-calibration",
    ],
)
def test_cli_registers_every_subcommand(
    command: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.argv", ["qdash.dbmodel.migration", command, "--help"])
    with pytest.raises(SystemExit) as exc_info:
        main()
    assert exc_info.value.code == 0
    assert command in capsys.readouterr().out


def test_cli_without_a_command_prints_help(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.argv", ["qdash.dbmodel.migration"])
    main()
    assert "Database migrations" in capsys.readouterr().out
