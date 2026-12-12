"""Chip-wide note summary for the dashboard, merging scoped and legacy notes."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from qdash.api.schemas.note import ChipNotesSummaryResponse, TargetNoteEntry, TaskNoteEntry
from qdash.api.services.note.scope import (
    MetricNoteScope,
    is_note_set,
    prefer_scoped_note,
    resolve_metric_note_scope,
)
from qdash.datamodel.note import NoteCommentModel, NoteModel
from qdash.repository.note import MongoNoteRepository

if TYPE_CHECKING:
    from datetime import datetime

    from qdash.repository.note import (
        MetricNoteRecord,
        TargetNoteFields,
        TargetNoteRecord,
        TaskNoteFields,
    )

_AI_GENERATED_NOTE_RE = re.compile(
    r"^\s*(?:(?:#{1,6}\s*)?AI\s+(?:review|triage)|\*\*AI\s+(?:review|triage)\*\*)"
    r"\b[\s\S]*?(?:\r?\n\r?\n---\r?\n\r?\n|$)",
    re.IGNORECASE,
)


def _split_legacy_ai_generated_note(content: str) -> tuple[str, str]:
    match = _AI_GENERATED_NOTE_RE.search(content or "")
    if match is None:
        return content.strip(), ""
    return content[match.end() :].strip(), match.group(0).strip()


def _task_note_entry(doc: TaskNoteFields) -> TaskNoteEntry | None:
    user_content, _legacy_ai_text = _split_legacy_ai_generated_note(doc.user_note.content or "")
    user_note = (
        doc.user_note.model_copy(update={"content": user_content}) if user_content else NoteModel()
    )
    # A note the retired automatic review wrote in front of the user's text is
    # dropped: the evaluation records hold the model's judgements now.
    if not is_note_set(user_note):
        return None

    return TaskNoteEntry(task_id=doc.task_id, qid=doc.qid, note=user_note)


class _ScopedNoteIndex:
    """The winning scoped note per target and per (target, metric) for one scope."""

    def __init__(
        self,
        scope: MetricNoteScope,
        target_note_docs: list[TargetNoteRecord],
        metric_note_docs: list[MetricNoteRecord],
    ) -> None:
        self._scope = scope
        self._target_notes: dict[str, TargetNoteRecord] = {}
        for target_note in target_note_docs:
            key = f"{target_note.target_type}:{target_note.target_id}"
            current = self._target_notes.get(key)
            if current is None or prefer_scoped_note(
                target_note, current, exact_scope_key=scope.scope_key
            ):
                self._target_notes[key] = target_note

        chosen_metric_notes: dict[str, dict[str, MetricNoteRecord]] = {}
        for metric_note in metric_note_docs:
            key = f"{metric_note.target_type}:{metric_note.target_id}"
            target_notes = chosen_metric_notes.setdefault(key, {})
            current = target_notes.get(metric_note.metric_key)
            if current is None or prefer_scoped_note(
                metric_note, current, exact_scope_key=scope.scope_key
            ):
                target_notes[metric_note.metric_key] = metric_note
        self._metric_notes: dict[str, dict[str, NoteModel]] = {
            key: {metric_key: doc.note for metric_key, doc in target_notes.items()}
            for key, target_notes in chosen_metric_notes.items()
        }

    def metric_notes(
        self, *, target_type: str, target_id: str, legacy: dict[str, NoteModel]
    ) -> dict[str, NoteModel]:
        notes = dict(self._metric_notes.get(f"{target_type}:{target_id}", {}))
        if self._scope.scope_type == "global":
            notes = {**legacy, **notes}
        return notes

    def note(self, *, target_type: str, target_id: str, legacy: NoteModel) -> NoteModel:
        scoped = self._target_notes.get(f"{target_type}:{target_id}")
        if scoped is not None and is_note_set(scoped.note):
            return scoped.note
        if self._scope.scope_type == "global":
            return legacy
        return NoteModel()

    def comments(self, *, target_type: str, target_id: str) -> list[NoteCommentModel]:
        scoped = self._target_notes.get(f"{target_type}:{target_id}")
        if scoped is None:
            return []
        return scoped.comments

    def entries(self, target_type: str, docs: list[TargetNoteFields]) -> list[TargetNoteEntry]:
        entries: list[TargetNoteEntry] = []
        for d in docs:
            note = self.note(target_type=target_type, target_id=d.qid, legacy=d.note)
            comments = self.comments(target_type=target_type, target_id=d.qid)
            metric_notes = self.metric_notes(
                target_type=target_type, target_id=d.qid, legacy=d.metric_notes
            )
            if is_note_set(note) or comments or metric_notes:
                entries.append(
                    TargetNoteEntry(
                        target_id=d.qid,
                        note=note,
                        comments=comments,
                        metric_notes=metric_notes,
                    )
                )
        return entries


def chip_notes_summary(
    *,
    project_id: str,
    chip_id: str,
    cooldown_id: str | None,
    start_at: datetime | None,
    end_at: datetime | None,
) -> ChipNotesSummaryResponse:
    notes = MongoNoteRepository()
    qubit_docs = notes.list_target_note_fields(
        project_id=project_id, chip_id=chip_id, target_type="qubit"
    )
    coupling_docs = notes.list_target_note_fields(
        project_id=project_id, chip_id=chip_id, target_type="coupling"
    )
    task_docs = notes.list_task_note_fields(project_id=project_id, chip_id=chip_id)

    scope = resolve_metric_note_scope(
        project_id=project_id,
        chip_id=chip_id,
        cooldown_id=cooldown_id,
        start_at=start_at,
        end_at=end_at,
    )
    target_note_docs, metric_note_docs = notes.find_scoped_notes(
        project_id=project_id,
        chip_id=chip_id,
        scope_type=scope.scope_type,
        scope_key=scope.scope_key,
        started_at=scope.started_at,
        ended_at=scope.ended_at,
    )
    index = _ScopedNoteIndex(scope, target_note_docs, metric_note_docs)
    task_notes = [entry for d in task_docs if (entry := _task_note_entry(d)) is not None]
    return ChipNotesSummaryResponse(
        chip_id=chip_id,
        qubits=index.entries("qubit", qubit_docs),
        couplings=index.entries("coupling", coupling_docs),
        task_notes=task_notes,
    )
