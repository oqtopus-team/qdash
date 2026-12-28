"""MongoDB reads and writes of dashboard notes for the API.

A note lives in one of three places: the legacy global note fields on a qubit or coupling
row, a scoped ``target_note`` / ``metric_note`` row keyed by an operational scope, or the
``user_note`` of a task result. This module owns every query the note service runs against
them so the service never touches the persistence models.
"""

from datetime import datetime
from typing import TypeAlias

from pydantic import BaseModel, Field

from qdash.datamodel.note import NoteModel
from qdash.dbmodel.chip_note import ChipNoteDocument
from qdash.dbmodel.coupling import CouplingDocument
from qdash.dbmodel.metric_note import MetricNoteDocument
from qdash.dbmodel.qubit import QubitDocument
from qdash.dbmodel.target_note import TargetNoteDocument
from qdash.dbmodel.task_result_history import TaskResultHistoryDocument

# The stored notes this repository returns and accepts. Services name them through these
# aliases so they depend on the repository's contract, not on the persistence models.
TargetNoteRecord: TypeAlias = TargetNoteDocument
MetricNoteRecord: TypeAlias = MetricNoteDocument
ChipNoteRecord: TypeAlias = ChipNoteDocument
# A qubit or coupling row; it carries the legacy global note and per-metric notes.
NoteTargetRecord: TypeAlias = QubitDocument | CouplingDocument
ScopedNoteRecord: TypeAlias = TargetNoteDocument | MetricNoteDocument


class TargetNoteFields(BaseModel):
    """The fields of a qubit or coupling row a note summary reads, without calibration data."""

    qid: str
    note: NoteModel = Field(default_factory=NoteModel)
    metric_notes: dict[str, NoteModel] = Field(default_factory=dict)


class TaskNoteFields(BaseModel):
    """The fields of a task result row a note summary reads, without calibration data."""

    task_id: str
    qid: str = ""
    user_note: NoteModel = Field(default_factory=NoteModel)


def _target_model(target_type: str) -> type[QubitDocument] | type[CouplingDocument]:
    return QubitDocument if target_type == "qubit" else CouplingDocument


class MongoNoteRepository:
    """Looks up, lists and stores the qubit, coupling and scoped notes of a chip."""

    def find_target(
        self, *, project_id: str, chip_id: str, target_type: str, target_id: str
    ) -> NoteTargetRecord | None:
        """The qubit (``target_type == "qubit"``) or coupling row ``target_id``, or None."""
        model = _target_model(target_type)
        return model.find_one(
            {"project_id": project_id, "chip_id": chip_id, "qid": target_id}
        ).run()

    def save_target(self, doc: NoteTargetRecord) -> None:
        """Write back the notes of a qubit or coupling row loaded with :meth:`find_target`.

        Only ``note``, ``metric_notes``, and the update time are written, field by field, so
        saving a note never overwrites calibration data or a status changed meanwhile.
        """
        doc.set(
            {
                "note": doc.note,
                "metric_notes": doc.metric_notes,
                "system_info.updated_at": doc.system_info.updated_at,
            }
        )

    def find_target_note(
        self, *, project_id: str, chip_id: str, target_type: str, target_id: str, scope_key: str
    ) -> TargetNoteRecord | None:
        """The summary note of one target in the scope ``scope_key``, or None."""
        return TargetNoteDocument.find_one(
            {
                "project_id": project_id,
                "chip_id": chip_id,
                "target_type": target_type,
                "target_id": target_id,
                "scope_key": scope_key,
            }
        ).run()

    def find_metric_note(
        self,
        *,
        project_id: str,
        chip_id: str,
        target_type: str,
        target_id: str,
        metric_key: str,
        scope_key: str,
    ) -> MetricNoteRecord | None:
        """The note on one metric of one target in the scope ``scope_key``, or None."""
        return MetricNoteDocument.find_one(
            {
                "project_id": project_id,
                "chip_id": chip_id,
                "target_type": target_type,
                "target_id": target_id,
                "metric_key": metric_key,
                "scope_key": scope_key,
            }
        ).run()

    def insert_note(self, doc: ScopedNoteRecord) -> None:
        """Store a new scoped target or metric note."""
        doc.insert()

    def save_note(self, doc: ScopedNoteRecord) -> None:
        """Write back a scoped target or metric note loaded through this repository."""
        doc.save()

    def delete_note(self, doc: ScopedNoteRecord) -> None:
        """Delete a scoped target or metric note loaded through this repository."""
        doc.delete()

    def find_scoped_notes(
        self,
        *,
        project_id: str,
        chip_id: str,
        scope_type: str,
        scope_key: str,
        started_at: datetime | None,
        ended_at: datetime | None,
    ) -> tuple[list[TargetNoteRecord], list[MetricNoteRecord]]:
        """The target and metric notes a chip summary shows for one resolved scope.

        Always includes the notes stored under ``scope_key``. A cool-down scope also
        includes the time-range notes written inside the cool-down; a time-range scope
        includes every time-range note whose window overlaps it.
        """
        base_query = {"project_id": project_id, "chip_id": chip_id, "scope_key": scope_key}
        target_notes: list[TargetNoteRecord] = list(TargetNoteDocument.find(base_query).run())
        metric_notes: list[MetricNoteRecord] = list(MetricNoteDocument.find(base_query).run())
        extra_query: dict[str, object] | None = None
        if scope_type == "cooldown" and started_at is not None:
            extra_query = {
                "project_id": project_id,
                "chip_id": chip_id,
                "scope_type": "time_range",
                "scope_started_at": {"$gte": started_at},
            }
            if ended_at is not None:
                extra_query["scope_ended_at"] = {"$lte": ended_at}
        elif scope_type == "time_range" and started_at is not None:
            # Match every time-range note whose window overlaps the requested
            # window, not just the one whose key is byte-identical. The
            # dashboard's default range is relative to "now", so its bounds
            # drift by seconds/minutes between writing a note and reading it
            # back; an exact scope_key match would make those notes vanish
            # (issue #1109).
            extra_query = {
                "project_id": project_id,
                "chip_id": chip_id,
                "scope_type": "time_range",
                "$or": [
                    {"scope_ended_at": {"$gte": started_at}},
                    {"scope_ended_at": None},
                ],
            }
            if ended_at is not None:
                extra_query["scope_started_at"] = {"$lte": ended_at}
        if extra_query is not None:
            target_notes.extend(TargetNoteDocument.find(extra_query).run())
            metric_notes.extend(MetricNoteDocument.find(extra_query).run())
        return target_notes, metric_notes

    def list_target_note_fields(
        self, *, project_id: str, chip_id: str, target_type: str
    ) -> list[TargetNoteFields]:
        """The legacy note fields of every qubit or coupling row on a chip."""
        model = _target_model(target_type)
        return (
            model.find({"project_id": project_id, "chip_id": chip_id})
            .project(TargetNoteFields)
            .to_list()
        )

    def list_task_note_fields(self, *, project_id: str, chip_id: str) -> list[TaskNoteFields]:
        """The user notes of the chip's task results that have ever been edited."""
        # Filter with the same ``$type: "date"`` predicate as the partial
        # project_chip_user_note_idx; the planner only picks a partial index for a
        # query its filter provably covers, and ``$ne: None`` is not one.
        return (
            TaskResultHistoryDocument.find(
                {
                    "project_id": project_id,
                    "chip_id": chip_id,
                    "user_note.updated_at": {"$type": "date"},
                }
            )
            .project(TaskNoteFields)
            .to_list()
        )
