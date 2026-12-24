"""Classify the items of a cross-project import without touching storage.

The plan compares the source chip and its parameters with the destination and decides, item
by item, whether an import adds it (``import``), leaves it (``unchanged``), would replace a
different destination value or restore a locally deleted one (``conflict``), or cannot find
it in the source (``missing``). The same plan backs the preview and the import, so both
classify identically.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any

from qdash.api.schemas.project_import import (
    ProjectImportCounts,
    ProjectImportPreviewItem,
    ProjectImportRequest,
)
from qdash.api.services.project_import.values import normalize_parameter, units_compatible
from qdash.common.errors import ConflictError

if TYPE_CHECKING:
    from qdash.datamodel.chip import ChipModel
    from qdash.datamodel.project_import import ImportAction, ImportParameterTargetType

TargetData = dict[str, dict[str, Any]]


@dataclass(frozen=True)
class LineageRef:
    """Where a destination parameter was last imported from, and what was written."""

    source_project_id: str
    source_chip_id: str
    fingerprint: str
    import_id: str = ""
    imported_at: datetime | None = None


@dataclass(frozen=True)
class ImportSnapshot:
    """The source and destination state one plan is built from."""

    source_chip: ChipModel
    destination_chip: ChipModel | None
    source_targets: dict[ImportParameterTargetType, TargetData]
    destination_targets: dict[ImportParameterTargetType, TargetData]
    lineage: dict[tuple[ImportParameterTargetType, str, str], LineageRef]


@dataclass(frozen=True)
class PlannedItem:
    """A preview item, and for a parameter, the source value an import writes.

    ``source_parameter`` is the validated value an import writes, ``destination_parameter``
    the destination value the plan observed, and ``problem`` why the source value cannot be
    imported at all.
    """

    preview: ProjectImportPreviewItem
    source_parameter: dict[str, Any] | None = None
    destination_parameter: dict[str, Any] | None = None
    problem: str | None = None

    @property
    def parameter_key(self) -> tuple[ImportParameterTargetType, str, str] | None:
        """``(target type, qid, parameter name)`` of a parameter item; None for the chip."""
        target_type = self.preview.target_type
        if target_type == "chip":
            return None
        return (target_type, self.preview.qid, self.preview.parameter_name)


@dataclass
class ImportPlan:
    """Every classified item of one import, in a deterministic order."""

    items: list[PlannedItem] = field(default_factory=list)

    @property
    def preview_items(self) -> list[ProjectImportPreviewItem]:
        """The preview items."""
        return [item.preview for item in self.items]

    def counts(self) -> ProjectImportCounts:
        """How many items fall into each action."""
        actions = [item.preview.action for item in self.items]
        return ProjectImportCounts(
            import_count=actions.count("import"),
            unchanged_count=actions.count("unchanged"),
            conflict_count=actions.count("conflict"),
            missing_count=actions.count("missing"),
        )


def parameter_fingerprint(parameter: dict[str, Any]) -> str:
    """A stable hash of a stored parameter, used to detect later destination edits."""
    encoded = json.dumps(parameter, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def natural_key(value: str) -> list[int | str]:
    """Sort key that orders ``"2"`` before ``"10"`` and ``"1-2"`` before ``"1-10"``."""
    return [int(part) if part.isdigit() else part for part in re.split(r"(\d+)", value)]


def as_datetime(value: object) -> datetime | None:
    """A stored calibration time as a datetime, or None when absent or unreadable."""
    if isinstance(value, datetime):
        return value
    if isinstance(value, str) and value:
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            return None
    return None


def as_parameter(value: object) -> dict[str, Any] | None:
    """A stored parameter as a dict; a bare stored value becomes ``{"value": value}``."""
    if value is None:
        return None
    if isinstance(value, dict):
        return dict(value)
    return {"value": value}


def chip_metadata(chip: ChipModel) -> dict[str, Any]:
    """The chip fields an import compares and copies."""
    return {"size": chip.size, "topology_id": chip.topology_id}


def require_compatible_chips(snapshot: ImportSnapshot, target_chip_id: str) -> None:
    """Refuse an import into an existing chip of another size or topology.

    Qubit and coupling IDs only mean the same physical element on chips of one layout, so
    importing parameters across layouts would attach them to the wrong elements, and an
    import never rewrites the layout of a chip that already holds calibration data.

    Raises:
        ConflictError: The destination chip exists with another size or topology.
    """
    destination_chip = snapshot.destination_chip
    if destination_chip is None:
        return
    source = chip_metadata(snapshot.source_chip)
    destination = chip_metadata(destination_chip)
    if source != destination:
        raise ConflictError(
            f"Destination chip '{target_chip_id}' has size {destination['size']} and topology "
            f"'{destination['topology_id']}', but the source chip has size {source['size']} "
            f"and topology '{source['topology_id']}'; choose a destination chip with the "
            "same layout or a new chip ID"
        )


def _chip_item(snapshot: ImportSnapshot) -> PlannedItem:
    source = chip_metadata(snapshot.source_chip)
    if snapshot.destination_chip is None:
        action: ImportAction = "import"
        destination = None
        reason = "The destination chip does not exist and is created"
    else:
        destination = chip_metadata(snapshot.destination_chip)
        action = "unchanged"
        reason = "Chip size and topology match"
    return PlannedItem(
        preview=ProjectImportPreviewItem(
            target_type="chip",
            action=action,
            source_value=source,
            destination_value=destination,
            reason=reason,
        )
    )


def _classify(
    *,
    request: ProjectImportRequest,
    snapshot: ImportSnapshot,
    key: tuple[ImportParameterTargetType, str, str],
    source: dict[str, Any],
    destination: dict[str, Any] | None,
) -> tuple[ImportAction, str, bool]:
    """The action, reason, and whether the item is blocked from any write."""
    lineage = snapshot.lineage.get(key)
    if destination is None:
        if lineage is not None:
            # An imported value that is gone now was deleted locally; re-importing it under
            # "skip" would silently undo that deletion.
            return "conflict", "Deleted in the destination after an earlier import", False
        return "import", "Not present in the destination", False
    if destination == source:
        return "unchanged", "Destination already matches the source", False
    source_unit = str(source.get("unit") or "")
    destination_unit = str(destination.get("unit") or "")
    if not units_compatible(source_unit, destination_unit):
        return (
            "conflict",
            f"Source unit '{source_unit}' cannot replace destination unit '{destination_unit}'",
            True,
        )
    untouched_import = (
        lineage is not None
        and lineage.source_project_id == request.source_project_id
        and lineage.source_chip_id == request.source_chip_id
        and lineage.fingerprint == parameter_fingerprint(destination)
    )
    if untouched_import:
        return (
            "import",
            "Source changed since the last import; the destination was not edited",
            False,
        )
    return "conflict", "Destination value differs from the source", False


def _parameter_item(
    *,
    request: ProjectImportRequest,
    snapshot: ImportSnapshot,
    target_type: ImportParameterTargetType,
    qid: str,
    name: str,
    raw_source: dict[str, Any],
) -> PlannedItem:
    source, problem = normalize_parameter(raw_source)
    destination = as_parameter(snapshot.destination_targets[target_type].get(qid, {}).get(name))
    action, reason, blocked = _classify(
        request=request,
        snapshot=snapshot,
        key=(target_type, qid, name),
        source=source,
        destination=destination,
    )
    shown = destination or {}
    return PlannedItem(
        preview=ProjectImportPreviewItem(
            target_type=target_type,
            qid=qid,
            parameter_name=name,
            action=action,
            source_value=source.get("value"),
            destination_value=shown.get("value"),
            source_unit=str(source.get("unit") or ""),
            destination_unit=str(shown.get("unit") or ""),
            source_calibrated_at=as_datetime(source.get("calibrated_at")),
            destination_calibrated_at=as_datetime(shown.get("calibrated_at")),
            reason=reason,
            blocked=blocked,
            problem=problem,
        ),
        source_parameter=source,
        destination_parameter=destination,
        problem=problem,
    )


def _missing_item(target_type: ImportParameterTargetType, qid: str, name: str = "") -> PlannedItem:
    reason = (
        f"The source {target_type} has no parameter '{name}'"
        if name
        else f"The source chip has no {target_type} '{qid}'"
    )
    return PlannedItem(
        preview=ProjectImportPreviewItem(
            target_type=target_type,
            qid=qid,
            parameter_name=name,
            action="missing",
            reason=reason,
        )
    )


def _parameter_items(request: ProjectImportRequest, snapshot: ImportSnapshot) -> list[PlannedItem]:
    explicit = bool(request.qids or request.coupling_ids)
    requested: dict[ImportParameterTargetType, list[str]] = {
        "qubit": request.qids,
        "coupling": request.coupling_ids,
    }
    items: list[PlannedItem] = []
    for target_type in ("qubit", "coupling"):
        source_targets = snapshot.source_targets[target_type]
        target_ids = requested[target_type] if explicit else list(source_targets)
        for qid in sorted(target_ids, key=natural_key):
            source_data = source_targets.get(qid)
            if source_data is None:
                items.append(_missing_item(target_type, qid))
                continue
            names = request.parameter_names or list(source_data)
            for name in sorted(names):
                source = as_parameter(source_data.get(name))
                if source is None:
                    # Selecting every target with named parameters must not report each
                    # target that never carries one, such as a coupling for a qubit metric.
                    if explicit:
                        items.append(_missing_item(target_type, qid, name))
                    continue
                items.append(
                    _parameter_item(
                        request=request,
                        snapshot=snapshot,
                        target_type=target_type,
                        qid=qid,
                        name=name,
                        raw_source=source,
                    )
                )
    return items


def build_plan(request: ProjectImportRequest, snapshot: ImportSnapshot) -> ImportPlan:
    """Classify every selected item of an import."""
    plan = ImportPlan()
    if request.include_chip_metadata or snapshot.destination_chip is None:
        plan.items.append(_chip_item(snapshot))
    if request.include_parameters:
        plan.items.extend(_parameter_items(request, snapshot))
    return plan
