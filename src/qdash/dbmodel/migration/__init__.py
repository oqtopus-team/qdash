"""Database migration utilities.

Run migrations with:
    python -m qdash.dbmodel.migration fix-invalid-fidelity          # dry-run
    python -m qdash.dbmodel.migration fix-invalid-fidelity --execute  # execute

    python -m qdash.dbmodel.migration remove-best-data          # dry-run
    python -m qdash.dbmodel.migration remove-best-data --execute  # execute

    python -m qdash.dbmodel.migration rename-database --from qubex --to qdash  # dry-run
    python -m qdash.dbmodel.migration rename-database --from qubex --to qdash --execute

    python -m qdash.dbmodel.migration slim-execution-history          # dry-run
    python -m qdash.dbmodel.migration slim-execution-history --execute  # execute

    python -m qdash.dbmodel.migration remove-node-edge-info          # dry-run
    python -m qdash.dbmodel.migration remove-node-edge-info --execute  # execute

    python -m qdash.dbmodel.migration remove-coupling-from-qubit          # dry-run
    python -m qdash.dbmodel.migration remove-coupling-from-qubit --execute  # execute

    python -m qdash.dbmodel.migration backfill-user-id          # dry-run
    python -m qdash.dbmodel.migration backfill-user-id --execute  # execute

    python -m qdash.dbmodel.migration metric-notes-to-target-notes          # dry-run
    python -m qdash.dbmodel.migration metric-notes-to-target-notes --execute  # execute

    python -m qdash.dbmodel.migration metric-notes-to-latest-cooldown-target-notes          # dry-run
    python -m qdash.dbmodel.migration metric-notes-to-latest-cooldown-target-notes --execute  # execute
    python -m qdash.dbmodel.migration metric-notes-to-latest-cooldown-target-notes --execute --delete-source  # migrate then delete source metric notes

    python -m qdash.dbmodel.migration legacy-target-notes-to-comments          # dry-run
    python -m qdash.dbmodel.migration legacy-target-notes-to-comments --execute  # execute

    python -m qdash.dbmodel.migration backfill-forum-thread-numbers          # dry-run
    python -m qdash.dbmodel.migration backfill-forum-thread-numbers --execute  # execute

    python -m qdash.dbmodel.migration migrate-forum-status          # dry-run
    python -m qdash.dbmodel.migration migrate-forum-status --execute  # execute

    python -m qdash.dbmodel.migration prepare-run-scope          # dry-run (optional cleanup)
    python -m qdash.dbmodel.migration prepare-run-scope --execute --writers-quiesced

    python -m qdash.dbmodel.migration import-user-flows          # dry-run
    python -m qdash.dbmodel.migration import-user-flows --execute  # execute (outside the ledger)

    python -m qdash.dbmodel.migration run          # dry-run all pending migrations
    python -m qdash.dbmodel.migration run --execute  # execute all pending migrations
"""

from qdash.dbmodel.migration.capture_delay import (
    RENAME_QUEL3_CAPTURE_DELAY_MIGRATION_ID,
    migrate_rename_quel3_capture_delay_ns,
)
from qdash.dbmodel.migration.cleanup import (
    migrate_fix_invalid_fidelity,
    migrate_remove_best_data,
    migrate_remove_coupling_from_qubit,
    migrate_remove_node_edge_info,
    migrate_slim_execution_history,
)
from qdash.dbmodel.migration.common import (
    BATCH_SIZE,
    MIGRATION_LOCK_LEASE,
    DatabaseMigration,
    MigrationError,
)
from qdash.dbmodel.migration.common import _get_mongo_client as _get_mongo_client
from qdash.dbmodel.migration.database import migrate_rename_database
from qdash.dbmodel.migration.forum import (
    migrate_backfill_forum_thread_numbers,
    migrate_forum_status,
)
from qdash.dbmodel.migration.notes import (
    MIGRATED_METRIC_NOTES_MARKER,
    MIGRATED_METRIC_NOTES_TO_LATEST_CD_MARKER,
    migrate_legacy_target_notes_to_comments,
    migrate_metric_notes_to_latest_cooldown_target_notes,
    migrate_metric_notes_to_target_notes,
)
from qdash.dbmodel.migration.renames import (
    AGENT_CAMPAIGN_COMMITS_COLLECTION,
    AGENT_CANDIDATE_SET_COMMITS_COLLECTION,
    RENAME_AGENT_CANDIDATE_SET_COMMITS_MIGRATION_ID,
    RENAME_CALIBRATION_RUN_COLLECTIONS_MIGRATION_ID,
    RENAME_CHECK_CHEVRON_MIGRATION_ID,
    RENAME_CHECK_EF_CHEVRON_MIGRATION_ID,
    migrate_rename_agent_candidate_set_commits,
    migrate_rename_calibration_run_collections,
    migrate_rename_check_chevron,
    migrate_rename_check_ef_chevron,
)
from qdash.dbmodel.migration.run_scope import migrate_prepare_run_scope
from qdash.dbmodel.migration.runner import (
    DATABASE_MIGRATIONS,
    run_pending_database_migrations,
    run_pending_migrations_from_environment,
)
from qdash.dbmodel.migration.user_flows import (
    IMPORT_USER_FLOWS_MIGRATION_ID,
    migrate_import_user_flows,
)
from qdash.dbmodel.migration.users import USER_ID_FIELD_MIGRATIONS, migrate_backfill_user_id

__all__ = [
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
]
