"""MongoDB persistence of chip edits: metadata, chip notes and chip deletion.

A chip has one global note on its own row and at most one scoped note per operational scope
(a cool-down or a time range) in the ``chip_note`` collection. Deleting a chip removes its
qubit and coupling rows, detaches it from cool-downs, and keeps the history collections and
task results for audit.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from qdash.datamodel.note import NoteModel
from qdash.dbmodel.chip import ChipDocument
from qdash.dbmodel.chip_note import ChipNoteDocument
from qdash.dbmodel.cooldown import CooldownDocument
from qdash.dbmodel.coupling import CouplingDocument
from qdash.dbmodel.coupling_history import CouplingHistoryDocument
from qdash.dbmodel.qubit import QubitDocument
from qdash.dbmodel.qubit_history import QubitHistoryDocument
from qdash.dbmodel.task_result_history import TaskResultHistoryDocument


@dataclass(frozen=True)
class ChipEntityCounts:
    """How many qubit and coupling rows a chip stores."""

    qubits: int
    couplings: int


@dataclass(frozen=True)
class ChipDeletionCounts(ChipEntityCounts):
    """The rows that reference a chip, counted before it is deleted."""

    task_results: int
    qubit_history_snapshots: int
    coupling_history_snapshots: int
    cooldowns_referencing: int


class MongoChipAdminRepository:
    """Edits a chip's metadata and notes, and deletes chips."""

    @staticmethod
    def _find(project_id: str, chip_id: str) -> ChipDocument | None:
        return ChipDocument.find_one({"project_id": project_id, "chip_id": chip_id}).run()

    def find_global_note(self, project_id: str, chip_id: str) -> NoteModel | None:
        """The chip's global note, or None when the project has no such chip."""
        doc = self._find(project_id, chip_id)
        return None if doc is None else doc.note

    def update_chip(
        self,
        project_id: str,
        chip_id: str,
        *,
        topology_id: str | None = None,
        activity_status: Literal["active", "inactive"] | None = None,
        note: NoteModel | None = None,
    ) -> bool:
        """Set the given fields and the update time; False when the chip does not exist.

        A field left as None keeps its stored value.
        """
        doc = self._find(project_id, chip_id)
        if doc is None:
            return False
        if topology_id is not None:
            doc.topology_id = topology_id
        if activity_status is not None:
            doc.activity_status = activity_status
        if note is not None:
            doc.note = note
        doc.system_info.update_time()
        doc.save()
        return True

    @staticmethod
    def _find_scoped(project_id: str, chip_id: str, scope_key: str) -> ChipNoteDocument | None:
        return ChipNoteDocument.find_one(
            {"project_id": project_id, "chip_id": chip_id, "scope_key": scope_key}
        ).run()

    def find_scoped_note(self, project_id: str, chip_id: str, scope_key: str) -> NoteModel | None:
        """The chip's note in one operational scope, or None when none is stored."""
        doc = self._find_scoped(project_id, chip_id, scope_key)
        return None if doc is None else doc.note

    def save_scoped_note(
        self,
        project_id: str,
        chip_id: str,
        note: NoteModel,
        *,
        scope_type: str,
        scope_key: str,
        cooldown_id: str | None,
        scope_started_at: datetime | None,
        scope_ended_at: datetime | None,
        scope_source: str,
    ) -> None:
        """Store the chip's note in one scope, replacing the scope's note and fields."""
        doc = self._find_scoped(project_id, chip_id, scope_key)
        if doc is None:
            ChipNoteDocument(
                project_id=project_id,
                chip_id=chip_id,
                note=note,
                scope_type=scope_type,
                scope_key=scope_key,
                cooldown_id=cooldown_id,
                scope_started_at=scope_started_at,
                scope_ended_at=scope_ended_at,
                scope_source=scope_source,
            ).insert()
            return
        doc.note = note
        doc.scope_type = scope_type
        doc.scope_key = scope_key
        doc.cooldown_id = cooldown_id
        doc.scope_started_at = scope_started_at
        doc.scope_ended_at = scope_ended_at
        doc.scope_source = scope_source
        doc.system_info.update_time()
        doc.save()

    def delete_scoped_note(self, project_id: str, chip_id: str, scope_key: str) -> None:
        """Delete the chip's note in one scope, if any."""
        ChipNoteDocument.find_one(
            {"project_id": project_id, "chip_id": chip_id, "scope_key": scope_key}
        ).delete().run()

    def count_entities(self, project_id: str, chip_id: str) -> ChipEntityCounts:
        """How many qubit and coupling rows the chip stores."""
        scope = {"project_id": project_id, "chip_id": chip_id}
        return ChipEntityCounts(
            qubits=QubitDocument.find(scope).count(),
            couplings=CouplingDocument.find(scope).count(),
        )

    def count_deletion_impact(self, project_id: str, chip_id: str) -> ChipDeletionCounts:
        """The rows that reference the chip: entities, results, history and cool-downs."""
        scope = {"project_id": project_id, "chip_id": chip_id}
        return ChipDeletionCounts(
            qubits=QubitDocument.find(scope).count(),
            couplings=CouplingDocument.find(scope).count(),
            task_results=TaskResultHistoryDocument.find(scope).count(),
            qubit_history_snapshots=QubitHistoryDocument.find(scope).count(),
            coupling_history_snapshots=CouplingHistoryDocument.find(scope).count(),
            cooldowns_referencing=CooldownDocument.find(
                {"project_id": project_id, "chip_ids": chip_id}
            ).count(),
        )

    def delete_chip(self, project_id: str, chip_id: str) -> None:
        """Delete the chip with its qubit and coupling rows, and detach it from cool-downs.

        History snapshots and task results are kept for audit.
        """
        scope = {"project_id": project_id, "chip_id": chip_id}
        QubitDocument.get_collection().delete_many(scope)
        CouplingDocument.get_collection().delete_many(scope)
        CooldownDocument.get_collection().update_many(
            {"project_id": project_id, "chip_ids": chip_id},
            {"$pull": {"chip_ids": chip_id}},
        )
        ChipDocument.get_collection().delete_one(scope)
