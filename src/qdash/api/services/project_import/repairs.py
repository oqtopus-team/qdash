"""Find the records an interrupted import left unfinished for values it did write."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from qdash.api.services.project_import.plan import parameter_fingerprint
from qdash.api.services.project_import.values import version_fields

if TYPE_CHECKING:
    from datetime import datetime

    from qdash.api.schemas.project_import import ProjectImportRequest
    from qdash.api.services.project_import.plan import ImportPlan, ImportSnapshot, PlannedItem
    from qdash.api.services.project_import.provenance import ImportProvenance
    from qdash.repository.project_import import MongoProjectImportRepository


@dataclass(frozen=True)
class Repair:
    """An unchanged item whose lineage or current provenance must still be written."""

    item: PlannedItem
    lineage: bool
    version: bool


def find_repairs(
    *,
    repository: MongoProjectImportRepository,
    provenance: ImportProvenance,
    destination_project_id: str,
    request: ProjectImportRequest,
    plan: ImportPlan,
    snapshot: ImportSnapshot,
    running_before: datetime,
) -> list[Repair]:
    """Unchanged items whose lineage or provenance an unfinished import never wrote.

    Calibration values are written before their lineage and provenance, so a failure in
    between leaves a value that later imports classify as unchanged. Detecting the gap here
    lets a retry finish that work instead of skipping it forever. Only items an unfinished
    import from the same source recorded as applied, and whose destination value still hashes
    to what that import wrote, are considered: a value that merely equals the source, or a
    local edit that happens to match it, never gains this source's lineage.
    """
    failed_writes = repository.latest_failed_writes(
        project_id=destination_project_id,
        source_project_id=request.source_project_id,
        source_chip_id=request.source_chip_id,
        target_chip_id=request.resolved_target_chip_id,
        running_before=running_before,
        source_kind=snapshot.source.source_kind,
        source_namespace=snapshot.source.source_namespace,
        archive_digest=snapshot.source.archive_digest,
    )
    if not failed_writes:
        return []
    candidates: list[PlannedItem] = []
    for item in plan.items:
        key = item.parameter_key
        if (
            key is None
            or item.preview.action != "unchanged"
            or item.source_parameter is None
            or item.destination_parameter is None
            or key not in failed_writes
        ):
            continue
        failed = failed_writes[key]
        # Only what that import planned to write, still in the destination and still what the
        # source holds, is completed; the record keeps no source data to rebuild it from.
        if failed.fingerprint is None or {
            parameter_fingerprint(item.destination_parameter),
            parameter_fingerprint(item.source_parameter),
        } != {failed.fingerprint}:
            continue
        # A later import, from any source, that recorded its own lineage takes precedence.
        lineage = snapshot.lineage.get(key)
        if (
            lineage is None
            or lineage.import_id == failed.import_id
            or (lineage.imported_at is not None and lineage.imported_at < failed.imported_at)
        ):
            candidates.append(item)
    if not candidates:
        return []
    chip_id = request.resolved_target_chip_id
    current = provenance.current_versions(
        destination_project_id,
        [(chip_id, item.preview.parameter_name, item.preview.qid) for item in candidates],
    )
    repairs: list[Repair] = []
    for item in candidates:
        preview = item.preview
        parameter = item.source_parameter or {}
        lineage = snapshot.lineage.get((preview.target_type, preview.qid, preview.parameter_name))
        lineage_ok = (
            lineage is not None
            and snapshot.source.is_origin_of(lineage)
            and lineage.fingerprint == parameter_fingerprint(parameter)
        )
        version_ok = provenance.complete(
            destination_project_id,
            current.get((preview.parameter_name, preview.qid), []),
            version_fields(parameter),
        )
        if not (lineage_ok and version_ok):
            repairs.append(Repair(item=item, lineage=not lineage_ok, version=not version_ok))
    return repairs
