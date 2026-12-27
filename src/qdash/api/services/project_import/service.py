"""Selective one-way import of chip metadata and calibration parameters into a project.

The source is a local project or an uploaded calibration archive, and is only read. Imported
values land in the destination project's calibration database with a provenance activity,
per-parameter lineage, and an audit record. An import never writes backend configuration
files, classifiers, or hardware state.
"""

from __future__ import annotations

import logging
import uuid
from collections import defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, BinaryIO

from qdash.api.schemas.project_import import (
    MAX_IMPORT_ITEMS,
    ProjectArchiveImportApplyRequest,
    ProjectArchiveImportOptions,
    ProjectArchiveImportPreviewResponse,
    ProjectExportRequest,
    ProjectImportApplyRequest,
    ProjectImportListResponse,
    ProjectImportPreviewResponse,
    ProjectImportRecordResponse,
    ProjectImportRequest,
)
from qdash.api.services.chip.initializer import ChipInitializer
from qdash.api.services.project_import.archive import (
    archive_source,
    build_payload,
    write_archive,
)
from qdash.api.services.project_import.archive_models import entity_key
from qdash.api.services.project_import.plan import (
    ImportPlan,
    ImportSnapshot,
    PlannedItem,
    as_parameter,
    build_plan,
    parameter_fingerprint,
    require_compatible_chips,
)
from qdash.api.services.project_import.preview_token import preview_token
from qdash.api.services.project_import.provenance import ImportProvenance
from qdash.api.services.project_import.records import (
    ApplyProgress,
    ImportActivity,
    build_record,
    should_apply,
    to_record_response,
    to_summary,
)
from qdash.api.services.project_import.repairs import Repair, find_repairs
from qdash.api.services.project_import.source import (
    ImportSource,
    LineageRef,
    LoadedSource,
    SourceEntities,
    TargetData,
)
from qdash.api.services.project_import.staging import ArchiveStagingStore, StagedArchive
from qdash.api.services.project_import.values import (
    as_datetime,
    portable_parameter,
    validate_values,
)
from qdash.common.config.topology import load_topology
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
    ProjectImportSelectionModel,
)
from qdash.datamodel.system_info import SystemInfoModel
from qdash.repository.chip import MongoChipRepository
from qdash.repository.deployment import MongoDeploymentRepository
from qdash.repository.project_import import IMPORT_LOCK_TTL, MongoProjectImportRepository

if TYPE_CHECKING:
    from collections.abc import Callable

logger = logging.getLogger(__name__)

_TARGET_TYPES: tuple[ImportParameterTargetType, ...] = ("qubit", "coupling")


@dataclass(frozen=True)
class _Prepared:
    """One consistent read of the source and destination, and the plan built from it."""

    snapshot: ImportSnapshot
    plan: ImportPlan
    source_entities: SourceEntities
    token: str


@dataclass(frozen=True)
class _ImportRun:
    """Who runs one import, and under which identifiers it records its writes."""

    import_id: str
    destination_project_id: str
    request: ProjectImportRequest
    load_source: Callable[[], LoadedSource]
    actor: str
    actor_user_id: str | None
    lock_epoch: int

    @property
    def chip_id(self) -> str:
        return self.request.resolved_target_chip_id


class ProjectImportService:
    """Preview and run selective imports into a project, and export calibration archives."""

    def __init__(
        self,
        repository: MongoProjectImportRepository | None = None,
        chip_repository: MongoChipRepository | None = None,
        provenance: ImportProvenance | None = None,
        staging: ArchiveStagingStore | None = None,
        deployment: MongoDeploymentRepository | None = None,
    ) -> None:
        self._repo = repository or MongoProjectImportRepository()
        self._chips = chip_repository or MongoChipRepository()
        self._provenance = provenance or ImportProvenance()
        self._staging = staging or ArchiveStagingStore()
        self._deployment = deployment or MongoDeploymentRepository()

    def preview(
        self, *, destination_project_id: str, request: ProjectImportRequest
    ) -> ProjectImportPreviewResponse:
        """Classify every selected item without writing anything."""
        return self._preview(
            destination_project_id, request, self._load_project(destination_project_id, request)
        )

    def _preview(
        self, destination_project_id: str, request: ProjectImportRequest, loaded: LoadedSource
    ) -> ProjectImportPreviewResponse:
        prepared = self._prepare_from_source(destination_project_id, request, loaded)
        repairs = find_repairs(
            repository=self._repo,
            provenance=self._provenance,
            destination_project_id=destination_project_id,
            request=request,
            plan=prepared.plan,
            snapshot=prepared.snapshot,
            # While another import holds the lock, its running record is not abandoned.
            running_before=(
                now() - IMPORT_LOCK_TTL
                if self._repo.lock_held(
                    project_id=destination_project_id, chip_id=request.resolved_target_chip_id
                )
                else now()
            ),
        )
        return ProjectImportPreviewResponse(
            destination_project_id=destination_project_id,
            source_project_id=request.source_project_id,
            source_chip_id=request.source_chip_id,
            target_chip_id=request.resolved_target_chip_id,
            target_chip_exists=prepared.snapshot.destination_chip is not None,
            conflict_policy=request.conflict_policy,
            counts=prepared.plan.counts(),
            items=prepared.plan.preview_items,
            repair_count=len(repairs),
            preview_token=prepared.token,
        )

    def apply(
        self,
        *,
        destination_project_id: str,
        request: ProjectImportApplyRequest,
        actor: str,
        actor_user_id: str | None,
    ) -> ProjectImportRecordResponse:
        """Import the selected items and record the import.

        The plan is rebuilt from current data rather than taken from the client. With a
        ``preview_token``, an import whose source or destination changed since that preview
        is refused, so it never writes something other than what the caller reviewed.

        Raises:
            ConflictError: Another import into the destination chip is running, or the
                state no longer matches ``preview_token``.
        """
        selection = request.selection()
        return self._run_import(
            destination_project_id=destination_project_id,
            request=selection,
            load_source=lambda: self._load_project(destination_project_id, selection),
            token=request.preview_token,
            actor=actor,
            actor_user_id=actor_user_id,
        )

    def _run_import(
        self,
        *,
        destination_project_id: str,
        request: ProjectImportRequest,
        load_source: Callable[[], LoadedSource],
        token: str | None,
        actor: str,
        actor_user_id: str | None,
    ) -> ProjectImportRecordResponse:
        """Import from a source of either kind while holding the destination chip's lock."""
        import_id = uuid.uuid4().hex
        chip_id = request.resolved_target_chip_id
        epoch = self._repo.acquire_import_lock(
            project_id=destination_project_id, chip_id=chip_id, import_id=import_id
        )
        if epoch is None:
            raise ConflictError(
                f"Another import into chip '{chip_id}' is running; try again when it finishes"
            )
        run = _ImportRun(
            import_id=import_id,
            destination_project_id=destination_project_id,
            request=request,
            load_source=load_source,
            actor=actor,
            actor_user_id=actor_user_id,
            lock_epoch=epoch,
        )
        try:
            return self._apply_locked(run, token)
        finally:
            self._repo.release_import_lock(
                project_id=destination_project_id,
                chip_id=chip_id,
                import_id=import_id,
                epoch=epoch,
            )

    def export_calibration_archive(
        self, *, project_id: str, request: ProjectExportRequest
    ) -> tuple[str, bytes]:
        """A file name and the bytes of an archive of the chip's selected calibration data.

        The project is only read. The archive holds the parameters an import of the same
        selection would plan, checked the same way, so an export this returns can be imported.

        Raises:
            NotFoundError: The project has no such chip.
            ValidationError: A selected qubit or coupling does not exist, a selected value
                is not valid, the chip's topology is unavailable, or the selection is too large.
        """
        selection = request.to_import_request(project_id)
        chip = self._find_source_chip(selection)
        stored = self._read_targets(project_id, request.chip_id, request.include_parameters)
        selected: dict[ImportParameterTargetType, list[str]] = {
            "qubit": request.qids,
            "coupling": request.coupling_ids,
        }
        targets: dict[ImportParameterTargetType, TargetData] = {}
        for target_type in _TARGET_TYPES:
            targets[target_type] = {
                qid: {
                    name: portable_parameter(parameter)
                    for name, value in data.items()
                    if (parameter := as_parameter(value)) is not None
                }
                for qid, data in stored[target_type].items()
                if qid in selected[target_type] or not (request.qids or request.coupling_ids)
            }
            missing = [qid for qid in selected[target_type] if qid not in targets[target_type]]
            if missing and request.include_parameters:
                raise ValidationError(
                    f"Chip '{request.chip_id}' has no {target_type} '{missing[0]}'",
                    status_code=422,
                )
        source = ImportSource(
            source_kind="project", source_project_id=project_id, source_chip_id=request.chip_id
        )
        # Planning against an empty destination applies the import's own selection rules.
        plan = build_plan(
            selection,
            ImportSnapshot(
                source=source,
                source_chip=chip,
                destination_chip=None,
                source_targets=targets,
                destination_targets={"qubit": {}, "coupling": {}},
                lineage={},
            ),
            max_items=MAX_IMPORT_ITEMS,
        )
        validate_values(plan.items)
        entities = self._provenance.source_entities(source, plan)
        exported: dict[ImportParameterTargetType, TargetData] = {
            target_type: {qid: {} for qid in targets[target_type]} for target_type in _TARGET_TYPES
        }
        entity_ids: dict[str, str] = {}
        for item in plan.items:
            key = item.parameter_key
            if key is None or item.source_parameter is None:
                continue
            target_type, qid, name = key
            exported[target_type][qid][name] = item.source_parameter
            entity_id = entities.get((qid, name))
            if entity_id is not None:
                entity_ids[entity_key(target_type, qid, name)] = entity_id
        content = write_archive(
            build_payload(
                chip=chip,
                qubits=exported["qubit"],
                couplings=exported["coupling"],
                source_entities=entity_ids,
            ),
            source_project_id=project_id,
            source_namespace=self._deployment.namespace(),
            selection=ProjectImportSelectionModel.model_validate(
                request.model_dump(exclude={"chip_id"})
            ),
        )
        return f"{request.chip_id}.qdash.zip", content

    def preview_archive(
        self,
        *,
        destination_project_id: str,
        stream: BinaryIO,
        filename: str,
        options: ProjectArchiveImportOptions,
        actor: str,
        actor_user_id: str | None,
    ) -> ProjectArchiveImportPreviewResponse:
        """Stage an uploaded archive for its uploader and preview importing it."""
        staged = self._staging.stage(
            project_id=destination_project_id,
            actor=actor,
            actor_user_id=actor_user_id,
            stream=stream,
            filename=filename,
        )
        try:
            return self._preview_staged(destination_project_id, staged, options)
        except Exception:
            # The caller never learns the archive's ID, so nothing could use it.
            self._staging.delete(project_id=destination_project_id, archive_id=staged.archive_id)
            raise

    def repreview_archive(
        self,
        *,
        destination_project_id: str,
        archive_id: str,
        options: ProjectArchiveImportOptions,
        actor: str,
        actor_user_id: str | None,
    ) -> ProjectArchiveImportPreviewResponse:
        """Preview an archive the same user staged earlier, with other options."""
        staged = self._staging.load(
            project_id=destination_project_id,
            archive_id=archive_id,
            actor=actor,
            actor_user_id=actor_user_id,
        )
        return self._preview_staged(destination_project_id, staged, options)

    def apply_archive(
        self,
        *,
        destination_project_id: str,
        request: ProjectArchiveImportApplyRequest,
        actor: str,
        actor_user_id: str | None,
    ) -> ProjectImportRecordResponse:
        """Import from an archive the same user staged, then remove it.

        ``preview_token`` is required, so an archive import never writes something its caller
        did not review. The archive stays staged when the import is refused or fails, so it can
        be previewed again and retried.

        Raises:
            ConflictError: As for ``apply``.
            NotFoundError: The archive expired, was imported already, or belongs to another
                user or project.
        """
        staged = self._staging.load(
            project_id=destination_project_id,
            archive_id=request.archive_id,
            actor=actor,
            actor_user_id=actor_user_id,
        )
        selection = _archive_selection(staged, request)
        record = self._run_import(
            destination_project_id=destination_project_id,
            request=selection,
            load_source=lambda: _load_staged(staged, selection),
            token=request.preview_token,
            actor=actor,
            actor_user_id=actor_user_id,
        )
        self._staging.delete(project_id=destination_project_id, archive_id=staged.archive_id)
        return record

    def _preview_staged(
        self,
        destination_project_id: str,
        staged: StagedArchive,
        options: ProjectArchiveImportOptions,
    ) -> ProjectArchiveImportPreviewResponse:
        selection = _archive_selection(staged, options)
        preview = self._preview(destination_project_id, selection, _load_staged(staged, selection))
        manifest = staged.archive.manifest
        return ProjectArchiveImportPreviewResponse(
            **dict(preview),
            archive_id=staged.archive_id,
            source_namespace=manifest.source_namespace,
            archive_digest=staged.digest,
            exported_at=manifest.exported_at,
            source_qdash_version=manifest.qdash_version,
        )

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

    def _require_lock(self, run: _ImportRun) -> None:
        """Stop an import whose lock lapsed and was taken over by another import.

        Raises:
            ConflictError: This import no longer holds the destination chip's lock.
        """
        if not self._repo.has_import_lock(
            project_id=run.destination_project_id,
            chip_id=run.chip_id,
            import_id=run.import_id,
            epoch=run.lock_epoch,
        ):
            raise ConflictError(
                f"The import into chip '{run.chip_id}' ran past its lock and another import "
                "took it over; preview again"
            )

    def _apply_locked(self, run: _ImportRun, token: str | None) -> ProjectImportRecordResponse:
        request = run.request
        prepared = self._prepare_from_source(run.destination_project_id, request, run.load_source())
        if token is not None and token != prepared.token:
            raise ConflictError(
                "The source or destination changed since the preview; preview again"
            )
        plan, snapshot = prepared.plan, prepared.snapshot
        to_apply = [item for item in plan.items if should_apply(item, request)]
        # The lock is held, so any running import record is one that was interrupted.
        repairs = find_repairs(
            repository=self._repo,
            provenance=self._provenance,
            destination_project_id=run.destination_project_id,
            request=request,
            plan=plan,
            snapshot=snapshot,
            running_before=now(),
        )
        validate_values([*to_apply, *(repair.item for repair in repairs)])
        if snapshot.destination_chip is None:
            self._require_known_topology(snapshot)
        progress = ApplyProgress()

        def record(status: ImportStatus) -> ProjectImportRecordModel:
            return build_record(
                import_id=run.import_id,
                destination_project_id=run.destination_project_id,
                request=request,
                source=snapshot.source,
                plan=plan,
                progress=progress,
                actor=run.actor,
                actor_user_id=run.actor_user_id,
                status=status,
            )

        writes = bool(to_apply or repairs or snapshot.destination_chip is None)
        if writes:
            # Audit before the first write, so even an interrupted import leaves a trace.
            self._repo.insert_record(record("running"))
        try:
            if to_apply or repairs:
                progress.activity = self._provenance.start_activity(
                    run.destination_project_id, run.chip_id, import_id=run.import_id
                )
            self._apply_chip(run, snapshot, progress)
            if progress.activity is not None:
                self._apply_parameters(run, to_apply, progress, snapshot, prepared.source_entities)
                self._apply_repairs(
                    run, repairs, progress, snapshot.source, prepared.source_entities
                )
            final = record("completed")
            stored = self._repo.finish_record(final) if writes else self._repo.insert_record(final)
        except AppError:
            self._record_failure(record, progress, run.import_id)
            raise
        except Exception as exc:
            self._record_failure(record, progress, run.import_id)
            logger.exception(
                "Import %s from %s source %s chip %s into project %s failed",
                run.import_id,
                snapshot.source.source_kind,
                request.source_project_id,
                request.source_chip_id,
                run.destination_project_id,
            )
            raise OperationFailedError(
                code="project_import_failed", message="The project import failed"
            ) from exc
        self._provenance.finish_activity(progress.activity, "completed")
        logger.info(
            "Imported %d item(s) from %s source %s chip %s into project %s chip %s (user %s)",
            stored.counts.applied_count,
            snapshot.source.source_kind,
            request.source_project_id,
            request.source_chip_id,
            run.destination_project_id,
            run.chip_id,
            run.actor,
        )
        return to_record_response(stored)

    def _prepare_from_source(
        self, destination_project_id: str, request: ProjectImportRequest, loaded: LoadedSource
    ) -> _Prepared:
        snapshot = self._snapshot(destination_project_id, request, loaded)
        require_compatible_chips(snapshot, request.resolved_target_chip_id)
        plan = build_plan(request, snapshot, max_items=MAX_IMPORT_ITEMS)
        source_entities = (
            self._provenance.source_entities(snapshot.source, plan)
            if loaded.external_entities is None
            else _planned_entities(loaded.external_entities, plan)
        )
        token = preview_token(
            destination_project_id=destination_project_id,
            request=request,
            snapshot=snapshot,
            plan=plan,
            source_entities=source_entities,
        )
        return _Prepared(snapshot=snapshot, plan=plan, source_entities=source_entities, token=token)

    def _load_project(
        self, destination_project_id: str, request: ProjectImportRequest
    ) -> LoadedSource:
        """Read the source chip and its parameters from a local project."""
        if request.source_project_id == destination_project_id:
            raise ValidationError("The source and destination projects must differ")
        return LoadedSource(
            source=ImportSource(
                source_kind="project",
                source_project_id=request.source_project_id,
                source_chip_id=request.source_chip_id,
            ),
            chip=self._find_source_chip(request),
            targets=self._read_targets(
                request.source_project_id, request.source_chip_id, request.include_parameters
            ),
        )

    def _find_source_chip(self, request: ProjectImportRequest) -> ChipModel:
        source_chip = self._chips.find_by_id(request.source_project_id, request.source_chip_id)
        if source_chip is None:
            raise NotFoundError(
                f"Chip '{request.source_chip_id}' not found in project "
                f"'{request.source_project_id}'"
            )
        return source_chip

    def _read_targets(
        self, project_id: str, chip_id: str, include_parameters: bool
    ) -> dict[ImportParameterTargetType, TargetData]:
        return {
            target_type: (
                self._repo.get_target_data(
                    project_id=project_id, chip_id=chip_id, target_type=target_type
                )
                if include_parameters
                else {}
            )
            for target_type in _TARGET_TYPES
        }

    def _snapshot(
        self, destination_project_id: str, request: ProjectImportRequest, loaded: LoadedSource
    ) -> ImportSnapshot:
        target_chip_id = request.resolved_target_chip_id
        destination_targets = self._read_targets(
            destination_project_id, target_chip_id, request.include_parameters
        )
        lineage = {
            key: LineageRef(
                source_project_id=doc.source_project_id,
                source_chip_id=doc.source_chip_id,
                fingerprint=doc.fingerprint,
                import_id=doc.import_id,
                imported_at=doc.imported_at,
                source_kind=doc.source_kind,
                source_namespace=doc.source_namespace,
            )
            for key, doc in self._repo.get_lineage(
                project_id=destination_project_id, chip_id=target_chip_id
            ).items()
        }
        return ImportSnapshot(
            source=loaded.source,
            source_chip=loaded.chip,
            destination_chip=self._chips.find_by_id(destination_project_id, target_chip_id),
            source_targets=loaded.targets,
            destination_targets=destination_targets,
            lineage=lineage,
        )

    @staticmethod
    def _require_known_topology(snapshot: ImportSnapshot) -> None:
        """Refuse to create a chip whose topology this deployment cannot lay out.

        A created chip gets a row per topology qubit and coupling, so the topology must load
        and match the chip size before anything is written.
        """
        source = snapshot.source_chip
        topology_id = source.topology_id or f"square-lattice-mux-{source.size}"
        try:
            topology = load_topology(topology_id)
        except (FileNotFoundError, ValueError) as exc:
            raise ValidationError(
                f"Topology '{topology_id}' of the source chip is not available here, so the "
                "destination chip cannot be created",
                status_code=422,
            ) from exc
        if topology.num_qubits != source.size:
            raise ValidationError(
                f"The source chip size {source.size} does not match its topology "
                f"'{topology_id}' with {topology.num_qubits} qubits",
                status_code=422,
            )

    def _record_failure(
        self,
        record: Callable[[ImportStatus], ProjectImportRecordModel],
        progress: ApplyProgress,
        import_id: str,
    ) -> None:
        """Mark the activity failed and audit whatever the import already wrote."""
        self._provenance.finish_activity(progress.activity, "failed")
        try:
            self._repo.finish_record(record("failed"))
        except Exception:
            logger.exception(
                "Import %s failed after writing %d item(s), and recording its audit failed",
                import_id,
                len(progress.applied),
            )

    def _apply_chip(
        self, run: _ImportRun, snapshot: ImportSnapshot, progress: ApplyProgress
    ) -> None:
        """Create the destination chip with a row per topology qubit and coupling.

        An existing chip already has the source's layout (see ``require_compatible_chips``),
        so an import never rewrites it.
        """
        if snapshot.destination_chip is not None:
            return
        source_chip = snapshot.source_chip
        try:
            self._chips.create(
                ChipModel(
                    project_id=run.destination_project_id,
                    chip_id=run.chip_id,
                    username=run.actor,
                    size=source_chip.size,
                    topology_id=source_chip.topology_id,
                    installed_at=now(),
                    system_info=SystemInfoModel(),
                )
            )
        except ValueError as exc:
            raise ConflictError(
                f"Chip '{run.chip_id}' was created in the destination after the preview; "
                "preview again"
            ) from exc
        progress.chip_created = True
        progress.chip_applied = True
        # Every element of the layout exists from the start, as for a chip created directly,
        # so later calibration of an unselected qubit or coupling has a row to update.
        ChipInitializer.ensure_topology_documents(
            project_id=run.destination_project_id,
            chip_id=run.chip_id,
            topology_id=source_chip.topology_id,
            size=source_chip.size,
        )

    def _apply_parameters(
        self,
        run: _ImportRun,
        to_apply: list[PlannedItem],
        progress: ApplyProgress,
        snapshot: ImportSnapshot,
        source_entities: SourceEntities,
    ) -> None:
        """Write the parameters target by target, auditing each write as soon as it lands.

        Each parameter is written only while the destination still holds the value the plan
        observed, under either policy: ``overwrite`` replaces the reviewed destination value,
        never a local change made while the import runs.
        """
        activity = progress.activity
        if activity is None:
            return
        grouped: dict[tuple[ImportParameterTargetType, str], list[PlannedItem]] = defaultdict(list)
        for item in to_apply:
            key = item.parameter_key
            if key is not None and item.source_parameter is not None:
                grouped[(key[0], key[1])].append(item)

        for (target_type, qid), items in grouped.items():
            parameters = {
                item.preview.parameter_name: item.source_parameter
                for item in items
                if item.source_parameter is not None
            }
            observed = snapshot.destination_targets[target_type].get(qid, {})
            applied = {
                item.preview.parameter_name: self._applied_item(item, source_entities)
                for item in items
            }
            # Record what is about to be written first, so an import that stops right after
            # storing a value still leaves the fingerprint a retry needs to complete it. Only
            # the key and hash are kept: a value that never lands must not leave source data.
            self._repo.add_pending_writes(
                import_id=run.import_id,
                items=[
                    ProjectImportItemModel(
                        target_type=item.target_type,
                        qid=item.qid,
                        parameter_name=item.parameter_name,
                        action=item.action,
                        outcome="applied",
                        written_fingerprint=item.written_fingerprint,
                    )
                    for item in applied.values()
                ],
            )
            self._require_lock(run)
            written = self._repo.write_parameters(
                project_id=run.destination_project_id,
                chip_id=run.chip_id,
                target_type=target_type,
                qid=qid,
                username=run.actor,
                user_id=run.actor_user_id,
                parameters=parameters,
                expected={name: observed.get(name) for name in parameters},
                on_written=lambda name, applied=applied: progress.applied.append(applied[name]),
            )
            self._repo.append_items(
                import_id=run.import_id,
                items=[applied[name] for name in parameters if name in written],
            )
            for name, item in applied.items():
                if name not in written:
                    progress.skipped.append(
                        item.model_copy(
                            update={
                                "action": "conflict",
                                "outcome": "skipped",
                                "reason": "The destination changed while the import ran",
                            }
                        )
                    )
            if not written:
                continue
            self._repo.record_history(
                project_id=run.destination_project_id,
                chip_id=run.chip_id,
                target_type=target_type,
                qid=qid,
                username=run.actor,
                user_id=run.actor_user_id,
            )
            for name in sorted(written, key=list(parameters).index):
                parameter = parameters[name]
                self._save_lineage(run, snapshot.source, target_type, qid, name, parameter)
                self._record_version(run, target_type, qid, name, parameter, activity)

    def _save_lineage(
        self,
        run: _ImportRun,
        source: ImportSource,
        target_type: ImportParameterTargetType,
        qid: str,
        name: str,
        parameter: dict[str, Any],
    ) -> None:
        """Store the parameter's lineage under this import's lock epoch.

        Raises:
            ConflictError: The lock was lost, or a later lock holder already wrote the lineage.
        """
        self._require_lock(run)
        saved = self._repo.save_lineage(
            ProjectImportLineageModel(
                project_id=run.destination_project_id,
                chip_id=run.chip_id,
                target_type=target_type,
                qid=qid,
                parameter_name=name,
                source_project_id=source.source_project_id,
                source_chip_id=source.source_chip_id,
                fingerprint=parameter_fingerprint(parameter),
                import_id=run.import_id,
                lock_epoch=run.lock_epoch,
                source_kind=source.source_kind,
                source_namespace=source.source_namespace,
            )
        )
        if not saved:
            raise ConflictError(
                f"A later import into chip '{run.chip_id}' already recorded {qid} {name}; "
                "preview again"
            )

    def _apply_repairs(
        self,
        run: _ImportRun,
        repairs: list[Repair],
        progress: ApplyProgress,
        source: ImportSource,
        source_entities: SourceEntities,
    ) -> None:
        activity = progress.activity
        if activity is None or not repairs:
            return
        self._require_lock(run)
        # Re-read each value just before completing its records: one edited locally since
        # the repair was planned is no longer what the interrupted import wrote.
        repairs = [repair for repair in repairs if self._still_written(run, repair)]
        if not repairs:
            return
        targets: dict[tuple[ImportParameterTargetType, str], None] = {}
        repaired: list[ProjectImportItemModel] = []
        for repair in repairs:
            key = repair.item.parameter_key
            if key is not None:
                targets[(key[0], key[1])] = None
            repaired.append(self._applied_item(repair.item, source_entities))
        progress.applied.extend(repaired)
        self._repo.append_items(import_id=run.import_id, items=repaired)
        # The failed import may also have stopped before the history snapshot. Record it before
        # completing lineage and provenance: a repair is detected only through that gap, so a
        # history failure here must leave it open for the next retry. Recording again replaces
        # the same day's snapshot, so it is safe when the earlier snapshot did succeed.
        for target_type, qid in targets:
            self._repo.record_history(
                project_id=run.destination_project_id,
                chip_id=run.chip_id,
                target_type=target_type,
                qid=qid,
                username=run.actor,
                user_id=run.actor_user_id,
            )
        for repair in repairs:
            key = repair.item.parameter_key
            if key is None:
                continue
            target_type, qid, name = key
            parameter = repair.item.source_parameter or {}
            if not self._still_written(run, repair):
                continue
            if repair.lineage:
                self._save_lineage(run, source, target_type, qid, name, parameter)
            if repair.version:
                self._record_version(run, target_type, qid, name, parameter, activity)

    def _record_version(
        self,
        run: _ImportRun,
        target_type: ImportParameterTargetType,
        qid: str,
        name: str,
        parameter: dict[str, Any],
        activity: ImportActivity,
    ) -> None:
        """Record the parameter's provenance while, and only while, this import owns it."""
        self._require_lock(run)
        self._provenance.record_version(
            run.destination_project_id,
            run.chip_id,
            qid,
            name,
            parameter,
            activity=activity,
            still_owner=lambda: self._still_owner(run, target_type, qid, name),
        )

    def _still_owner(
        self, run: _ImportRun, target_type: ImportParameterTargetType, qid: str, name: str
    ) -> bool:
        """Whether this import still holds the lock, and no later lock holder wrote the lineage."""
        if not self._repo.has_import_lock(
            project_id=run.destination_project_id,
            chip_id=run.chip_id,
            import_id=run.import_id,
            epoch=run.lock_epoch,
        ):
            return False
        epoch = self._repo.lineage_epoch(
            project_id=run.destination_project_id,
            chip_id=run.chip_id,
            target_type=target_type,
            qid=qid,
            name=name,
        )
        return epoch is None or epoch <= run.lock_epoch

    def _still_written(self, run: _ImportRun, repair: Repair) -> bool:
        """Whether the destination still holds the value the interrupted import wrote."""
        key = repair.item.parameter_key
        if key is None or repair.item.source_parameter is None:
            return False
        target_type, qid, name = key
        current = self._repo.get_parameter(
            project_id=run.destination_project_id,
            chip_id=run.chip_id,
            target_type=target_type,
            qid=qid,
            name=name,
        )
        return isinstance(current, dict) and parameter_fingerprint(
            current
        ) == parameter_fingerprint(repair.item.source_parameter)

    @staticmethod
    def _applied_item(item: PlannedItem, source_entities: SourceEntities) -> ProjectImportItemModel:
        preview = item.preview
        parameter = item.source_parameter or {}
        return ProjectImportItemModel(
            target_type=preview.target_type,
            qid=preview.qid,
            parameter_name=preview.parameter_name,
            action=preview.action,
            outcome="applied",
            reason=preview.reason,
            source_value=parameter.get("value"),
            destination_value=preview.destination_value,
            source_calibrated_at=as_datetime(parameter.get("calibrated_at")),
            source_execution_id=str(parameter.get("execution_id") or ""),
            source_task_id=str(parameter.get("task_id") or ""),
            source_entity_id=source_entities.get((preview.qid, preview.parameter_name)),
            written_fingerprint=parameter_fingerprint(parameter),
        )


def _archive_selection(
    staged: StagedArchive, options: ProjectArchiveImportOptions
) -> ProjectImportRequest:
    manifest = staged.archive.manifest
    return options.to_import_request(
        source_project_id=manifest.source_project_id, source_chip_id=manifest.source_chip_id
    )


def _load_staged(staged: StagedArchive, request: ProjectImportRequest) -> LoadedSource:
    return archive_source(
        staged.archive, staged.digest, include_parameters=request.include_parameters
    )


def _planned_entities(entities: SourceEntities, plan: ImportPlan) -> SourceEntities:
    """The external version ID of each planned parameter."""
    return {
        (key[1], key[2]): entities.get((key[1], key[2]))
        for item in plan.items
        if (key := item.parameter_key) is not None and item.source_parameter is not None
    }
