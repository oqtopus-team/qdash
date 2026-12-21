"""Selective one-way import of chip metadata and calibration parameters between projects.

The source project is only read. Imported values land in the destination project's
calibration database with a provenance activity, per-parameter lineage, and an audit record.
An import never writes backend configuration files, classifiers, or hardware state.
"""

from __future__ import annotations

import logging
import uuid
from collections import defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from qdash.api.schemas.project_import import (
    ProjectImportListResponse,
    ProjectImportPreviewResponse,
    ProjectImportRecordResponse,
    ProjectImportRequest,
)
from qdash.api.services.project_import.plan import (
    ImportPlan,
    ImportSnapshot,
    LineageRef,
    PlannedItem,
    as_datetime,
    build_plan,
    parameter_fingerprint,
)
from qdash.api.services.project_import.records import (
    ApplyProgress,
    ImportActivity,
    build_record,
    should_apply,
    to_record_response,
    to_summary,
)
from qdash.api.services.project_import.values import (
    validate_values,
    version_fields,
)
from qdash.common.errors import (
    AppError,
    ConflictError,
    NotFoundError,
    OperationFailedError,
    ValidationError,
)
from qdash.common.utils.datetime import now
from qdash.datamodel.chip import ChipModel
from qdash.datamodel.project_import import (
    ImportParameterTargetType,
    ImportStatus,
    ProjectImportItemModel,
    ProjectImportLineageModel,
    ProjectImportRecordModel,
)
from qdash.datamodel.system_info import SystemInfoModel
from qdash.repository.chip import MongoChipRepository
from qdash.repository.project_import import MongoProjectImportRepository
from qdash.repository.provenance import (
    MongoActivityRepository,
    MongoParameterVersionRepository,
    MongoProvenanceRelationRepository,
    ParameterVersionEntity,
    ProvenanceRelationType,
)

if TYPE_CHECKING:
    from collections.abc import Callable

logger = logging.getLogger(__name__)

_TASK_NAME = "ProjectImport"
_TARGET_TYPES: tuple[ImportParameterTargetType, ...] = ("qubit", "coupling")


@dataclass(frozen=True)
class _Repair:
    """An unchanged item whose lineage or current provenance must still be written."""

    item: PlannedItem
    lineage: bool
    version: bool


class ProjectImportService:
    """Preview and run selective imports from one project into another."""

    def __init__(
        self,
        repository: MongoProjectImportRepository | None = None,
        chip_repository: MongoChipRepository | None = None,
        activity_repository: MongoActivityRepository | None = None,
        param_version_repository: MongoParameterVersionRepository | None = None,
        relation_repository: MongoProvenanceRelationRepository | None = None,
    ) -> None:
        self._repo = repository or MongoProjectImportRepository()
        self._chips = chip_repository or MongoChipRepository()
        self._activities = activity_repository or MongoActivityRepository()
        self._versions = param_version_repository or MongoParameterVersionRepository()
        self._relations = relation_repository or MongoProvenanceRelationRepository()

    def preview(
        self, *, destination_project_id: str, request: ProjectImportRequest
    ) -> ProjectImportPreviewResponse:
        """Classify every selected item without writing anything."""
        snapshot = self._snapshot(destination_project_id, request)
        plan = build_plan(request, snapshot)
        return ProjectImportPreviewResponse(
            destination_project_id=destination_project_id,
            source_project_id=request.source_project_id,
            source_chip_id=request.source_chip_id,
            target_chip_id=request.resolved_target_chip_id,
            target_chip_exists=snapshot.destination_chip is not None,
            conflict_policy=request.conflict_policy,
            counts=plan.counts(),
            items=plan.preview_items,
        )

    def apply(
        self,
        *,
        destination_project_id: str,
        request: ProjectImportRequest,
        actor: str,
        actor_user_id: str | None,
    ) -> ProjectImportRecordResponse:
        """Import the selected items and record the import.

        The plan is rebuilt from current data rather than taken from the client, so an
        import never writes a value the caller's preview has gone stale on.
        """
        snapshot = self._snapshot(destination_project_id, request)
        plan = build_plan(request, snapshot)
        to_apply = [item for item in plan.items if should_apply(item, request)]
        repairs = self._find_repairs(destination_project_id, request, plan, snapshot)
        validate_values([*to_apply, *(repair.item for repair in repairs)])
        import_id = uuid.uuid4().hex
        progress = ApplyProgress()

        def audit(status: ImportStatus) -> ProjectImportRecordModel:
            return self._repo.insert_record(
                build_record(
                    import_id=import_id,
                    destination_project_id=destination_project_id,
                    request=request,
                    plan=plan,
                    progress=progress,
                    actor=actor,
                    actor_user_id=actor_user_id,
                    status=status,
                )
            )

        try:
            if to_apply or repairs:
                progress.activity = self._start_activity(
                    destination_project_id, request, import_id=import_id
                )
            self._apply_chip(destination_project_id, request, snapshot, plan, progress, actor=actor)
            if progress.activity is not None:
                self._apply_parameters(
                    destination_project_id,
                    request,
                    to_apply,
                    progress,
                    snapshot,
                    import_id=import_id,
                    actor=actor,
                    actor_user_id=actor_user_id,
                    activity=progress.activity,
                )
                self._apply_repairs(
                    destination_project_id,
                    request,
                    repairs,
                    progress,
                    import_id=import_id,
                    activity=progress.activity,
                    actor=actor,
                    actor_user_id=actor_user_id,
                )
            record = audit("completed")
        except AppError:
            self._record_failure(audit, progress, import_id)
            raise
        except Exception as exc:
            self._record_failure(audit, progress, import_id)
            logger.exception(
                "Import %s from project %s chip %s into project %s failed",
                import_id,
                request.source_project_id,
                request.source_chip_id,
                destination_project_id,
            )
            raise OperationFailedError(
                code="project_import_failed", message="The project import failed"
            ) from exc
        self._finish_activity(progress.activity, "completed")
        logger.info(
            "Imported %d item(s) from project %s chip %s into project %s chip %s (user %s)",
            record.counts.applied_count,
            request.source_project_id,
            request.source_chip_id,
            destination_project_id,
            request.resolved_target_chip_id,
            actor,
        )
        return to_record_response(record)

    def list_imports(self, *, project_id: str, limit: int) -> ProjectImportListResponse:
        """The destination project's recent imports, newest first."""
        records = self._repo.list_records(project_id=project_id, limit=limit)
        summaries = [to_summary(record) for record in records]
        return ProjectImportListResponse(imports=summaries, total=len(summaries))

    def get_import(self, *, project_id: str, import_id: str) -> ProjectImportRecordResponse:
        """One import record of the destination project."""
        record = self._repo.find_record(project_id=project_id, import_id=import_id)
        if record is None:
            raise NotFoundError(f"Import '{import_id}' not found")
        return to_record_response(record)

    def _snapshot(
        self, destination_project_id: str, request: ProjectImportRequest
    ) -> ImportSnapshot:
        if request.source_project_id == destination_project_id:
            raise ValidationError("The source and destination projects must differ")
        source_chip = self._chips.find_by_id(request.source_project_id, request.source_chip_id)
        if source_chip is None:
            raise NotFoundError(
                f"Chip '{request.source_chip_id}' not found in project "
                f"'{request.source_project_id}'"
            )
        target_chip_id = request.resolved_target_chip_id
        source_targets: dict[ImportParameterTargetType, dict[str, dict[str, Any]]] = {}
        destination_targets: dict[ImportParameterTargetType, dict[str, dict[str, Any]]] = {}
        for target_type in _TARGET_TYPES:
            source_targets[target_type] = (
                self._repo.get_target_data(
                    project_id=request.source_project_id,
                    chip_id=request.source_chip_id,
                    target_type=target_type,
                )
                if request.include_parameters
                else {}
            )
            destination_targets[target_type] = (
                self._repo.get_target_data(
                    project_id=destination_project_id,
                    chip_id=target_chip_id,
                    target_type=target_type,
                )
                if request.include_parameters
                else {}
            )
        lineage = {
            key: LineageRef(
                source_project_id=doc.source_project_id,
                source_chip_id=doc.source_chip_id,
                fingerprint=doc.fingerprint,
                import_id=doc.import_id,
                imported_at=doc.imported_at,
            )
            for key, doc in self._repo.get_lineage(
                project_id=destination_project_id, chip_id=target_chip_id
            ).items()
        }
        return ImportSnapshot(
            source_chip=source_chip,
            destination_chip=self._chips.find_by_id(destination_project_id, target_chip_id),
            source_targets=source_targets,
            destination_targets=destination_targets,
            lineage=lineage,
        )

    def _start_activity(
        self, destination_project_id: str, request: ProjectImportRequest, *, import_id: str
    ) -> ImportActivity:
        run_id = f"project-import-{import_id[:12]}"
        created = self._activities.create_activity(
            execution_id=run_id,
            task_id=run_id,
            task_name=_TASK_NAME,
            project_id=destination_project_id,
            task_type="project_import",
            chip_id=request.resolved_target_chip_id,
            started_at=now(),
            status="running",
        )
        return ImportActivity(activity_id=created.activity_id, execution_id=run_id, task_id=run_id)

    def _record_failure(
        self,
        audit: Callable[[ImportStatus], ProjectImportRecordModel],
        progress: ApplyProgress,
        import_id: str,
    ) -> None:
        """Mark the activity failed and audit whatever the import already wrote."""
        self._finish_activity(progress.activity, "failed")
        try:
            audit("failed")
        except Exception:
            logger.exception(
                "Import %s failed after writing %d item(s), and recording its audit failed",
                import_id,
                len(progress.applied),
            )

    def _apply_chip(
        self,
        destination_project_id: str,
        request: ProjectImportRequest,
        snapshot: ImportSnapshot,
        plan: ImportPlan,
        progress: ApplyProgress,
        *,
        actor: str,
    ) -> None:
        """Create or update the destination chip when the plan imports its metadata."""
        chip_item = next((item for item in plan.items if item.preview.target_type == "chip"), None)
        if chip_item is None or not should_apply(chip_item, request):
            return
        source_chip = snapshot.source_chip
        target_chip_id = request.resolved_target_chip_id
        if snapshot.destination_chip is None:
            try:
                self._chips.create(
                    ChipModel(
                        project_id=destination_project_id,
                        chip_id=target_chip_id,
                        username=actor,
                        size=source_chip.size,
                        topology_id=source_chip.topology_id,
                        installed_at=now(),
                        system_info=SystemInfoModel(),
                    )
                )
            except ValueError as exc:
                raise ConflictError(
                    f"Chip '{target_chip_id}' was created in the destination after the preview; "
                    "preview again"
                ) from exc
            progress.chip_created = True
        elif not self._repo.update_chip_metadata(
            project_id=destination_project_id,
            chip_id=target_chip_id,
            size=source_chip.size,
            topology_id=source_chip.topology_id,
        ):
            raise ConflictError(
                f"Chip '{target_chip_id}' was removed from the destination after the preview; "
                "preview again"
            )
        progress.chip_applied = True

    def _apply_parameters(
        self,
        destination_project_id: str,
        request: ProjectImportRequest,
        to_apply: list[PlannedItem],
        progress: ApplyProgress,
        snapshot: ImportSnapshot,
        *,
        import_id: str,
        actor: str,
        actor_user_id: str | None,
        activity: ImportActivity,
    ) -> None:
        """Write the parameters target by target, auditing each write as soon as it lands."""
        target_chip_id = request.resolved_target_chip_id
        grouped: dict[tuple[ImportParameterTargetType, str], list[PlannedItem]] = defaultdict(list)
        for item in to_apply:
            preview = item.preview
            if preview.target_type != "chip" and item.source_parameter is not None:
                grouped[(preview.target_type, preview.qid)].append(item)

        for (target_type, qid), items in grouped.items():
            parameters = {
                item.preview.parameter_name: item.source_parameter
                for item in items
                if item.source_parameter is not None
            }
            # Under "skip" a parameter is written only while the destination still holds the
            # value this plan was built from; a concurrent edit is kept, never overwritten.
            observed = snapshot.destination_targets[target_type].get(qid, {})
            expected = (
                {name: observed.get(name) for name in parameters}
                if request.conflict_policy == "skip"
                else None
            )
            # Read the source lineage before writing, so a failed read leaves nothing
            # written and a written value is always in the audit record.
            applied = {
                item.preview.parameter_name: self._applied_item(request, item) for item in items
            }
            written = self._repo.write_parameters(
                project_id=destination_project_id,
                chip_id=target_chip_id,
                target_type=target_type,
                qid=qid,
                username=actor,
                user_id=actor_user_id,
                parameters=parameters,
                expected=expected,
                on_written=lambda name, applied=applied: progress.applied.append(applied[name]),
            )
            for name, item in applied.items():
                if name not in written:
                    progress.skipped.append(
                        item.model_copy(update={"action": "conflict", "outcome": "skipped"})
                    )
            if not written:
                continue
            self._repo.record_history(
                project_id=destination_project_id,
                chip_id=target_chip_id,
                target_type=target_type,
                qid=qid,
                username=actor,
                user_id=actor_user_id,
            )
            for name in sorted(written, key=list(parameters).index):
                parameter = parameters[name]
                self._save_lineage(
                    destination_project_id, request, target_type, qid, name, parameter, import_id
                )
                self._record_version(
                    destination_project_id, target_chip_id, qid, name, parameter, activity=activity
                )

    def _save_lineage(
        self,
        destination_project_id: str,
        request: ProjectImportRequest,
        target_type: ImportParameterTargetType,
        qid: str,
        name: str,
        parameter: dict[str, Any],
        import_id: str,
    ) -> None:
        self._repo.save_lineage(
            ProjectImportLineageModel(
                project_id=destination_project_id,
                chip_id=request.resolved_target_chip_id,
                target_type=target_type,
                qid=qid,
                parameter_name=name,
                source_project_id=request.source_project_id,
                source_chip_id=request.source_chip_id,
                fingerprint=parameter_fingerprint(parameter),
                import_id=import_id,
            )
        )

    def _find_repairs(
        self,
        destination_project_id: str,
        request: ProjectImportRequest,
        plan: ImportPlan,
        snapshot: ImportSnapshot,
    ) -> list[_Repair]:
        """Unchanged items whose lineage or provenance an earlier failed import never wrote.

        Calibration values are written before their lineage and provenance, so a failure in
        between leaves a value that later imports classify as unchanged. Detecting the gap
        here lets a retry finish that work instead of skipping it forever. Only items a
        failed import from the same source recorded as applied are considered, so a value
        that merely equals the source never gains this source's lineage.
        """
        failed_writes = self._repo.latest_failed_writes(
            project_id=destination_project_id,
            source_project_id=request.source_project_id,
            source_chip_id=request.source_chip_id,
            target_chip_id=request.resolved_target_chip_id,
        )
        candidates: list[PlannedItem] = []
        for item in plan.items:
            preview = item.preview
            if (
                preview.action != "unchanged"
                or item.source_parameter is None
                or preview.target_type == "chip"
            ):
                continue
            target_type: ImportParameterTargetType = (
                "qubit" if preview.target_type == "qubit" else "coupling"
            )
            key = (target_type, preview.qid, preview.parameter_name)
            if key not in failed_writes:
                continue
            # Only a failed import from this source demonstrably wrote the value; a later
            # import, from any source, that recorded its own lineage takes precedence.
            failed_id, failed_at = failed_writes[key]
            lineage = snapshot.lineage.get(key)
            if (
                lineage is None
                or lineage.import_id == failed_id
                or (lineage.imported_at is not None and lineage.imported_at < failed_at)
            ):
                candidates.append(item)
        if not candidates:
            return []
        chip_id = request.resolved_target_chip_id
        current: dict[tuple[str, str], list[ParameterVersionEntity]] = defaultdict(list)
        for version in self._versions.get_current_many(
            destination_project_id,
            keys=[(chip_id, item.preview.parameter_name, item.preview.qid) for item in candidates],
        ):
            current[(version.parameter_name, version.qid)].append(version)
        repairs: list[_Repair] = []
        for item in candidates:
            preview = item.preview
            parameter = item.source_parameter or {}
            lineage = snapshot.lineage.get(
                (preview.target_type, preview.qid, preview.parameter_name)
            )
            lineage_ok = (
                lineage is not None
                and lineage.source_project_id == request.source_project_id
                and lineage.source_chip_id == request.source_chip_id
                and lineage.fingerprint == parameter_fingerprint(parameter)
            )
            version_ok = self._provenance_complete(
                destination_project_id,
                current.get((preview.parameter_name, preview.qid), []),
                version_fields(parameter),
            )
            if not (lineage_ok and version_ok):
                repairs.append(_Repair(item=item, lineage=not lineage_ok, version=not version_ok))
        return repairs

    def _provenance_complete(
        self,
        project_id: str,
        versions: list[ParameterVersionEntity],
        expected: tuple[float | int | str, str, str, float] | None,
    ) -> bool:
        """Whether a parameter's current provenance fully records the stored value.

        That is no current version for a missing value; otherwise exactly one current version
        (a failed supersede can leave two) that matches the value, value type, unit, and
        error and is linked to the activity that generated it.
        """
        if expected is None:
            return not versions
        if len(versions) != 1:
            return False
        version = versions[0]
        if (version.value, version.value_type, version.unit, version.error) != expected:
            return False
        return bool(
            self._relations.get_relations_from(
                project_id,
                "entity",
                version.entity_id,
                [ProvenanceRelationType.GENERATED_BY],
            )
        )

    def _apply_repairs(
        self,
        destination_project_id: str,
        request: ProjectImportRequest,
        repairs: list[_Repair],
        progress: ApplyProgress,
        *,
        import_id: str,
        activity: ImportActivity,
        actor: str,
        actor_user_id: str | None,
    ) -> None:
        targets: dict[tuple[ImportParameterTargetType, str], None] = {}
        for repair in repairs:
            preview = repair.item.preview
            target_type: ImportParameterTargetType = (
                "qubit" if preview.target_type == "qubit" else "coupling"
            )
            targets[(target_type, preview.qid)] = None
            progress.applied.append(self._applied_item(request, repair.item))
        # The failed import may also have stopped before the history snapshot. Record it before
        # completing lineage and provenance: a repair is detected only through that gap, so a
        # history failure here must leave it open for the next retry. Recording again replaces
        # the same day's snapshot, so it is safe when the earlier snapshot did succeed.
        for target_type, qid in targets:
            self._repo.record_history(
                project_id=destination_project_id,
                chip_id=request.resolved_target_chip_id,
                target_type=target_type,
                qid=qid,
                username=actor,
                user_id=actor_user_id,
            )
        for repair in repairs:
            preview = repair.item.preview
            parameter = repair.item.source_parameter or {}
            target_type = "qubit" if preview.target_type == "qubit" else "coupling"
            if repair.lineage:
                self._save_lineage(
                    destination_project_id,
                    request,
                    target_type,
                    preview.qid,
                    preview.parameter_name,
                    parameter,
                    import_id,
                )
            if repair.version:
                self._record_version(
                    destination_project_id,
                    request.resolved_target_chip_id,
                    preview.qid,
                    preview.parameter_name,
                    parameter,
                    activity=activity,
                )

    def _applied_item(
        self, request: ProjectImportRequest, item: PlannedItem
    ) -> ProjectImportItemModel:
        preview = item.preview
        parameter = item.source_parameter or {}
        return ProjectImportItemModel(
            target_type=preview.target_type,
            qid=preview.qid,
            parameter_name=preview.parameter_name,
            action=preview.action,
            outcome="applied",
            source_value=parameter.get("value"),
            destination_value=preview.destination_value,
            source_calibrated_at=as_datetime(parameter.get("calibrated_at")),
            source_execution_id=str(parameter.get("execution_id") or ""),
            source_task_id=str(parameter.get("task_id") or ""),
            source_entity_id=self._source_entity_id(request, preview.qid, preview.parameter_name),
        )

    def _source_entity_id(self, request: ProjectImportRequest, qid: str, name: str) -> str:
        """The source's current parameter version, read but never changed."""
        version = self._versions.get_current(
            project_id=request.source_project_id,
            parameter_name=name,
            qid=qid,
            chip_id=request.source_chip_id,
        )
        return version.entity_id if version is not None else ""

    def _record_version(
        self,
        project_id: str,
        chip_id: str,
        qid: str,
        name: str,
        parameter: dict[str, Any],
        *,
        activity: ImportActivity,
    ) -> None:
        fields = version_fields(parameter)
        if fields is None:
            # The destination now has no value, so no earlier version may stay current.
            self._versions.invalidate_current(
                project_id=project_id, parameter_name=name, qid=qid, chip_id=chip_id
            )
            return
        value, value_type, unit, error = fields
        version = self._versions.create_version(
            parameter_name=name,
            qid=qid,
            value=value,
            execution_id=activity.execution_id,
            task_id=activity.task_id,
            project_id=project_id,
            task_name=_TASK_NAME,
            chip_id=chip_id,
            unit=unit,
            error=error,
            value_type=value_type,
        )
        self._relations.create_relation(
            relation_type=ProvenanceRelationType.GENERATED_BY,
            source_type="entity",
            source_id=version.entity_id,
            target_type="activity",
            target_id=activity.activity_id,
            project_id=project_id,
            execution_id=activity.execution_id,
        )

    def _finish_activity(self, activity: ImportActivity | None, status: str) -> None:
        if activity is None:
            return
        try:
            self._activities.finish_activity(activity.activity_id, status=status, ended_at=now())
        except Exception:
            logger.exception("Failed to mark import activity %s %s", activity.activity_id, status)
