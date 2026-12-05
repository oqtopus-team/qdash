"""Lookups for the qubit/coupling documents and scoped note rows a note attaches to."""

from __future__ import annotations

from typing import cast

from starlette.exceptions import HTTPException

from qdash.api.services.chip.initializer import ChipInitializer
from qdash.dbmodel.coupling import CouplingDocument
from qdash.dbmodel.metric_note import MetricNoteDocument
from qdash.dbmodel.qubit import QubitDocument
from qdash.dbmodel.target_note import TargetNoteDocument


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
) -> QubitDocument | CouplingDocument | None:
    model: type[QubitDocument] | type[CouplingDocument] = (
        QubitDocument if target_type == "qubit" else CouplingDocument
    )
    query = model.find_one(
        model.project_id == project_id,
        model.chip_id == chip_id,
        model.qid == target_id,
    )
    return cast("QubitDocument | CouplingDocument | None", query.run())


def find_target_note(
    *, project_id: str, chip_id: str, target_type: str, target_id: str, scope_key: str
) -> TargetNoteDocument | None:
    query = TargetNoteDocument.find_one(
        {
            "project_id": project_id,
            "chip_id": chip_id,
            "target_type": target_type,
            "target_id": target_id,
            "scope_key": scope_key,
        }
    )
    return cast("TargetNoteDocument | None", query.run())


def find_metric_note(
    *,
    project_id: str,
    chip_id: str,
    target_type: str,
    target_id: str,
    metric_key: str,
    scope_key: str,
) -> MetricNoteDocument | None:
    query = MetricNoteDocument.find_one(
        {
            "project_id": project_id,
            "chip_id": chip_id,
            "target_type": target_type,
            "target_id": target_id,
            "metric_key": metric_key,
            "scope_key": scope_key,
        }
    )
    return cast("MetricNoteDocument | None", query.run())
