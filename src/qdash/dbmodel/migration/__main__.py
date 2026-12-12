"""Command-line entry point: ``python -m qdash.dbmodel.migration``."""

import argparse
import logging
import os

from qdash.dbmodel.migration import (
    migrate_backfill_forum_thread_numbers,
    migrate_backfill_user_id,
    migrate_fix_invalid_fidelity,
    migrate_forum_status,
    migrate_import_user_flows,
    migrate_legacy_target_notes_to_comments,
    migrate_metric_notes_to_latest_cooldown_target_notes,
    migrate_metric_notes_to_target_notes,
    migrate_prepare_run_scope,
    migrate_remove_best_data,
    migrate_remove_coupling_from_qubit,
    migrate_remove_node_edge_info,
    migrate_rename_database,
    migrate_slim_execution_history,
    run_pending_migrations_from_environment,
)
from qdash.dbmodel.migration.common import _get_mongo_client

logger = logging.getLogger("qdash.dbmodel.migration")


def main() -> None:
    """Parse the command line and run the selected migration."""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

    parser = argparse.ArgumentParser(description="Database migrations")
    subparsers = parser.add_subparsers(dest="command", help="Migration commands")

    run_parser = subparsers.add_parser(
        "run",
        help="Run all pending versioned migrations in order",
    )
    run_parser.add_argument(
        "--execute",
        action="store_true",
        help="Actually execute the migrations (default is dry-run)",
    )
    run_parser.add_argument(
        "--allow-missing-artifacts",
        action="store_true",
        help="Mark missing legacy calibration artifacts as reviewed",
    )

    # fix-invalid-fidelity migration
    fix_fidelity_parser = subparsers.add_parser(
        "fix-invalid-fidelity",
        help="Mark task results with fidelity > 100% as failed",
    )
    fix_fidelity_parser.add_argument(
        "--execute",
        action="store_true",
        help="Actually execute the migration (default is dry-run)",
    )

    # remove-best-data migration
    remove_best_data_parser = subparsers.add_parser(
        "remove-best-data",
        help="Remove best_data field from qubit and coupling collections",
    )
    remove_best_data_parser.add_argument(
        "--execute",
        action="store_true",
        help="Actually execute the migration (default is dry-run)",
    )

    # rename-database migration
    rename_db_parser = subparsers.add_parser(
        "rename-database",
        help="Copy all collections from source database to target database",
    )
    rename_db_parser.add_argument(
        "--from",
        dest="source_db",
        required=True,
        help="Source database name (e.g., 'qubex')",
    )
    rename_db_parser.add_argument(
        "--to",
        dest="target_db",
        required=True,
        help="Target database name (e.g., 'qdash')",
    )
    rename_db_parser.add_argument(
        "--execute",
        action="store_true",
        help="Actually execute the migration (default is dry-run)",
    )

    # slim-execution-history migration
    slim_history_parser = subparsers.add_parser(
        "slim-execution-history",
        help="Remove task_results and calib_data from execution_history (for 256+ qubit support)",
    )
    slim_history_parser.add_argument(
        "--execute",
        action="store_true",
        help="Actually execute the migration (default is dry-run)",
    )

    # remove-node-edge-info migration
    remove_node_edge_parser = subparsers.add_parser(
        "remove-node-edge-info",
        help="Remove deprecated node_info and edge_info fields from qubit/coupling collections",
    )
    remove_node_edge_parser.add_argument(
        "--execute",
        action="store_true",
        help="Actually execute the migration (default is dry-run)",
    )

    # remove-coupling-from-qubit migration
    remove_coupling_parser = subparsers.add_parser(
        "remove-coupling-from-qubit",
        help="Remove coupling data incorrectly stored as QubitDocument (seed import bug fix)",
    )
    remove_coupling_parser.add_argument(
        "--execute",
        action="store_true",
        help="Actually execute the migration (default is dry-run)",
    )

    # backfill-user-id migration
    backfill_user_id_parser = subparsers.add_parser(
        "backfill-user-id",
        help="Backfill user.user_id and denormalized relationship user_id fields",
    )
    backfill_user_id_parser.add_argument(
        "--execute",
        action="store_true",
        help="Actually execute the migration (default is dry-run)",
    )

    metric_notes_parser = subparsers.add_parser(
        "metric-notes-to-target-notes",
        help="Append existing per-metric dashboard notes to target-level pinned summaries",
    )
    metric_notes_parser.add_argument(
        "--execute",
        action="store_true",
        help="Actually execute the migration (default is dry-run)",
    )

    latest_cd_metric_notes_parser = subparsers.add_parser(
        "metric-notes-to-latest-cooldown-target-notes",
        help=(
            "Append existing per-metric dashboard notes to each target's latest "
            "cool-down pinned summary"
        ),
    )
    latest_cd_metric_notes_parser.add_argument(
        "--execute",
        action="store_true",
        help="Actually execute the migration (default is dry-run)",
    )
    latest_cd_metric_notes_parser.add_argument(
        "--delete-source",
        action="store_true",
        help="Delete MetricNoteDocument rows after successfully migrating them",
    )

    legacy_target_notes_parser = subparsers.add_parser(
        "legacy-target-notes-to-comments",
        help="Move legacy target summaries into author-tracked note entries",
    )
    legacy_target_notes_parser.add_argument(
        "--execute",
        action="store_true",
        help="Actually execute the migration (default is dry-run)",
    )

    forum_numbers_parser = subparsers.add_parser(
        "backfill-forum-thread-numbers",
        help="Backfill project-scoped #numbers for existing forum threads",
    )
    forum_numbers_parser.add_argument(
        "--execute",
        action="store_true",
        help="Actually execute the migration (default is dry-run)",
    )

    forum_status_parser = subparsers.add_parser(
        "migrate-forum-status",
        help="Migrate forum is_closed and legacy labels to status",
    )
    forum_status_parser.add_argument(
        "--execute",
        action="store_true",
        help="Actually execute the migration (default is dry-run)",
    )

    run_scope_parser = subparsers.add_parser(
        "prepare-run-scope",
        help="Optionally drop the unused unique index of the earlier run scope",
    )
    run_scope_parser.add_argument(
        "--execute",
        action="store_true",
        help="Actually drop the index (default is dry-run)",
    )
    run_scope_parser.add_argument(
        "--writers-quiesced",
        action="store_true",
        help=(
            "State that every API, worker, scheduler, and external client that writes runs is "
            "stopped for the migration, including this release; required with --execute. Not verified."
        ),
    )

    import_user_flows_parser = subparsers.add_parser(
        "import-user-flows",
        help="Store the source of flows saved as files in their flow documents",
    )
    import_user_flows_parser.add_argument(
        "--execute",
        action="store_true",
        help="Actually execute the migration (default is dry-run)",
    )

    project_calibration_parser = subparsers.add_parser(
        "project-scoped-calibration",
        help="Consolidate user-owned calibration data into project-shared state",
    )
    project_calibration_parser.add_argument(
        "--execute",
        action="store_true",
        help="Actually execute the migration (default is dry-run)",
    )
    project_calibration_parser.add_argument(
        "--allow-missing-artifacts",
        action="store_true",
        help="Mark missing legacy execution artifacts as reviewed in the migration report",
    )

    args = parser.parse_args()

    if args.command == "run":
        stats = run_pending_migrations_from_environment(
            dry_run=not args.execute,
            allow_missing_artifacts=args.allow_missing_artifacts,
        )
        logger.info("Migration run complete: %s", stats)
    elif args.command == "prepare-run-scope":
        client = _get_mongo_client()
        try:
            stats = migrate_prepare_run_scope(
                client[os.getenv("MONGO_DB_NAME", "qdash")],
                dry_run=not args.execute,
                writers_quiesced=args.writers_quiesced,
            )
        finally:
            client.close()
        logger.info("Migration complete: %s", stats)
    elif args.command == "fix-invalid-fidelity":
        from qdash.dbmodel.initialize import initialize

        initialize()
        stats = migrate_fix_invalid_fidelity(dry_run=not args.execute)
        logger.info("Migration complete: %s", stats)
    elif args.command == "remove-best-data":
        from qdash.dbmodel.initialize import initialize

        initialize()
        stats = migrate_remove_best_data(dry_run=not args.execute)
        logger.info("Migration complete: %s", stats)
    elif args.command == "rename-database":
        stats = migrate_rename_database(
            source_db=args.source_db,
            target_db=args.target_db,
            dry_run=not args.execute,
        )
        logger.info("Migration complete: %s", stats)
    elif args.command == "slim-execution-history":
        from qdash.dbmodel.initialize import initialize

        initialize()
        stats = migrate_slim_execution_history(dry_run=not args.execute)
        logger.info("Migration complete: %s", stats)
    elif args.command == "remove-node-edge-info":
        from qdash.dbmodel.initialize import initialize

        initialize()
        stats = migrate_remove_node_edge_info(dry_run=not args.execute)
        logger.info("Migration complete: %s", stats)
    elif args.command == "remove-coupling-from-qubit":
        from qdash.dbmodel.initialize import initialize

        initialize()
        stats = migrate_remove_coupling_from_qubit(dry_run=not args.execute)
        logger.info("Migration complete: %s", stats)
    elif args.command == "backfill-user-id":
        from qdash.dbmodel.initialize import initialize

        initialize()
        stats = migrate_backfill_user_id(dry_run=not args.execute)
        logger.info("Migration complete: %s", stats)
    elif args.command == "metric-notes-to-target-notes":
        from qdash.dbmodel.initialize import initialize

        initialize()
        stats = migrate_metric_notes_to_target_notes(dry_run=not args.execute)
        logger.info("Migration complete: %s", stats)
    elif args.command == "metric-notes-to-latest-cooldown-target-notes":
        from qdash.dbmodel.initialize import initialize

        initialize()
        stats = migrate_metric_notes_to_latest_cooldown_target_notes(
            dry_run=not args.execute,
            delete_source=args.delete_source,
        )
        logger.info("Migration complete: %s", stats)
    elif args.command == "legacy-target-notes-to-comments":
        from qdash.dbmodel.initialize import initialize

        initialize()
        stats = migrate_legacy_target_notes_to_comments(dry_run=not args.execute)
        logger.info("Migration complete: %s", stats)
    elif args.command == "backfill-forum-thread-numbers":
        from qdash.dbmodel.initialize import initialize

        initialize()
        stats = migrate_backfill_forum_thread_numbers(dry_run=not args.execute)
        logger.info("Migration complete: %s", stats)
    elif args.command == "migrate-forum-status":
        from qdash.dbmodel.initialize import initialize

        initialize()
        stats = migrate_forum_status(dry_run=not args.execute)
        logger.info("Migration complete: %s", stats)
    elif args.command == "import-user-flows":
        client = _get_mongo_client()
        try:
            stats = migrate_import_user_flows(
                client[os.getenv("MONGO_DB_NAME", "qdash")], dry_run=not args.execute
            )
        finally:
            client.close()
        logger.info("Migration complete: %s", stats)
    elif args.command == "project-scoped-calibration":
        from qdash.dbmodel.project_calibration_migration import run_from_environment

        stats = run_from_environment(
            dry_run=not args.execute,
            allow_missing_artifacts=args.allow_missing_artifacts,
        )
        logger.info("Migration complete: %s", stats)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
