"""Lookups for the qubit/coupling rows and scoped note rows a note attaches to."""

from __future__ import annotations

from starlette.exceptions import HTTPException

from qdash.api.services.chip.initializer import ChipInitializer
from qdash.repository.note import (
    MetricNoteRecord,
    MongoNoteRepository,
    NoteTargetRecord,
    TargetNoteRecord,
)

_NOTES = MongoNoteRepository()


def ensure_target_document(
    *, project_id: str, chip_id: str, target_type: str, target_id: str
) -> None:
    """Create a missing topology-valid qubit or coupling row, or raise 404."""
    try:
        if target_type == "qubit":
            ChipInitializer.ensure_qubit_document(
                project_id=project_id, chip_id=chip_id, qid=target_id
            )
        else:
            ChipInitializer.ensure_coupling_document(
                project_id=project_id, chip_id=chip_id, coupling_id=target_id
            )
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e


def find_target_document(
    *, project_id: str, chip_id: str, target_type: str, target_id: str
) -> NoteTargetRecord | None:
    return _NOTES.find_target(
        project_id=project_id, chip_id=chip_id, target_type=target_type, target_id=target_id
    )


def find_target_note(
    *, project_id: str, chip_id: str, target_type: str, target_id: str, scope_key: str
) -> TargetNoteRecord | None:
    return _NOTES.find_target_note(
        project_id=project_id,
        chip_id=chip_id,
        target_type=target_type,
        target_id=target_id,
        scope_key=scope_key,
    )


def find_metric_note(
    *,
    project_id: str,
    chip_id: str,
    target_type: str,
    target_id: str,
    metric_key: str,
    scope_key: str,
) -> MetricNoteRecord | None:
    return _NOTES.find_metric_note(
        project_id=project_id,
        chip_id=chip_id,
        target_type=target_type,
        target_id=target_id,
        metric_key=metric_key,
        scope_key=scope_key,
    )
