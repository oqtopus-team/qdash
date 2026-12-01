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

    python -m qdash.dbmodel.migration run          # dry-run all pending migrations
    python -m qdash.dbmodel.migration run --execute  # execute all pending migrations
"""

import logging
import os
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any

from pymongo import ASCENDING, MongoClient, ReturnDocument
from pymongo.database import Database
from pymongo.errors import DuplicateKeyError, OperationFailure

logger = logging.getLogger(__name__)

# Constants for migration safety
BATCH_SIZE = 1000  # Process documents in batches for memory efficiency
MIGRATION_LOCK_LEASE = timedelta(minutes=30)
RENAME_CHECK_CHEVRON_MIGRATION_ID = "rename-check-chevron-to-adaptive-v1"
RENAME_CHECK_EF_CHEVRON_MIGRATION_ID = "rename-check-ef-chevron-to-adaptive-v1"
RENAME_AGENT_CANDIDATE_SET_COMMITS_MIGRATION_ID = (
    "rename-agent-campaign-commits-to-candidate-set-v1"
)
AGENT_CAMPAIGN_COMMITS_COLLECTION = "agent_campaign_commits"
AGENT_CANDIDATE_SET_COMMITS_COLLECTION = "agent_candidate_set_commits"

_TASK_NAME_HISTORY_FIELDS: tuple[tuple[str, str], ...] = (
    ("task_result_history", "name"),
    ("parameter_versions", "task_name"),
    ("provenance_activities", "task_name"),
    ("issue_knowledge", "task_name"),
    ("note_event", "extra.task_name"),
    ("agent_candidate_commits", "task_name"),
    ("agent_actions", "task_name"),
)

DatabaseMigration = Callable[[Database[Any], bool], dict[str, Any]]

USER_ID_FIELD_MIGRATIONS = {
    "project": [("owner_username", "owner_user_id")],
    "project_membership": [
        ("username", "user_id"),
        ("invited_by", "invited_by_user_id"),
    ],
    "notification": [
        ("recipient_username", "recipient_user_id"),
        ("actor_username", "actor_user_id"),
    ],
    "note_event": [("actor", "actor_user_id")],
    "cooldown_wiring_event": [("actor", "actor_user_id")],
    "forum_post": [("username", "user_id")],
    "issue": [("username", "user_id")],
    "issue_knowledge": [("reviewed_by", "reviewed_by_user_id")],
    "backend": [("username", "user_id")],
    "task": [("username", "user_id")],
    "tag": [("username", "user_id")],
    "flows": [("username", "user_id")],
    "execution_history": [("username", "user_id")],
    "execution_counter": [("username", "user_id")],
    "chip": [("username", "user_id")],
    "chip_history": [("username", "user_id")],
    "qubit": [("username", "user_id")],
    "qubit_history": [("username", "user_id")],
    "coupling": [("username", "user_id")],
    "coupling_history": [("username", "user_id")],
    "calibration_note": [("username", "user_id")],
    "task_result_history": [
        ("username", "user_id"),
        ("excluded_by", "excluded_by_user_id"),
    ],
}


class MigrationError(Exception):
    """Raised when migration encounters an unrecoverable error."""


MIGRATED_METRIC_NOTES_MARKER = "<!-- qdash:migrated-metric-notes -->"
MIGRATED_METRIC_NOTES_TO_LATEST_CD_MARKER = (
    "<!-- qdash:migrated-metric-notes-to-latest-cooldown -->"
)


def _format_migrated_metric_note_section(
    notes: list[Any],
    *,
    marker: str = MIGRATED_METRIC_NOTES_MARKER,
    title: str = "Legacy metric notes",
) -> str:
    """Render metric notes as a compact target summary appendix."""
    lines = [marker, f"## {title}"]
    for note in notes:
        updated_at = note.note.updated_at.isoformat() if note.note.updated_at else "unknown time"
        updated_by = note.note.updated_by or "unknown user"
        scope = note.scope_key or note.scope_type or "unknown scope"
        content = (note.note.content or "").strip()
        if not content:
            continue
        lines.extend(
            [
                "",
                f"### {note.metric_key}",
                f"- Scope: `{scope}`",
                f"- Last edited: {updated_by} at {updated_at}",
                "",
                content,
            ]
        )
    return "\n".join(lines).strip()


def _merge_migrated_metric_notes(
    existing_content: str,
    section: str,
    *,
    marker: str = MIGRATED_METRIC_NOTES_MARKER,
) -> tuple[str, bool]:
    """Append migrated metric notes unless this target was already migrated."""
    existing_content = (existing_content or "").strip()
    if not section or marker in existing_content:
        return existing_content, False
    if not existing_content:
        return section, True
    return f"{existing_content}\n\n---\n\n{section}", True


def _latest_cooldown_for_chip(*, project_id: str, chip_id: str) -> Any | None:
    """Return the current or most recent cool-down containing ``chip_id``."""
    from qdash.dbmodel.chip import ChipDocument
    from qdash.dbmodel.cooldown import CooldownDocument

    chip = ChipDocument.find_one(
        ChipDocument.project_id == project_id,
        ChipDocument.chip_id == chip_id,
    ).run()
    current_cooldown_id = getattr(chip, "current_cooldown_id", None)
    if current_cooldown_id:
        current = CooldownDocument.find_one(
            {
                "project_id": project_id,
                "cooldown_id": current_cooldown_id,
                "chip_ids": chip_id,
            }
        ).run()
        if current is not None:
            return current

    cooldowns: list[CooldownDocument] = list(
        CooldownDocument.find(
            {
                "project_id": project_id,
                "chip_ids": chip_id,
            }
        ).run()
    )
    if not cooldowns:
        return None
    return max(cooldowns, key=lambda cooldown: cooldown.started_at)


def _legacy_target_note_comment_id(*, source: str, target_type: str, scope_key: str) -> str:
    return f"legacy-{source}-{target_type}-{scope_key}"


def migrate_legacy_target_notes_to_comments(dry_run: bool = True) -> dict[str, Any]:
    """Move single target summaries into author-tracked target note comments.

    Legacy target summaries lived either on ``QubitDocument.note`` /
    ``CouplingDocument.note`` or in ``TargetNoteDocument.note``. The dashboard now
    treats the target summary note as a collection of entries, so this migration
    converts each non-empty single summary into one comment attributed to the
    note's last editor and then clears the single-summary field.
    """
    from qdash.common.utils.datetime import now
    from qdash.datamodel.note import NoteCommentModel, NoteModel
    from qdash.dbmodel.coupling import CouplingDocument
    from qdash.dbmodel.qubit import QubitDocument
    from qdash.dbmodel.target_note import TargetNoteDocument

    current_time = now()
    stats: dict[str, Any] = {
        "legacy_notes_found": 0,
        "comments_created": 0,
        "comments_relocated": 0,
        "notes_cleared": 0,
        "notes_skipped_already_migrated": 0,
        "targets": [],
    }

    def add_comment(
        *,
        target_note: Any,
        note: Any,
        source: str,
        target_info: dict[str, Any],
    ) -> bool:
        content = (note.content or "").strip()
        if not content:
            return False
        comment_id = _legacy_target_note_comment_id(
            source=source,
            target_type=target_note.target_type,
            scope_key=target_note.scope_key,
        )
        created_by = note.updated_by or "migration"
        if any(comment.comment_id == comment_id for comment in target_note.comments) or any(
            (comment.content or "").strip() == content and comment.created_by == created_by
            for comment in target_note.comments
        ):
            stats["notes_skipped_already_migrated"] += 1
            target_info["action"] = "already_migrated"
            return True
        created_at = note.updated_at or current_time
        if not dry_run:
            target_note.comments.append(
                NoteCommentModel(
                    comment_id=comment_id,
                    content=content,
                    created_by=created_by,
                    created_at=created_at,
                    updated_by=created_by,
                    updated_at=None,
                )
            )
        stats["comments_created"] += 1
        target_info["action"] = "dry_run" if dry_run else "migrated"
        return True

    def scope_fields_for_legacy_target(*, project_id: str, chip_id: str) -> dict[str, Any]:
        cooldown = _latest_cooldown_for_chip(project_id=project_id, chip_id=chip_id)
        if cooldown is None:
            return {
                "scope_type": "global",
                "scope_key": "global",
                "cooldown_id": None,
                "scope_started_at": None,
                "scope_ended_at": None,
                "scope_source": "legacy_global",
            }
        return {
            "scope_type": "cooldown",
            "scope_key": f"cooldown:{cooldown.cooldown_id}",
            "cooldown_id": cooldown.cooldown_id,
            "scope_started_at": cooldown.started_at,
            "scope_ended_at": cooldown.ended_at,
            "scope_source": "current_cooldown",
        }

    def get_or_create_target_note(
        *,
        project_id: str,
        chip_id: str,
        target_type: str,
        target_id: str,
        scope_fields: dict[str, Any],
    ) -> Any:
        target_note = TargetNoteDocument.find_one(
            TargetNoteDocument.project_id == project_id,
            TargetNoteDocument.chip_id == chip_id,
            TargetNoteDocument.target_type == target_type,
            TargetNoteDocument.target_id == target_id,
            TargetNoteDocument.scope_key == scope_fields["scope_key"],
        ).run()
        if target_note is not None:
            return target_note
        target_note = TargetNoteDocument(
            project_id=project_id,
            chip_id=chip_id,
            target_type=target_type,
            target_id=target_id,
            note=NoteModel(),
            comments=[],
            **scope_fields,
        )
        if not dry_run:
            target_note.insert()
        return target_note

    target_note_docs = [
        doc
        for doc in TargetNoteDocument.find_all().run()
        if getattr(doc, "note", None) is not None and (doc.note.content or "").strip()
    ]
    for target_note in target_note_docs:
        stats["legacy_notes_found"] += 1
        target_info = {
            "project_id": target_note.project_id,
            "chip_id": target_note.chip_id,
            "target_type": target_note.target_type,
            "target_id": target_note.target_id,
            "scope_key": target_note.scope_key,
            "source": "target_note",
        }
        changed = add_comment(
            target_note=target_note,
            note=target_note.note,
            source="target-note",
            target_info=target_info,
        )
        if changed and not dry_run:
            target_note.note = NoteModel()
            target_note.system_info.update_time()
            target_note.save()
            stats["notes_cleared"] += 1
        stats["targets"].append(target_info)

    for model, target_type, source in (
        (QubitDocument, "qubit", "qubit"),
        (CouplingDocument, "coupling", "coupling"),
    ):
        docs = [
            doc
            for doc in model.find_all().run()
            if getattr(doc, "note", None) is not None and (doc.note.content or "").strip()
        ]
        for doc in docs:
            stats["legacy_notes_found"] += 1
            scope_fields = scope_fields_for_legacy_target(
                project_id=doc.project_id,
                chip_id=doc.chip_id,
            )
            target_note = get_or_create_target_note(
                project_id=doc.project_id,
                chip_id=doc.chip_id,
                target_type=target_type,
                target_id=doc.qid,
                scope_fields=scope_fields,
            )
            target_info = {
                "project_id": doc.project_id,
                "chip_id": doc.chip_id,
                "target_type": target_type,
                "target_id": doc.qid,
                "scope_key": scope_fields["scope_key"],
                "source": source,
            }
            changed = add_comment(
                target_note=target_note,
                note=doc.note,
                source=source,
                target_info=target_info,
            )
            if changed and not dry_run:
                doc.note = NoteModel()
                doc.system_info.update_time()
                doc.save()
                target_note.system_info.update_time()
                target_note.save()
                stats["notes_cleared"] += 1
            stats["targets"].append(target_info)

    for global_note in TargetNoteDocument.find(
        TargetNoteDocument.scope_key == "global",
        TargetNoteDocument.scope_source == "legacy_global",
    ).run():
        scope_fields = scope_fields_for_legacy_target(
            project_id=global_note.project_id,
            chip_id=global_note.chip_id,
        )
        if scope_fields["scope_key"] == "global":
            continue
        migrated_comments = [
            comment
            for comment in global_note.comments
            if comment.comment_id.startswith(
                f"legacy-{global_note.target_type}-{global_note.target_type}-global"
            )
        ]
        if not migrated_comments:
            continue
        target_note = get_or_create_target_note(
            project_id=global_note.project_id,
            chip_id=global_note.chip_id,
            target_type=global_note.target_type,
            target_id=global_note.target_id,
            scope_fields=scope_fields,
        )
        moved = False
        for comment in migrated_comments:
            target_info = {
                "project_id": global_note.project_id,
                "chip_id": global_note.chip_id,
                "target_type": global_note.target_type,
                "target_id": global_note.target_id,
                "scope_key": scope_fields["scope_key"],
                "source": "relocated_global",
            }
            if any(
                (existing.content or "").strip() == (comment.content or "").strip()
                and existing.created_by == comment.created_by
                for existing in target_note.comments
            ):
                target_info["action"] = "already_migrated"
                stats["notes_skipped_already_migrated"] += 1
                stats["targets"].append(target_info)
                continue
            if not dry_run:
                relocated = comment.model_copy(
                    update={
                        "comment_id": _legacy_target_note_comment_id(
                            source=global_note.target_type,
                            target_type=global_note.target_type,
                            scope_key=scope_fields["scope_key"],
                        )
                    }
                )
                target_note.comments.append(relocated)
            moved = True
            stats["comments_relocated"] += 1
            target_info["action"] = "dry_run" if dry_run else "relocated"
            stats["targets"].append(target_info)
        if moved and not dry_run:
            target_note.system_info.update_time()
            target_note.save()
            remaining = [
                comment for comment in global_note.comments if comment not in migrated_comments
            ]
            global_note.comments = remaining
            global_note.system_info.update_time()
            if global_note.comments or (global_note.note.content or "").strip():
                global_note.save()
            else:
                global_note.delete()

    return stats


def migrate_metric_notes_to_target_notes(dry_run: bool = True) -> dict[str, Any]:
    """Copy existing per-metric dashboard notes into target-level pinned summaries.

    The source ``MetricNoteDocument`` rows are preserved. Each target receives one
    appended "Migrated metric notes" section in ``QubitDocument.note`` or
    ``CouplingDocument.note``. The marker keeps the migration idempotent.
    """
    from qdash.common.utils.datetime import now
    from qdash.datamodel.note import NoteModel
    from qdash.dbmodel.coupling import CouplingDocument
    from qdash.dbmodel.metric_note import MetricNoteDocument
    from qdash.dbmodel.qubit import QubitDocument

    metric_notes = [
        note
        for note in MetricNoteDocument.find_all().run()
        if getattr(note, "note", None) is not None and (note.note.content or "").strip()
    ]
    grouped: dict[tuple[str, str, str, str], list[Any]] = {}
    for note in metric_notes:
        key = (note.project_id, note.chip_id, note.target_type, note.target_id)
        grouped.setdefault(key, []).append(note)

    stats: dict[str, Any] = {
        "metric_notes_found": len(metric_notes),
        "targets_found": len(grouped),
        "targets_updated": 0,
        "targets_skipped_already_migrated": 0,
        "targets_missing": 0,
        "targets": [],
    }

    for (project_id, chip_id, target_type, target_id), notes in sorted(grouped.items()):
        notes.sort(
            key=lambda item: (
                item.metric_key,
                item.scope_key,
                item.note.updated_at.isoformat() if item.note.updated_at else "",
            )
        )
        model = QubitDocument if target_type == "qubit" else CouplingDocument
        target_doc = model.find_one(
            model.project_id == project_id,
            model.chip_id == chip_id,
            model.qid == target_id,
        ).run()
        target_info = {
            "project_id": project_id,
            "chip_id": chip_id,
            "target_type": target_type,
            "target_id": target_id,
            "metric_note_count": len(notes),
            "action": "dry_run" if dry_run else "updated",
        }
        if target_doc is None:
            stats["targets_missing"] += 1
            target_info["action"] = "missing_target"
            stats["targets"].append(target_info)
            continue

        existing_note = getattr(target_doc, "note", NoteModel()) or NoteModel()
        section = _format_migrated_metric_note_section(notes)
        merged_content, changed = _merge_migrated_metric_notes(existing_note.content, section)
        if not changed:
            stats["targets_skipped_already_migrated"] += 1
            target_info["action"] = "already_migrated"
            stats["targets"].append(target_info)
            continue

        if not dry_run:
            last_note = max(
                notes,
                key=lambda item: item.note.updated_at or item.system_info.updated_at,
            )
            target_doc.note = NoteModel(
                content=merged_content,
                updated_by=last_note.note.updated_by or "migration",
                updated_at=last_note.note.updated_at or now(),
            )
            target_doc.system_info.update_time()
            target_doc.save()
        stats["targets_updated"] += 1
        stats["targets"].append(target_info)

    return stats


def migrate_metric_notes_to_latest_cooldown_target_notes(
    dry_run: bool = True,
    delete_source: bool = False,
) -> dict[str, Any]:
    """Copy legacy per-metric dashboard notes into latest-CD target summaries.

    This migration intentionally collapses all existing ``MetricNoteDocument`` rows
    for one target into that chip's current or most recent cool-down. The source
    metric notes are preserved; the resulting target note carries each note's
    original scope in the migrated appendix for manual follow-up. When
    ``delete_source`` is true, successfully migrated ``MetricNoteDocument`` rows
    are deleted after the target summary is written.
    """
    from qdash.common.utils.datetime import ensure_timezone, now
    from qdash.datamodel.note import NoteModel
    from qdash.dbmodel.coupling import CouplingDocument
    from qdash.dbmodel.metric_note import MetricNoteDocument
    from qdash.dbmodel.qubit import QubitDocument
    from qdash.dbmodel.target_note import TargetNoteDocument

    metric_notes = [
        note
        for note in MetricNoteDocument.find_all().run()
        if getattr(note, "note", None) is not None and (note.note.content or "").strip()
    ]
    grouped: dict[tuple[str, str, str, str], list[Any]] = {}
    for note in metric_notes:
        key = (note.project_id, note.chip_id, note.target_type, note.target_id)
        grouped.setdefault(key, []).append(note)

    cooldown_cache: dict[tuple[str, str], Any | None] = {}
    stats: dict[str, Any] = {
        "metric_notes_found": len(metric_notes),
        "targets_found": len(grouped),
        "targets_updated": 0,
        "targets_skipped_already_migrated": 0,
        "targets_missing": 0,
        "targets_without_cooldown": 0,
        "metric_notes_deleted": 0,
        "targets": [],
    }

    for (project_id, chip_id, target_type, target_id), notes in sorted(grouped.items()):
        notes.sort(
            key=lambda item: (
                item.metric_key,
                item.scope_key,
                item.note.updated_at.isoformat() if item.note.updated_at else "",
            )
        )
        model = QubitDocument if target_type == "qubit" else CouplingDocument
        target_doc = model.find_one(
            model.project_id == project_id,
            model.chip_id == chip_id,
            model.qid == target_id,
        ).run()
        target_info = {
            "project_id": project_id,
            "chip_id": chip_id,
            "target_type": target_type,
            "target_id": target_id,
            "metric_note_count": len(notes),
            "action": "dry_run" if dry_run else "updated",
        }
        if target_doc is None:
            stats["targets_missing"] += 1
            target_info["action"] = "missing_target"
            stats["targets"].append(target_info)
            continue

        cooldown_key = (project_id, chip_id)
        if cooldown_key not in cooldown_cache:
            cooldown_cache[cooldown_key] = _latest_cooldown_for_chip(
                project_id=project_id,
                chip_id=chip_id,
            )
        cooldown = cooldown_cache[cooldown_key]
        if cooldown is None:
            stats["targets_without_cooldown"] += 1
            target_info["action"] = "missing_cooldown"
            stats["targets"].append(target_info)
            continue

        target_info["cooldown_id"] = cooldown.cooldown_id
        scope_key = f"cooldown:{cooldown.cooldown_id}"
        existing_target_note = TargetNoteDocument.find_one(
            TargetNoteDocument.project_id == project_id,
            TargetNoteDocument.chip_id == chip_id,
            TargetNoteDocument.target_type == target_type,
            TargetNoteDocument.target_id == target_id,
            TargetNoteDocument.scope_key == scope_key,
        ).run()
        existing_note = (
            existing_target_note.note if existing_target_note is not None else NoteModel()
        )
        section = _format_migrated_metric_note_section(
            notes,
            marker=MIGRATED_METRIC_NOTES_TO_LATEST_CD_MARKER,
            title="Migrated legacy metric notes",
        )
        merged_content, changed = _merge_migrated_metric_notes(
            existing_note.content,
            section,
            marker=MIGRATED_METRIC_NOTES_TO_LATEST_CD_MARKER,
        )
        if not changed:
            stats["targets_skipped_already_migrated"] += 1
            target_info["action"] = "already_migrated"
            if delete_source and not dry_run:
                for metric_note in notes:
                    metric_note.delete()
                    stats["metric_notes_deleted"] += 1
                target_info["metric_notes_deleted"] = len(notes)
            stats["targets"].append(target_info)
            continue

        if not dry_run:
            last_note = max(
                notes,
                key=lambda item: item.note.updated_at or item.system_info.updated_at,
            )
            note = NoteModel(
                content=merged_content,
                updated_by=last_note.note.updated_by or "migration",
                updated_at=last_note.note.updated_at or now(),
            )
            if existing_target_note is None:
                TargetNoteDocument(
                    project_id=project_id,
                    chip_id=chip_id,
                    target_type=target_type,
                    target_id=target_id,
                    note=note,
                    scope_type="cooldown",
                    scope_key=scope_key,
                    cooldown_id=cooldown.cooldown_id,
                    scope_started_at=ensure_timezone(cooldown.started_at),
                    scope_ended_at=ensure_timezone(cooldown.ended_at),
                    scope_source="explicit_cooldown",
                ).insert()
            else:
                existing_target_note.note = note
                existing_target_note.scope_type = "cooldown"
                existing_target_note.cooldown_id = cooldown.cooldown_id
                existing_target_note.scope_started_at = ensure_timezone(cooldown.started_at)
                existing_target_note.scope_ended_at = ensure_timezone(cooldown.ended_at)
                existing_target_note.scope_source = "explicit_cooldown"
                existing_target_note.system_info.update_time()
                existing_target_note.save()
            if delete_source:
                for metric_note in notes:
                    metric_note.delete()
                    stats["metric_notes_deleted"] += 1
                target_info["metric_notes_deleted"] = len(notes)
        stats["targets_updated"] += 1
        stats["targets"].append(target_info)

    return stats


def migrate_backfill_forum_thread_numbers(dry_run: bool = True) -> dict[str, Any]:
    """Backfill project-scoped forum thread numbers for existing posts.

    Root threads receive stable ``#N`` numbers within each project. Replies share
    their root thread number so API responses can display a single discussion ID.
    Existing numbers are preserved and deleted root threads are included to avoid
    future number reuse.
    """
    from qdash.dbmodel.forum import ForumCounterDocument, ForumPostDocument

    collection = ForumPostDocument.get_motor_collection()
    counter_collection = ForumCounterDocument.get_motor_collection()
    project_ids = sorted(
        project_id
        for project_id in collection.distinct("project_id", {"parent_id": None})
        if isinstance(project_id, str) and project_id
    )
    stats: dict[str, Any] = {
        "projects_found": len(project_ids),
        "root_threads_missing_number": 0,
        "root_threads_updated": 0,
        "replies_updated": 0,
        "orphan_replies_found": 0,
        "duplicate_root_numbers": {},
        "counters_updated": 0,
        "projects": [],
    }

    for project_id in project_ids:
        roots = list(
            collection.find({"project_id": project_id, "parent_id": None}).sort(
                [("system_info.created_at", 1), ("_id", 1)]
            )
        )
        root_ids = {str(root["_id"]) for root in roots}
        existing_numbers: dict[int, list[str]] = {}
        for root in roots:
            current_number = root.get("number")
            if isinstance(current_number, int) and current_number > 0:
                existing_numbers.setdefault(current_number, []).append(str(root["_id"]))

        duplicate_numbers = {
            str(number): ids for number, ids in existing_numbers.items() if len(ids) > 1
        }
        if duplicate_numbers:
            stats["duplicate_root_numbers"][project_id] = duplicate_numbers
            if not dry_run:
                raise MigrationError(
                    "Duplicate forum root thread numbers already exist for "
                    f"project {project_id}: {duplicate_numbers}"
                )

        used_numbers = set(existing_numbers)
        next_number = 1
        assignments: list[tuple[Any, int]] = []
        root_number_by_id: dict[str, int] = {}
        for root in roots:
            current_number = root.get("number")
            if isinstance(current_number, int) and current_number > 0:
                root_number = current_number
            else:
                while next_number in used_numbers:
                    next_number += 1
                root_number = next_number
                used_numbers.add(root_number)
                assignments.append((root["_id"], root_number))
                next_number += 1
            root_number_by_id[str(root["_id"])] = root_number

        reply_updates = 0
        for root_id, root_number in root_number_by_id.items():
            reply_filter = {
                "project_id": project_id,
                "parent_id": root_id,
                "$or": [
                    {"number": {"$exists": False}},
                    {"number": None},
                    {"number": {"$ne": root_number}},
                ],
            }
            if dry_run:
                reply_updates += collection.count_documents(reply_filter)
            else:
                result = collection.update_many(reply_filter, {"$set": {"number": root_number}})
                reply_updates += result.modified_count

        orphan_reply_filter = {
            "project_id": project_id,
            "parent_id": {"$nin": [None, *root_ids]},
            "is_deleted": False,
        }
        orphan_replies = collection.count_documents(orphan_reply_filter)
        stats["orphan_replies_found"] += orphan_replies

        max_number = max(used_numbers) if used_numbers else 0
        current_counter = counter_collection.find_one({"project_id": project_id})
        current_counter_value = (
            int(current_counter.get("value") or 0) if isinstance(current_counter, dict) else 0
        )
        counter_value = max(max_number, current_counter_value)
        project_info = {
            "project_id": project_id,
            "root_threads": len(roots),
            "root_threads_missing_number": len(assignments),
            "replies_to_update": reply_updates,
            "orphan_replies": orphan_replies,
            "duplicate_root_numbers": duplicate_numbers,
            "max_number": max_number,
            "counter_value": counter_value,
            "action": "blocked_duplicate_numbers"
            if duplicate_numbers
            else ("dry_run" if dry_run else "updated"),
        }
        stats["root_threads_missing_number"] += len(assignments)
        stats["replies_updated"] += reply_updates

        if not dry_run:
            for root_id, root_number in assignments:
                result = collection.update_one({"_id": root_id}, {"$set": {"number": root_number}})
                stats["root_threads_updated"] += result.modified_count
            counter_collection.update_one(
                {"project_id": project_id},
                {"$max": {"value": counter_value}, "$setOnInsert": {"project_id": project_id}},
                upsert=True,
            )
            stats["counters_updated"] += 1

        stats["projects"].append(project_info)

    logger.info("Forum thread number migration: %s", stats)
    return stats


def migrate_forum_status(dry_run: bool = True) -> dict[str, Any]:
    """Migrate forum threads from ``is_closed`` and legacy labels to ``status``.

    The forum workflow now uses a dedicated status field. Existing closed
    threads and threads with a ``resolved`` label become ``status=resolved``.
    Legacy topic labels are collapsed to a small allowed set:
    ``discussion``/``info``/``mtg`` become ``review`` and ``resolved`` is removed.
    The deprecated ``is_closed`` field is unset when executing the migration.
    """
    from qdash.dbmodel.forum import FORUM_THREAD_STATUSES, ForumPostDocument

    allowed_labels = {"review", "anomaly"}
    label_aliases = {"discussion": "review", "info": "review", "mtg": "review"}
    collection = ForumPostDocument.get_motor_collection()
    docs = list(collection.find({}))
    stats: dict[str, Any] = {
        "posts_found": len(docs),
        "posts_to_update": 0,
        "status_from_is_closed": 0,
        "status_from_resolved_label": 0,
        "status_defaulted_open": 0,
        "labels_changed": 0,
        "is_closed_removed": 0,
    }

    for doc in docs:
        current_status = doc.get("status")
        labels = doc.get("labels") if isinstance(doc.get("labels"), list) else []
        normalized_labels: list[str] = []
        has_resolved_label = False
        labels_changed = False

        for raw_label in labels:
            if not isinstance(raw_label, str):
                labels_changed = True
                continue
            label = raw_label.strip().lower()
            if label == "resolved":
                has_resolved_label = True
                labels_changed = True
                continue
            label = label_aliases.get(label, label)
            if label not in allowed_labels:
                label = "review"
                labels_changed = True
            if label not in normalized_labels:
                normalized_labels.append(label)
            if label != raw_label:
                labels_changed = True

        if len(normalized_labels) > 1:
            normalized_labels = normalized_labels[:1]
            labels_changed = True

        next_status = current_status if current_status in FORUM_THREAD_STATUSES else None
        if has_resolved_label:
            if next_status != "resolved":
                stats["status_from_resolved_label"] += 1
            next_status = "resolved"
        elif doc.get("is_closed") is True:
            if next_status != "resolved":
                stats["status_from_is_closed"] += 1
            next_status = "resolved"
        elif next_status is None:
            next_status = "open"
            stats["status_defaulted_open"] += 1

        update: dict[str, Any] = {}
        unset: dict[str, str] = {}
        if current_status != next_status:
            update["status"] = next_status
        if labels_changed or labels != normalized_labels:
            update["labels"] = normalized_labels
            stats["labels_changed"] += 1
        if "is_closed" in doc:
            unset["is_closed"] = ""
            stats["is_closed_removed"] += 1

        if update or unset:
            stats["posts_to_update"] += 1
            if not dry_run:
                operation: dict[str, Any] = {}
                if update:
                    operation["$set"] = update
                if unset:
                    operation["$unset"] = unset
                collection.update_one({"_id": doc["_id"]}, operation)

    logger.info("Forum status migration: %s", stats)
    return stats


def migrate_backfill_user_id(dry_run: bool = True) -> dict[str, Any]:
    """Backfill opaque user IDs and relationship user_id fields.

    Existing username fields are retained as login/display snapshots. This migration
    adds user_id values to users and denormalized relationship fields so application
    code can use user_id for identity while preserving backwards-compatible display.
    """
    from qdash.datamodel.user import generate_user_id
    from qdash.dbmodel.user import UserDocument

    user_collection = UserDocument.get_motor_collection()
    stats: dict[str, Any] = {
        "users_without_user_id": 0,
        "users_updated": 0,
        "collections": {},
        "unresolved": {},
    }

    missing_user_filter: dict[str, Any] = {
        "$or": [{"user_id": {"$exists": False}}, {"user_id": None}, {"user_id": ""}]
    }
    users_without_user_id = list(user_collection.find(missing_user_filter, {"username": 1}))
    stats["users_without_user_id"] = len(users_without_user_id)

    if users_without_user_id:
        logger.info("Found %s users without user_id", len(users_without_user_id))
    generated_user_ids = {
        user["username"]: generate_user_id()
        for user in users_without_user_id
        if isinstance(user.get("username"), str) and user.get("username")
    }
    if not dry_run:
        for user in users_without_user_id:
            user_id = generated_user_ids.get(user.get("username"))
            if user_id is None:
                continue
            result = user_collection.update_one(
                {"_id": user["_id"]},
                {"$set": {"user_id": user_id}},
            )
            stats["users_updated"] += result.modified_count

    username_to_user_id = {
        user["username"]: user["user_id"]
        for user in user_collection.find(
            {
                "username": {"$type": "string"},
                "user_id": {"$type": "string"},
            },
            {"username": 1, "user_id": 1},
        )
    }
    username_to_user_id.update(generated_user_ids)

    database = user_collection.database
    for collection_name, field_pairs in USER_ID_FIELD_MIGRATIONS.items():
        collection = database[collection_name]
        collection_stats = {"matched": 0, "updated": 0}
        unresolved: dict[str, int] = {}

        for username_field, user_id_field in field_pairs:
            query = {
                username_field: {"$type": "string", "$ne": ""},
                "$or": [
                    {user_id_field: {"$exists": False}},
                    {user_id_field: None},
                    {user_id_field: ""},
                ],
            }
            docs = list(collection.find(query, {username_field: 1}))
            collection_stats["matched"] += len(docs)
            for doc in docs:
                username = doc.get(username_field)
                user_id = username_to_user_id.get(username)
                if not user_id:
                    unresolved[username] = unresolved.get(username, 0) + 1
                    continue
                if not dry_run:
                    result = collection.update_one(
                        {"_id": doc["_id"]},
                        {"$set": {user_id_field: user_id}},
                    )
                    collection_stats["updated"] += result.modified_count

        stats["collections"][collection_name] = collection_stats
        if unresolved:
            stats["unresolved"][collection_name] = unresolved
            logger.warning("Unresolved user references in %s: %s", collection_name, unresolved)

    prefix = "[DRY RUN] Would backfill" if dry_run else "Backfilled"
    logger.info("%s user_id fields: %s", prefix, stats)
    return stats


def migrate_fix_invalid_fidelity(dry_run: bool = True) -> dict[str, Any]:
    """Mark task results with fidelity > 100% as failed.

    Fidelity values exceeding 100% (1.0) indicate measurement or calculation
    errors. This migration finds such records and updates their status to
    'failed' with an appropriate message.

    Args:
        dry_run: If True, only reports what would be changed.

    Returns:
        Migration statistics with counts of affected documents.
    """
    from qdash.dbmodel.task_result_history import TaskResultHistoryDocument

    stats: dict[str, Any] = {
        "total_checked": 0,
        "invalid_found": 0,
        "updated": 0,
        "details": [],
    }

    collection = TaskResultHistoryDocument.get_motor_collection()

    # Find all completed tasks that have fidelity-related output parameters
    # We need to check each document's output_parameters for fidelity > 1.0
    filter_query: dict[str, Any] = {"status": "completed"}

    cursor = collection.find(filter_query)
    invalid_docs: list[dict[str, Any]] = []

    for doc in cursor:
        stats["total_checked"] += 1
        output_params = doc.get("output_parameters", {})

        if not output_params:
            continue

        # Check all parameters containing 'fidelity' in their name
        invalid_params: list[tuple[str, float]] = []
        for param_name, param_data in output_params.items():
            if "fidelity" not in param_name.lower():
                continue

            # Handle both dict format and direct value
            if isinstance(param_data, dict):
                value = param_data.get("value")
            else:
                value = param_data

            if value is not None and isinstance(value, (int, float)) and value > 1.0:
                invalid_params.append((param_name, float(value)))

        if invalid_params:
            invalid_docs.append(
                {
                    "_id": doc["_id"],
                    "task_id": doc.get("task_id", ""),
                    "name": doc.get("name", ""),
                    "qid": doc.get("qid", ""),
                    "invalid_params": invalid_params,
                }
            )

    stats["invalid_found"] = len(invalid_docs)

    if invalid_docs:
        logger.info(f"Found {len(invalid_docs)} documents with invalid fidelity values:")
        for doc_info in invalid_docs[:10]:  # Show first 10
            params_str = ", ".join(
                f"{name}={value * 100:.2f}%" for name, value in doc_info["invalid_params"]
            )
            logger.info(f"  - {doc_info['name']} (qid={doc_info['qid']}): {params_str}")
            stats["details"].append(
                {
                    "task_id": doc_info["task_id"],
                    "name": doc_info["name"],
                    "qid": doc_info["qid"],
                    "invalid_params": {
                        name: f"{value * 100:.2f}%" for name, value in doc_info["invalid_params"]
                    },
                }
            )

        if len(invalid_docs) > 10:
            logger.info(f"  ... and {len(invalid_docs) - 10} more")

    if not dry_run and invalid_docs:
        for doc_info in invalid_docs:
            params_str = ", ".join(
                f"{name}={value * 100:.2f}%" for name, value in doc_info["invalid_params"]
            )
            message = f"Fidelity exceeds 100%: {params_str}"

            result = collection.update_one(
                {"_id": doc_info["_id"]},
                {
                    "$set": {
                        "status": "failed",
                        "message": message,
                    }
                },
            )
            if result.modified_count > 0:
                stats["updated"] += 1

        logger.info(f"Updated {stats['updated']} documents to status='failed'")

    prefix = "[DRY RUN] Would update" if dry_run else "Updated"
    logger.info(f"{prefix} {stats['invalid_found']} documents with invalid fidelity values")

    return stats


def migrate_remove_best_data(dry_run: bool = True) -> dict[str, int]:
    """Remove best_data field from qubit and coupling collections.

    The best_data field is no longer used as metrics are now calculated
    on-demand at retrieval time instead of being stored.

    Args:
        dry_run: If True, only reports what would be changed.

    Returns:
        Migration statistics with counts of affected documents.
    """
    from qdash.dbmodel.coupling import CouplingDocument
    from qdash.dbmodel.coupling_history import CouplingHistoryDocument
    from qdash.dbmodel.qubit import QubitDocument
    from qdash.dbmodel.qubit_history import QubitHistoryDocument

    stats: dict[str, int] = {
        "qubit": 0,
        "qubit_history": 0,
        "coupling": 0,
        "coupling_history": 0,
    }

    # Field to remove
    fields_to_unset = {"best_data": ""}
    filter_query: dict[str, Any] = {"best_data": {"$exists": True}}

    # Migrate QubitDocument
    collection = QubitDocument.get_motor_collection()
    count = collection.count_documents(filter_query)
    stats["qubit"] = count
    logger.info(f"Found {count} qubit documents with best_data")

    if not dry_run and count > 0:
        result = collection.update_many(filter_query, {"$unset": fields_to_unset})
        logger.info(f"Updated {result.modified_count} qubit documents")

    # Migrate QubitHistoryDocument
    collection = QubitHistoryDocument.get_motor_collection()
    count = collection.count_documents(filter_query)
    stats["qubit_history"] = count
    logger.info(f"Found {count} qubit_history documents with best_data")

    if not dry_run and count > 0:
        result = collection.update_many(filter_query, {"$unset": fields_to_unset})
        logger.info(f"Updated {result.modified_count} qubit_history documents")

    # Migrate CouplingDocument
    collection = CouplingDocument.get_motor_collection()
    count = collection.count_documents(filter_query)
    stats["coupling"] = count
    logger.info(f"Found {count} coupling documents with best_data")

    if not dry_run and count > 0:
        result = collection.update_many(filter_query, {"$unset": fields_to_unset})
        logger.info(f"Updated {result.modified_count} coupling documents")

    # Migrate CouplingHistoryDocument
    collection = CouplingHistoryDocument.get_motor_collection()
    count = collection.count_documents(filter_query)
    stats["coupling_history"] = count
    logger.info(f"Found {count} coupling_history documents with best_data")

    if not dry_run and count > 0:
        result = collection.update_many(filter_query, {"$unset": fields_to_unset})
        logger.info(f"Updated {result.modified_count} coupling_history documents")

    prefix = "[DRY RUN] Would update" if dry_run else "Updated"
    logger.info(f"{prefix} documents: {stats}")
    return stats


def migrate_slim_execution_history(dry_run: bool = True) -> dict[str, Any]:
    """Remove task_results and calib_data fields from execution_history collection.

    These fields are no longer stored in execution_history:
    - task_results: Now stored in task_result_history collection
    - calib_data: Now stored in qubit/coupling collections

    This migration removes these deprecated fields to reduce document size,
    which is critical for supporting 256+ qubit systems (avoiding MongoDB's
    16MB document limit).

    Args:
        dry_run: If True, only reports what would be changed.

    Returns:
        Migration statistics with counts of affected documents and size savings.

    Raises:
        ConnectionError: If database connection cannot be established.
        RuntimeError: If database is not properly initialized.
    """
    from pymongo.errors import ConnectionFailure, ServerSelectionTimeoutError

    from qdash.dbmodel.execution_history import ExecutionHistoryDocument

    stats: dict[str, Any] = {
        "total_documents": 0,
        "with_task_results": 0,
        "with_calib_data": 0,
        "updated": 0,
        "estimated_size_saved_mb": 0.0,
    }

    collection = ExecutionHistoryDocument.get_motor_collection()

    # Verify database connection health
    try:
        # This will raise an exception if the connection is unhealthy
        collection.database.command("ping")
    except (ConnectionFailure, ServerSelectionTimeoutError) as e:
        raise ConnectionError(f"Failed to connect to MongoDB: {e}") from e
    except Exception as e:
        raise RuntimeError(f"Database health check failed: {e}") from e

    # Count total documents
    stats["total_documents"] = collection.count_documents({})
    logger.info(f"Total execution_history documents: {stats['total_documents']}")

    # Find documents with task_results field
    task_results_query: dict[str, Any] = {"task_results": {"$exists": True, "$ne": {}}}
    stats["with_task_results"] = collection.count_documents(task_results_query)
    logger.info(f"Documents with task_results: {stats['with_task_results']}")

    # Find documents with calib_data field
    calib_data_query: dict[str, Any] = {"calib_data": {"$exists": True, "$ne": {}}}
    stats["with_calib_data"] = collection.count_documents(calib_data_query)
    logger.info(f"Documents with calib_data: {stats['with_calib_data']}")

    # Estimate size savings by sampling a few documents
    if stats["with_task_results"] > 0 or stats["with_calib_data"] > 0:
        sample_query: dict[str, Any] = {
            "$or": [
                {"task_results": {"$exists": True, "$ne": {}}},
                {"calib_data": {"$exists": True, "$ne": {}}},
            ]
        }
        sample_docs = list(collection.find(sample_query).limit(10))
        if sample_docs:
            import json

            total_field_size = 0
            for doc in sample_docs:
                if task_results := doc.get("task_results"):
                    total_field_size += len(json.dumps(task_results, default=str))
                if calib_data := doc.get("calib_data"):
                    total_field_size += len(json.dumps(calib_data, default=str))
            avg_size = total_field_size / len(sample_docs)
            affected_docs = max(stats["with_task_results"], stats["with_calib_data"])
            stats["estimated_size_saved_mb"] = round((avg_size * affected_docs) / (1024 * 1024), 2)
            logger.info(f"Estimated size savings: ~{stats['estimated_size_saved_mb']} MB")

    # Perform the migration
    if not dry_run:
        # Remove both fields in a single update operation
        update_query: dict[str, Any] = {
            "$or": [
                {"task_results": {"$exists": True}},
                {"calib_data": {"$exists": True}},
            ]
        }
        result = collection.update_many(
            update_query,
            {"$unset": {"task_results": "", "calib_data": ""}},
        )
        stats["updated"] = result.modified_count
        logger.info(f"Updated {stats['updated']} documents")

    prefix = "[DRY RUN] Would remove" if dry_run else "Removed"
    logger.info(
        f"{prefix} task_results and calib_data from execution_history. "
        f"Affected: {max(stats['with_task_results'], stats['with_calib_data'])} documents"
    )

    return stats


def migrate_remove_node_edge_info(dry_run: bool = True) -> dict[str, int]:
    """Remove deprecated node_info and edge_info fields from collections.

    These fields were used for UI visualization but are no longer needed:
    - node_info: Removed from qubit and qubit_history collections
    - edge_info: Removed from coupling and coupling_history collections

    Args:
        dry_run: If True, only reports what would be changed.

    Returns:
        Migration statistics with counts of affected documents.
    """
    from qdash.dbmodel.coupling import CouplingDocument
    from qdash.dbmodel.coupling_history import CouplingHistoryDocument
    from qdash.dbmodel.qubit import QubitDocument
    from qdash.dbmodel.qubit_history import QubitHistoryDocument

    stats: dict[str, int] = {
        "qubit": 0,
        "qubit_history": 0,
        "coupling": 0,
        "coupling_history": 0,
    }

    # Remove node_info from QubitDocument
    collection = QubitDocument.get_motor_collection()
    filter_query: dict[str, Any] = {"node_info": {"$exists": True}}
    count = collection.count_documents(filter_query)
    stats["qubit"] = count
    logger.info(f"Found {count} qubit documents with node_info")

    if not dry_run and count > 0:
        result = collection.update_many(filter_query, {"$unset": {"node_info": ""}})
        logger.info(f"Updated {result.modified_count} qubit documents")

    # Remove node_info from QubitHistoryDocument
    collection = QubitHistoryDocument.get_motor_collection()
    count = collection.count_documents(filter_query)
    stats["qubit_history"] = count
    logger.info(f"Found {count} qubit_history documents with node_info")

    if not dry_run and count > 0:
        result = collection.update_many(filter_query, {"$unset": {"node_info": ""}})
        logger.info(f"Updated {result.modified_count} qubit_history documents")

    # Remove edge_info from CouplingDocument
    collection = CouplingDocument.get_motor_collection()
    filter_query = {"edge_info": {"$exists": True}}
    count = collection.count_documents(filter_query)
    stats["coupling"] = count
    logger.info(f"Found {count} coupling documents with edge_info")

    if not dry_run and count > 0:
        result = collection.update_many(filter_query, {"$unset": {"edge_info": ""}})
        logger.info(f"Updated {result.modified_count} coupling documents")

    # Remove edge_info from CouplingHistoryDocument
    collection = CouplingHistoryDocument.get_motor_collection()
    count = collection.count_documents(filter_query)
    stats["coupling_history"] = count
    logger.info(f"Found {count} coupling_history documents with edge_info")

    if not dry_run and count > 0:
        result = collection.update_many(filter_query, {"$unset": {"edge_info": ""}})
        logger.info(f"Updated {result.modified_count} coupling_history documents")

    prefix = "[DRY RUN] Would update" if dry_run else "Updated"
    logger.info(f"{prefix} documents: {stats}")
    return stats


def migrate_remove_coupling_from_qubit(dry_run: bool = True) -> dict[str, Any]:
    """Remove invalid QubitDocuments created by the seed import bug.

    Due to a bug in SeedImportService, two types of invalid QubitDocuments
    were created:

    1. Coupling-format qids (e.g. "024-Q025", "059-Q062") from coupling
       parameter YAML files were saved as QubitDocument instead of being
       skipped.
    2. Zero-padded duplicate qids (e.g. "000", "001") were created alongside
       the correct non-padded qids (e.g. "0", "1") because the seed import
       normalized "Q000" to "000" which didn't match the existing "0".

    Valid qubit qids are non-padded numeric strings: "0", "1", ..., "143".
    This migration deletes entries matching either invalid pattern.

    Args:
        dry_run: If True, only reports what would be deleted.

    Returns:
        Migration statistics with counts of affected documents.
    """
    from qdash.dbmodel.qubit import QubitDocument

    stats: dict[str, Any] = {
        "total_qubit_documents": 0,
        "coupling_qids": 0,
        "zero_padded_duplicates": 0,
        "total_invalid": 0,
        "deleted": 0,
        "sample_coupling_qids": [],
        "sample_padded_qids": [],
    }

    collection = QubitDocument.get_motor_collection()

    stats["total_qubit_documents"] = collection.count_documents({})

    # 1. Find coupling-format qids (containing "-")
    coupling_filter: dict[str, Any] = {"qid": {"$regex": "-"}}
    stats["coupling_qids"] = collection.count_documents(coupling_filter)

    if stats["coupling_qids"] > 0:
        sample_docs = list(collection.find(coupling_filter, {"qid": 1, "chip_id": 1}).limit(10))
        stats["sample_coupling_qids"] = [
            {"qid": doc["qid"], "chip_id": doc.get("chip_id", "")} for doc in sample_docs
        ]
        logger.info(f"Coupling qids found: {stats['coupling_qids']}")
        for item in stats["sample_coupling_qids"]:
            logger.info(f"  - chip_id={item['chip_id']}, qid={item['qid']}")

    # 2. Find zero-padded duplicate qids (e.g. "000", "001", "023")
    #    Valid qids are: "0" through "N" (no leading zeros except "0" itself)
    #    Invalid: any pure-numeric qid starting with "0" that has length >= 2
    #    Exclude coupling qids (already counted above)
    padded_filter: dict[str, Any] = {
        "qid": {"$regex": "^0\\d+$"},  # anchored: pure-numeric, no "-"
    }
    stats["zero_padded_duplicates"] = collection.count_documents(padded_filter)

    if stats["zero_padded_duplicates"] > 0:
        sample_docs = list(collection.find(padded_filter, {"qid": 1, "chip_id": 1}).limit(10))
        stats["sample_padded_qids"] = [
            {"qid": doc["qid"], "chip_id": doc.get("chip_id", "")} for doc in sample_docs
        ]
        logger.info(f"Zero-padded duplicate qids found: {stats['zero_padded_duplicates']}")
        for item in stats["sample_padded_qids"]:
            logger.info(f"  - chip_id={item['chip_id']}, qid={item['qid']}")

    # Use $or for the actual delete, and count the union to get accurate total
    combined_filter: dict[str, Any] = {
        "$or": [coupling_filter, padded_filter],
    }
    stats["total_invalid"] = collection.count_documents(combined_filter)

    logger.info(
        f"Total QubitDocuments: {stats['total_qubit_documents']}, "
        f"invalid: {stats['total_invalid']} "
        f"(coupling={stats['coupling_qids']}, zero-padded={stats['zero_padded_duplicates']}), "
        f"valid after cleanup: {stats['total_qubit_documents'] - stats['total_invalid']}"
    )

    if not dry_run and stats["total_invalid"] > 0:
        result = collection.delete_many(combined_filter)
        stats["deleted"] = result.deleted_count
        logger.info(f"Deleted {stats['deleted']} invalid QubitDocuments")

    prefix = "[DRY RUN] Would delete" if dry_run else "Deleted"
    logger.info(f"{prefix} {stats['total_invalid']} invalid entries from QubitDocument collection")

    return stats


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


# Samples of each readiness finding listed in the report; the counts are always complete.
_RUN_SCOPE_SAMPLE_LIMIT = 20


def _utc(value: Any) -> datetime | None:
    """An aware UTC datetime; pymongo reads stored datetimes back naive."""
    if not isinstance(value, datetime):
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def _index_spec_problems(
    info: dict[str, Any] | None,
    *,
    keys: tuple[tuple[str, int], ...],
    partial_filter: dict[str, Any] | None,
) -> list[str]:
    """How an index read from ``index_information()`` differs from the expected spec."""
    if info is None:
        return ["absent"]
    problems: list[str] = []
    actual_keys = tuple((str(field), _index_direction(order)) for field, order in info["key"])
    if actual_keys != keys:
        problems.append(f"keys are {list(actual_keys)}, expected {list(keys)}")
    if info.get("unique") is not True:
        problems.append("not unique")
    actual_filter = info.get("partialFilterExpression")
    if partial_filter is None:
        if actual_filter is not None:
            problems.append(f"has partial filter {dict(actual_filter)}, expected none")
    elif not _same_type_filter(actual_filter, partial_filter):
        problems.append(
            f"partial filter is {dict(actual_filter) if actual_filter else None}, "
            f"expected {partial_filter}"
        )
    if info.get("sparse"):
        problems.append("sparse")
    collation = info.get("collation")
    if collation and dict(collation).get("locale", "simple") != "simple":
        problems.append(f"has collation {dict(collation)}")
    return problems


def _index_direction(order: Any) -> Any:
    """1 and 1.0 are the same direction; anything else (text, hashed) is kept as it is."""
    if isinstance(order, (int, float)) and not isinstance(order, bool) and order == int(order):
        return int(order)
    return order


def _same_type_filter(actual: Any, expected: dict[str, Any]) -> bool:
    """Whether a stored partial filter is ``expected``, with ``$type`` by name or by number."""
    if actual is None:
        return False
    actual = {k: dict(v) if hasattr(v, "keys") else v for k, v in dict(actual).items()}
    if actual == expected:
        return True
    # ``{"$type": "string"}`` may be stored as BSON type number 2.
    numbered = {
        field: {
            op: (2 if op == "$type" and value == "string" else value) for op, value in cond.items()
        }
        for field, cond in expected.items()
    }
    return bool(actual == numbered)


def _run_scope_readiness(database: Database[Any], *, at: datetime) -> dict[str, Any]:
    """Report unresolved work without mutating it.

    Age classifies diagnostic samples only. A stale request can still resume, and an
    unknown dispatch can still have started work. Every unresolved record blocks the
    index drop until reconciled through the normal operational paths. These checks
    cannot prove that external writers are stopped.
    """
    from qdash.dbmodel.run import RUN_COLLECTION, RUN_DISPATCH_STALE_AFTER

    cutoff = at - RUN_DISPATCH_STALE_AFTER

    def fresh(value: Any) -> bool:
        stamp = _utc(value)
        return stamp is not None and stamp > cutoff

    in_flight: dict[str, list[str]] = {
        # A launch recorded and not yet reported back.
        "dispatching_runs": [],
        # A child reserved in a calibration session whose record or admission is not written.
        "pending_children": [],
        # An agent session waiting for its calibration session reservation to be finalized.
        "pending_agent_admissions": [],
        # A run recorded without a scope: only a release before scopes inserts one.
        "unscoped_run_inserts": [],
    }
    stale: dict[str, list[str]] = {
        # ``dispatching`` past the launch window: a read reports it ``unknown``.
        "stale_dispatching_runs": [],
        # Stale and never admitted: no flow run can bind it; a retry or a read of its
        # calibration session records it ``rejected``.
        "stale_unadmitted_runs": [],
        "unknown_runs": [],
        # A reservation past the launch window: reading or closing its calibration session,
        # or the agent session it belongs to, resolves it as QDash always does.
        "stale_pending_children": [],
        "stale_pending_agent_admissions": [],
    }
    counts: dict[str, int] = dict.fromkeys([*in_flight, *stale], 0)

    def add(bucket: dict[str, list[str]], name: str, label: str) -> None:
        counts[name] += 1
        if len(bucket[name]) < _RUN_SCOPE_SAMPLE_LIMIT:
            bucket[name].append(label)

    runs = database[RUN_COLLECTION]
    projection = {"_id": 0, "run_id": 1, "project_id": 1, "admission": 1, "updated_at": 1}
    for run in runs.find({"status": "dispatching"}, projection):
        label = f"{run.get('project_id')}/{run.get('run_id')}"
        if fresh(run.get("updated_at")):
            add(in_flight, "dispatching_runs", label)
        elif run.get("admission") == "pending":
            add(stale, "stale_unadmitted_runs", label)
        else:
            add(stale, "stale_dispatching_runs", label)
    for run in runs.find({"status": "unknown"}, projection):
        add(stale, "unknown_runs", f"{run.get('project_id')}/{run.get('run_id')}")
    unscoped = {"$or": [{"idempotency_scope": None}, {"idempotency_scope": {"$exists": False}}]}
    for run in runs.find(unscoped, {"_id": 0, "run_id": 1, "project_id": 1, "requested_at": 1}):
        if fresh(run.get("requested_at")):
            add(in_flight, "unscoped_run_inserts", f"{run.get('project_id')}/{run.get('run_id')}")

    sessions = database["calibration_sessions"].find(
        {"pending_children.0": {"$exists": True}},
        {"_id": 0, "calibration_session_id": 1, "project_id": 1, "pending_children": 1},
    )
    for session in sessions:
        for child in session.get("pending_children") or []:
            label = (
                f"{session.get('project_id')}/{session.get('calibration_session_id')}: "
                f"{child.get('kind')} {child.get('child_id')}"
            )
            if fresh(child.get("reserved_at")):
                add(in_flight, "pending_children", label)
            else:
                add(stale, "stale_pending_children", label)

    agents = database["agent_sessions"].find(
        {"calibration_admission": "pending"},
        {"_id": 0, "session_id": 1, "project_id": 1, "created_at": 1, "updated_at": 1},
    )
    for agent in agents:
        label = f"{agent.get('project_id')}/{agent.get('session_id')}"
        if fresh(agent.get("updated_at")) or fresh(agent.get("created_at")):
            add(in_flight, "pending_agent_admissions", label)
        else:
            add(stale, "stale_pending_agent_admissions", label)

    return {
        "checked_at": at.isoformat(),
        "window_minutes": int(RUN_DISPATCH_STALE_AFTER.total_seconds() // 60),
        "counts": counts,
        "in_flight": {k: v for k, v in in_flight.items() if v},
        "unresolved_stale_or_unknown": {k: v for k, v in stale.items() if v},
        "blocked": any(counts.values()),
    }


def _run_scope_index_state(database: Database[Any]) -> dict[str, Any]:
    """Whether each run-scope index is present with exactly the spec this release relies on."""
    from qdash.dbmodel.run import (
        LEGACY_SESSION_KEY_INDEX,
        LEGACY_SESSION_KEY_INDEX_KEYS,
        RUN_COLLECTION,
        RUN_SCOPE_INDEX,
        RUN_SCOPE_INDEX_KEYS,
    )

    indexes = database[RUN_COLLECTION].index_information()
    scope_problems = _index_spec_problems(
        indexes.get(RUN_SCOPE_INDEX),
        keys=RUN_SCOPE_INDEX_KEYS,
        partial_filter={"idempotency_scope": {"$type": "string"}},
    )
    legacy_info = indexes.get(LEGACY_SESSION_KEY_INDEX)
    legacy_problems = (
        _index_spec_problems(legacy_info, keys=LEGACY_SESSION_KEY_INDEX_KEYS, partial_filter=None)
        if legacy_info is not None
        else []
    )
    # The earlier key scope held under another name would keep refusing runs without a
    # session; it is reported, never dropped, since this migration did not create it.
    others = [
        name
        for name, info in indexes.items()
        if name != LEGACY_SESSION_KEY_INDEX
        and info.get("unique")
        and tuple((str(f), _index_direction(o)) for f, o in info["key"])
        == LEGACY_SESSION_KEY_INDEX_KEYS
    ]
    return {
        "scope_index": RUN_SCOPE_INDEX,
        "scope_index_valid": not scope_problems,
        "scope_index_problems": scope_problems,
        "legacy_index": LEGACY_SESSION_KEY_INDEX,
        "legacy_index_present": legacy_info is not None,
        "legacy_index_problems": legacy_problems,
        "legacy_key_indexes_under_other_names": others,
    }


def migrate_prepare_run_scope(
    database: Database[Any],
    dry_run: bool = True,
    *,
    writers_quiesced: bool = False,
    at: datetime | None = None,
) -> dict[str, Any]:
    """Drop the unique index runs were keyed by before they had a scope.

    Optional cleanup; no deployment step requires it. Runs recorded by this release are kept
    unique by ``RUN_SCOPE_INDEX``: project and idempotency scope, unique only where the scope
    is a string. The API and the worker create it at start-up. The earlier unique index,
    ``(project_id, calibration_session_id, idempotency_key)``, holds every run without a
    calibration session to one shared null session. This release never relies on it, and no
    run it records collides on it: a run that names no session gets an automatic one, and a
    run recorded without one (an action of an agent session that has none) is keyed by its
    action. A run recorded before scopes existed is found by its original scope with an
    ordinary query, and is never inserted again.

    The earlier index is dropped only when every check passes, read again just before the
    drop:

    - ``RUN_SCOPE_INDEX`` exists with exactly its keys, ``unique``, and partial filter;
    - the earlier index has exactly its keys and is unique (another index under its name is
      left alone);
    - nothing is in flight (see ``_run_scope_readiness``): no run dispatching, no reservation
      pending, no unknown dispatch, and no agent session waiting for admission, regardless
      of age; no run was recently inserted without a scope;
    - the operator states, with ``writers_quiesced``, that every API, worker, scheduler, and
      external client that writes runs is stopped for the migration. The migration cannot
      prove that for processes it cannot see; the in-flight checks are evidence, not a lock.

    A dry run only reports. Nothing is deleted, cleared, or rewritten to pass a check: a
    stale or unknown record blocks the drop until reconciled through QDash's own paths. Rerunning after the
    drop reports ``already_dropped``. An API or worker of a release before scopes still
    relies on the earlier index to refuse a second launch with the same key, so it must not
    run against the database afterwards; this migration does not make that safe.
    """
    stats: dict[str, Any] = {
        "dry_run": dry_run,
        "writers_quiesced_acknowledged": writers_quiesced,
        **_run_scope_index_state(database),
        "readiness": _run_scope_readiness(database, at=at or datetime.now(timezone.utc)),
        "dropped": False,
        "already_dropped": False,
    }
    from qdash.dbmodel.run import RUN_COLLECTION

    reasons = _run_scope_refusals(stats)
    stats["refusals"] = reasons
    stats["checks_passed"] = not reasons
    stats["ready"] = not reasons and writers_quiesced
    if not stats["legacy_index_present"]:
        # Nothing to drop. A scope index that is not this release's is still reported in
        # ``refusals``; this migration never creates or rewrites it.
        stats["already_dropped"] = True
        return stats
    if dry_run:
        return stats
    if not writers_quiesced:
        reasons = [
            *reasons,
            "the operator has not acknowledged that every run writer is stopped "
            "for the migration (--writers-quiesced)",
        ]
    if reasons:
        raise MigrationError("prepare-run-scope kept the earlier index: " + "; ".join(reasons))
    # Read everything again immediately before the drop: a writer or an index change since
    # the first read makes the migration stop instead of acting on what it saw then.
    recheck = {
        **_run_scope_index_state(database),
        "readiness": _run_scope_readiness(database, at=datetime.now(timezone.utc)),
    }
    late = _run_scope_refusals(recheck)
    if late:
        raise MigrationError(
            "prepare-run-scope kept the earlier index; the recheck before the drop found: "
            + "; ".join(late)
        )
    if not recheck["legacy_index_present"]:
        stats["already_dropped"] = True
        return stats
    try:
        database[RUN_COLLECTION].drop_index(stats["legacy_index"])
    except OperationFailure:
        # Another run of this migration may have dropped it first; anything else is real.
        if stats["legacy_index"] in database[RUN_COLLECTION].index_information():
            raise
        stats["already_dropped"] = True
        return stats
    stats["dropped"] = True
    return stats


def _run_scope_refusals(state: dict[str, Any]) -> list[str]:
    """Why the earlier index may not be dropped yet, from an index state and readiness."""
    reasons: list[str] = []
    if not state["scope_index_valid"]:
        reasons.append(
            f"index {state['scope_index']} is not the one this release creates "
            f"({'; '.join(state['scope_index_problems'])}); start the API of this release, or "
            "fix the index by hand, first"
        )
    if state["legacy_index_problems"]:
        reasons.append(
            f"index {state['legacy_index']} is not the earlier run index "
            f"({'; '.join(state['legacy_index_problems'])}); inspect it by hand"
        )
    if state["legacy_key_indexes_under_other_names"]:
        reasons.append(
            "the earlier run key is also held unique by "
            f"{', '.join(state['legacy_key_indexes_under_other_names'])}; inspect it by hand"
        )
    readiness = state["readiness"]
    if readiness["blocked"]:
        found = ", ".join(
            f"{name}={readiness['counts'][name]}"
            for name in readiness["counts"]
            if readiness["counts"][name]
        )
        reasons.append(
            f"work is in flight or unresolved ({found}); stop new launches, reconcile the work, "
            "stop all writers, and rerun"
        )
    return reasons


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
    _ensure_migration_ledger_index(database)
    ledger = database["migration_ledger"]
    if ledger.find_one({"migration_id": migration_id, "status": "completed"}):
        return {"migration_id": migration_id, "already_completed": True}

    if dry_run:
        return {
            "migration_id": migration_id,
            "already_completed": False,
            "stats": migration(database, True),
        }

    lock = database["migration_lock"]
    started_at = datetime.now(timezone.utc)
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
        completed_at = datetime.now(timezone.utc)
        ledger.update_one(
            {"migration_id": migration_id},
            {
                "$set": {
                    "status": "completed",
                    "completed_at": completed_at,
                    "stats": stats,
                }
            },
        )
        return {
            "migration_id": migration_id,
            "already_completed": False,
            "stats": stats,
        }
    except Exception as exc:
        ledger.update_one(
            {"migration_id": migration_id},
            {
                "$set": {
                    "status": "failed",
                    "failed_at": datetime.now(timezone.utc),
                    "error": f"{type(exc).__name__}: {exc}",
                }
            },
        )
        raise
    finally:
        lock.delete_one({"_id": migration_id})


DATABASE_MIGRATIONS: tuple[tuple[str, DatabaseMigration], ...] = (
    (RENAME_CHECK_CHEVRON_MIGRATION_ID, migrate_rename_check_chevron),
    (RENAME_CHECK_EF_CHEVRON_MIGRATION_ID, migrate_rename_check_ef_chevron),
    (RENAME_AGENT_CANDIDATE_SET_COMMITS_MIGRATION_ID, migrate_rename_agent_candidate_set_commits),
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


def _get_mongo_client() -> MongoClient[Any]:
    """Get MongoDB client for migration."""
    host = os.getenv("MONGO_HOST", "mongo")
    port = 27017 if host == "mongo" else int(os.getenv("MONGO_PORT", "27017"))
    return MongoClient(
        host,
        port=port,
        username=os.getenv("MONGO_INITDB_ROOT_USERNAME"),
        password=os.getenv("MONGO_INITDB_ROOT_PASSWORD"),
    )


def migrate_rename_database(
    source_db: str,
    target_db: str,
    dry_run: bool = True,
) -> dict[str, Any]:
    """Copy all collections from source database to target database.

    This migration copies all data from the source database to the target database.
    After successful migration, you should:
    1. Update MONGO_DB_NAME environment variable to the new database name
    2. Restart services
    3. Verify the application works correctly
    4. Optionally drop the old database

    Args:
        source_db: Source database name (e.g., 'qubex')
        target_db: Target database name (e.g., 'qdash')
        dry_run: If True, only reports what would be done

    Returns:
        Migration statistics with document counts per collection

    Raises:
        MigrationError: If source database doesn't exist or target already has data
    """
    client = _get_mongo_client()

    # Verify source database exists
    db_names = client.list_database_names()
    if source_db not in db_names:
        raise MigrationError(f"Source database '{source_db}' does not exist")

    source = client[source_db]
    target = client[target_db]

    # Get all collections (excluding system collections)
    collections = [c for c in source.list_collection_names() if not c.startswith("system.")]

    if not collections:
        logger.warning(f"No collections found in source database '{source_db}'")
        return {"collections": 0, "documents": 0}

    # Check if target database already has data
    target_collections = target.list_collection_names()
    if target_collections and not dry_run:
        existing = [c for c in target_collections if not c.startswith("system.")]
        if existing:
            logger.warning(
                f"Target database '{target_db}' already has collections: {existing}. "
                "Data will be merged/overwritten."
            )

    stats: dict[str, Any] = {
        "source_db": source_db,
        "target_db": target_db,
        "collections": {},
        "total_documents": 0,
    }

    for collection_name in collections:
        source_col = source[collection_name]
        doc_count = source_col.count_documents({})
        stats["collections"][collection_name] = doc_count
        stats["total_documents"] += doc_count

        logger.info(f"Collection '{collection_name}': {doc_count} documents")

        if not dry_run and doc_count > 0:
            target_col = target[collection_name]

            # Copy indexes first
            indexes = list(source_col.list_indexes())
            for index in indexes:
                if index["name"] != "_id_":  # Skip default _id index
                    try:
                        keys = list(index["key"].items())
                        options = {k: v for k, v in index.items() if k not in ("key", "v", "ns")}
                        target_col.create_index(keys, **options)
                        logger.debug(f"  Created index: {index['name']}")
                    except Exception as e:
                        logger.warning(f"  Failed to create index {index['name']}: {e}")

            # Copy documents in batches
            copied = 0
            cursor = source_col.find({})
            batch: list[dict[str, Any]] = []

            for doc in cursor:
                batch.append(doc)
                if len(batch) >= BATCH_SIZE:
                    target_col.insert_many(batch, ordered=False)
                    copied += len(batch)
                    batch = []
                    logger.debug(f"  Copied {copied}/{doc_count} documents")

            # Insert remaining documents
            if batch:
                target_col.insert_many(batch, ordered=False)
                copied += len(batch)

            logger.info(f"  Copied {copied} documents to '{target_db}.{collection_name}'")

    if dry_run:
        logger.info(
            f"[DRY RUN] Would copy {len(collections)} collections "
            f"({stats['total_documents']} documents) from '{source_db}' to '{target_db}'"
        )
    else:
        logger.info(
            f"Successfully copied {len(collections)} collections "
            f"({stats['total_documents']} documents) from '{source_db}' to '{target_db}'"
        )
        logger.info(
            f"\nNext steps:\n"
            f"  1. Update MONGO_DB_NAME={target_db} in .env\n"
            f"  2. Restart services: docker compose restart\n"
            f"  3. Verify the application works correctly\n"
            f"  4. (Optional) Drop old database: db.dropDatabase() on '{source_db}'"
        )

    return stats


if __name__ == "__main__":
    import argparse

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
        logger.info(f"Migration run complete: {stats}")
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
        logger.info(f"Migration complete: {stats}")
    elif args.command == "fix-invalid-fidelity":
        from qdash.dbmodel.initialize import initialize

        initialize()
        stats = migrate_fix_invalid_fidelity(dry_run=not args.execute)
        logger.info(f"Migration complete: {stats}")
    elif args.command == "remove-best-data":
        from qdash.dbmodel.initialize import initialize

        initialize()
        stats = migrate_remove_best_data(dry_run=not args.execute)
        logger.info(f"Migration complete: {stats}")
    elif args.command == "rename-database":
        stats = migrate_rename_database(
            source_db=args.source_db,
            target_db=args.target_db,
            dry_run=not args.execute,
        )
        logger.info(f"Migration complete: {stats}")
    elif args.command == "slim-execution-history":
        from qdash.dbmodel.initialize import initialize

        initialize()
        stats = migrate_slim_execution_history(dry_run=not args.execute)
        logger.info(f"Migration complete: {stats}")
    elif args.command == "remove-node-edge-info":
        from qdash.dbmodel.initialize import initialize

        initialize()
        stats = migrate_remove_node_edge_info(dry_run=not args.execute)
        logger.info(f"Migration complete: {stats}")
    elif args.command == "remove-coupling-from-qubit":
        from qdash.dbmodel.initialize import initialize

        initialize()
        stats = migrate_remove_coupling_from_qubit(dry_run=not args.execute)
        logger.info(f"Migration complete: {stats}")
    elif args.command == "backfill-user-id":
        from qdash.dbmodel.initialize import initialize

        initialize()
        stats = migrate_backfill_user_id(dry_run=not args.execute)
        logger.info(f"Migration complete: {stats}")
    elif args.command == "metric-notes-to-target-notes":
        from qdash.dbmodel.initialize import initialize

        initialize()
        stats = migrate_metric_notes_to_target_notes(dry_run=not args.execute)
        logger.info(f"Migration complete: {stats}")
    elif args.command == "metric-notes-to-latest-cooldown-target-notes":
        from qdash.dbmodel.initialize import initialize

        initialize()
        stats = migrate_metric_notes_to_latest_cooldown_target_notes(
            dry_run=not args.execute,
            delete_source=args.delete_source,
        )
        logger.info(f"Migration complete: {stats}")
    elif args.command == "legacy-target-notes-to-comments":
        from qdash.dbmodel.initialize import initialize

        initialize()
        stats = migrate_legacy_target_notes_to_comments(dry_run=not args.execute)
        logger.info(f"Migration complete: {stats}")
    elif args.command == "backfill-forum-thread-numbers":
        from qdash.dbmodel.initialize import initialize

        initialize()
        stats = migrate_backfill_forum_thread_numbers(dry_run=not args.execute)
        logger.info(f"Migration complete: {stats}")
    elif args.command == "migrate-forum-status":
        from qdash.dbmodel.initialize import initialize

        initialize()
        stats = migrate_forum_status(dry_run=not args.execute)
        logger.info(f"Migration complete: {stats}")
    elif args.command == "project-scoped-calibration":
        from qdash.dbmodel.project_calibration_migration import run_from_environment

        stats = run_from_environment(
            dry_run=not args.execute,
            allow_missing_artifacts=args.allow_missing_artifacts,
        )
        logger.info(f"Migration complete: {stats}")
    else:
        parser.print_help()
