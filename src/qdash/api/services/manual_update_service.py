"""Manual parameter update service.

Applies UI edits to the calibration database and, when the default backend syncs
parameter YAML, to the mapped files in its configuration tree,
with provenance tracking for audit trail.
"""

from __future__ import annotations

import logging
import uuid
from typing import TYPE_CHECKING, Any

import plotly.graph_objects as go
import plotly.io as pio
from fastapi import HTTPException

from qdash.api.lib.backend_leases import hold_for_request
from qdash.api.lib.errors import ValidationError
from qdash.api.schemas.calibration import (
    CalibrationGitHubSync,
    CalibrationParameterDeleteResponse,
    ManualEditItem,
    ManualEditsResponse,
    ManualParameterUpdateRequest,
    ManualParameterUpdateResponse,
)
from qdash.api.services.backend_parameter_files import BackendParameterFiles, calibration_target
from qdash.api.services.calibration_github_service import CalibrationGitHubService
from qdash.common.config.path_resolver import (
    PathOutsideCalibData,
    calib_data_roots,
    resolve_active_calib_data_path,
    resolve_served_calib_data_path,
    to_portable_calib_data_paths,
)
from qdash.common.errors import AppError, ConflictError
from qdash.common.plugins import emit_event
from qdash.common.utils.datetime import now
from qdash.datamodel.system_info import SystemInfoModel
from qdash.plugin_sdk import ParametersUpdatedEvent
from qdash.repository.backend_apply_lease import BackendApplyLeaseLostError, LeaseHolder
from qdash.repository.calibration_state import (
    CalibrationStateStore,
    CalibrationWriteOptions,
    MongoCalibrationStateStore,
    check_parameters,
)
from qdash.repository.filesystem import FilesystemCalibDataSaver
from qdash.repository.provenance import (
    MongoActivityRepository,
    MongoParameterVersionRepository,
    MongoProvenanceRelationRepository,
    ProvenanceRelationType,
)
from qdash.repository.task_result_history import (
    MongoTaskResultHistoryRepository,
    TaskResultHistoryRecord,
)
from qdash.repository.task_result_record import MongoTaskResultRecordRepository

if TYPE_CHECKING:
    from pathlib import Path

    from qdash.repository.backend_apply_lease import HeldBackendResources

logger = logging.getLogger(__name__)

# Operational parameters an operator may correct from each spectroscopy result.
# Measured values (``resonator_frequency``, ``coarse_qubit_frequency``) and
# diagnostics stay as recorded; see docs/src/content/docs/developer-guide/workflow/frequency-parameter-policy.mdx.
_MANUALLY_CORRECTABLE_PARAMETERS: dict[str, frozenset[str]] = {
    "CheckResonatorSpectroscopy": frozenset({"readout_frequency", "readout_amplitude"}),
    "CheckQubitSpectroscopy": frozenset({"control_frequency", "coarse_control_amplitude"}),
}


class ManualUpdateService:
    """Service for manually updating calibration parameters."""

    def __init__(
        self,
        calibration_state: CalibrationStateStore | None = None,
        activity_repo: MongoActivityRepository | None = None,
        param_version_repo: MongoParameterVersionRepository | None = None,
        relation_repo: MongoProvenanceRelationRepository | None = None,
        task_result_repo: MongoTaskResultHistoryRepository | None = None,
        task_result_record_repo: MongoTaskResultRecordRepository | None = None,
    ) -> None:
        self._calibration_state = calibration_state or MongoCalibrationStateStore()
        self._activity_repo = activity_repo or MongoActivityRepository()
        self._param_version_repo = param_version_repo or MongoParameterVersionRepository()
        self._relation_repo = relation_repo or MongoProvenanceRelationRepository()
        self._task_results = task_result_repo or MongoTaskResultHistoryRepository()
        self._task_result_records = task_result_record_repo or MongoTaskResultRecordRepository()

    def update_parameters(
        self,
        request: ManualParameterUpdateRequest,
        project_id: str,
        username: str,
        backend: str | None = None,
    ) -> ManualParameterUpdateResponse:
        """Update calibration parameters and record provenance.

        ``backend`` selects the manifest whose configuration tree the edit is written to
        and published from; None means the deployment's default backend.

        The leases on the parameter files are held from before the first record of the edit
        until its publication, so nothing replaces the files in between. Raises
        ``ConflictError``, with nothing recorded, when they are not free in time.
        """
        source_doc = self._validate_source_task(request, project_id)
        try:
            check_parameters(request.parameters)
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc
        execution_id = f"manual-edit-{uuid.uuid4().hex[:8]}"
        task_id = f"manual-edit-{uuid.uuid4().hex[:8]}"
        files = BackendParameterFiles.find(
            project_id=project_id,
            chip_id=request.chip_id,
            qid=request.qid,
            parameters=request.parameters,
            backend=backend,
        )
        if files is None:
            return self._update_parameters(
                request, project_id, username, backend, source_doc, execution_id, task_id
            )
        holder = LeaseHolder(
            holder_id=f"manual-edit:{task_id}", description=f"the manual edit {task_id}"
        )
        with hold_for_request(files.claims(), holder) as resources:
            return self._update_parameters(
                request,
                project_id,
                username,
                backend,
                source_doc,
                execution_id,
                task_id,
                files=files,
                resources=resources,
            )

    def _update_parameters(
        self,
        request: ManualParameterUpdateRequest,
        project_id: str,
        username: str,
        backend: str | None,
        source_doc: TaskResultHistoryRecord,
        execution_id: str,
        task_id: str,
        *,
        files: BackendParameterFiles | None = None,
        resources: HeldBackendResources | None = None,
    ) -> ManualParameterUpdateResponse:
        """Record, apply, and publish a validated edit, whose ``files`` are leased."""
        is_coupling = "-" in request.qid
        start_time = now()

        # Create provenance activity
        activity = self._activity_repo.create_activity(
            execution_id=execution_id,
            task_id=task_id,
            task_name="ManualParameterEdit",
            project_id=project_id,
            task_type="manual_edit",
            qid=request.qid,
            chip_id=request.chip_id,
            started_at=start_time,
            status="running",
        )

        # Build output_parameters dict for repository
        output_parameters: dict[str, Any] = {}
        for param_name, param_data in request.parameters.items():
            output_parameters[param_name] = {
                "value": param_data.get("value"),
                "unit": param_data.get("unit", ""),
                "description": param_data.get("description", f"Manually edited ({param_name})"),
            }

        figure_paths: list[str] = []
        json_figure_paths: list[str] = []
        task_result: TaskResultHistoryRecord | None = None
        try:
            figure_paths, json_figure_paths = self._save_correction_figure(
                source_doc=source_doc,
                request=request,
            )

            # Record in TaskResultHistory so metrics page picks up the new values.
            task_type = "coupling" if is_coupling else "qubit"
            task_result = TaskResultHistoryRecord(
                project_id=project_id,
                username=username,
                task_id=task_id,
                name="ManualParameterEdit",
                upstream_id="",
                status="completed",
                message=f"Manual parameter edit by {username}",
                input_parameters={},
                output_parameters=output_parameters,
                output_parameter_names=list(output_parameters.keys()),
                run_parameters={},
                note=(
                    {"manual_correction": request.correction_point.model_dump()}
                    if request.correction_point is not None
                    else {}
                ),
                figure_path=to_portable_calib_data_paths(figure_paths),
                json_figure_path=to_portable_calib_data_paths(json_figure_paths),
                raw_data_path=[],
                start_at=start_time,
                end_at=start_time,
                elapsed_time=0.0,
                task_type=task_type,
                system_info=SystemInfoModel(),
                qid=request.qid,
                execution_id=execution_id,
                tags=["manual-edit"],
                chip_id=request.chip_id,
                source_task_id=source_doc.task_id,
            )
            self._task_result_records.insert(task_result)

            # Persist audit records before applying calibration values. Keep YAML locks held
            # through the database write so a failed commit can restore the original files.
            self._apply_edit(request, project_id, username, output_parameters, files, resources)
        except Exception as exc:
            try:
                activity.status = "failed"
                activity.ended_at = now()
                activity.save()
                if task_result is not None:
                    task_result.status = "failed"
                    task_result.message = f"Manual parameter edit failed for {username}: {exc}"
                    task_result.figure_path = []
                    task_result.json_figure_path = []
                    self._task_result_records.save(task_result)
            except Exception:
                logger.exception("Failed to persist manual correction failure state")
            finally:
                self._remove_correction_artifacts(figure_paths, json_figure_paths)
            raise

        # The values are committed by now, so a storage failure below must neither fail the edit
        # nor reach the cleanup above, which would mark it failed and delete its figures. Only
        # application errors, which these writes do not raise, pass through. Only a committed
        # edit becomes the current parameter version: creating a version invalidates the
        # previous one, so a failed edit must never reach provenance.
        try:
            self._record_provenance(
                request,
                project_id=project_id,
                execution_id=execution_id,
                task_id=task_id,
                activity_id=activity.activity_id,
                source_task_id=source_doc.task_id,
            )
        except (AppError, HTTPException):
            raise
        except Exception:
            logger.exception(
                "Manual parameter edit %s for chip=%s, qid=%s was committed to the backend "
                "and database, but recording its provenance failed",
                task_id,
                request.chip_id,
                request.qid,
            )
        try:
            activity.status = "completed"
            activity.ended_at = now()
            activity.save()
        except (AppError, HTTPException):
            raise
        except Exception:
            logger.exception(
                "Manual parameter edit %s for chip=%s, qid=%s was committed to the backend "
                "and database, but marking its activity completed failed",
                task_id,
                request.chip_id,
                request.qid,
            )

        logger.info(
            "Manual parameter update: chip=%s, qid=%s, params=%s, user=%s",
            request.chip_id,
            request.qid,
            list(request.parameters.keys()),
            username,
        )
        emit_event(
            ParametersUpdatedEvent(
                project_id=project_id,
                chip_id=request.chip_id,
                qid=request.qid,
                parameter_names=tuple(request.parameters),
                source="manual_edit",
                username=username,
            )
        )

        return ManualParameterUpdateResponse(
            updated_count=len(request.parameters),
            task_id=task_id,
            execution_id=execution_id,
            provenance_activity_id=activity.activity_id,
            github_sync=CalibrationGitHubService(self._calibration_state).sync(
                task_result, backend, resources=resources
            ),
        )

    def _record_provenance(
        self,
        request: ManualParameterUpdateRequest,
        *,
        project_id: str,
        execution_id: str,
        task_id: str,
        activity_id: str,
        source_task_id: str,
    ) -> None:
        """Record the edited values as new parameter versions generated by ``activity_id``."""
        for param_name, param_data in request.parameters.items():
            value = param_data.get("value")
            unit = param_data.get("unit", "")
            if isinstance(value, float):
                value_type = "float"
            elif isinstance(value, int):
                value_type = "int"
            else:
                value_type = "str"
                value = str(value)

            param_version = self._param_version_repo.create_version(
                parameter_name=param_name,
                qid=request.qid,
                value=value,
                execution_id=execution_id,
                task_id=task_id,
                project_id=project_id,
                task_name="ManualParameterEdit",
                chip_id=request.chip_id,
                unit=unit,
                error=0.0,
                value_type=value_type,
            )

            self._relation_repo.create_relation(
                relation_type=ProvenanceRelationType.GENERATED_BY,
                source_type="entity",
                source_id=param_version.entity_id,
                target_type="activity",
                target_id=activity_id,
                project_id=project_id,
                execution_id=execution_id,
            )

        for source_version in self._param_version_repo.get_by_task(
            project_id=project_id, task_id=source_task_id
        ):
            self._relation_repo.create_relation(
                relation_type=ProvenanceRelationType.USED,
                source_type="activity",
                source_id=activity_id,
                target_type="entity",
                target_id=source_version.entity_id,
                project_id=project_id,
                execution_id=execution_id,
            )

    def delete_parameter(
        self,
        *,
        chip_id: str,
        qid: str,
        parameter_name: str,
        project_id: str,
        username: str,
    ) -> CalibrationParameterDeleteResponse:
        """Delete one current calibration value while retaining historical snapshots."""
        try:
            self._calibration_state.delete_parameter(
                calibration_target(project_id, chip_id, qid),
                parameter_name,
                CalibrationWriteOptions(username=username, source="manual"),
            )
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        self._param_version_repo.invalidate_current(
            project_id=project_id,
            parameter_name=parameter_name,
            qid=qid,
            chip_id=chip_id,
        )

        logger.info(
            "Deleted calibration parameter: project=%s, chip=%s, qid=%s, parameter=%s, user=%s",
            project_id,
            chip_id,
            qid,
            parameter_name,
            username,
        )
        return CalibrationParameterDeleteResponse(
            chip_id=chip_id,
            qid=qid,
            parameter_name=parameter_name,
        )

    def retry_github_sync(
        self, task_id: str, project_id: str, backend: str | None = None
    ) -> CalibrationGitHubSync:
        """Retry publication with the values stored now, without another calibration edit."""
        result = self._task_result_records.find_by_name_and_status(
            project_id=project_id,
            task_id=task_id,
            name="ManualParameterEdit",
            status="completed",
        )
        if result is None:
            raise HTTPException(status_code=404, detail="Completed manual edit not found")
        return CalibrationGitHubService(self._calibration_state).sync(result, backend)

    def _apply_edit(
        self,
        request: ManualParameterUpdateRequest,
        project_id: str,
        username: str,
        parameters: dict[str, Any],
        files: BackendParameterFiles | None,
        resources: HeldBackendResources | None,
    ) -> None:
        """Write the edit to the backend's files, if any, and to the calibration database.

        The leases are renewed right before each of the two writes. Raises ``ConflictError``
        when another operation took them over: its values are newer than the ones this edit
        was based on.
        """
        if files is None or resources is None:
            self._persist_calibration_values(request, project_id, username, parameters)
            return
        try:
            resources.renew()
            with files.updated(parameters, resources):
                resources.renew()
                self._persist_calibration_values(request, project_id, username, parameters)
        except BackendApplyLeaseLostError as exc:
            raise ConflictError(
                f"{exc}. The edit was not stored; review the current value and try again."
            ) from exc

    def _persist_calibration_values(
        self,
        request: ManualParameterUpdateRequest,
        project_id: str,
        username: str,
        parameters: dict[str, Any],
    ) -> None:
        """Write the edited values; the store reverts them if the history snapshot fails."""
        self._calibration_state.apply_parameters(
            calibration_target(project_id, request.chip_id, request.qid),
            parameters,
            CalibrationWriteOptions(username=username, source="manual"),
        )

    def _validate_source_task(
        self,
        request: ManualParameterUpdateRequest,
        project_id: str,
    ) -> TaskResultHistoryRecord:
        """Validate a correction against the source spectroscopy result.

        Only the operational parameters mapped for the source task may be written.
        Measured frequencies are owned by experiments and are never corrected by hand.
        """
        source_doc = self._task_results.find_by_task_id(
            project_id=project_id, task_id=request.source_task_id
        )
        if source_doc is None:
            raise HTTPException(status_code=404, detail="Source task result not found")
        allowed_names = _MANUALLY_CORRECTABLE_PARAMETERS.get(source_doc.name)
        if allowed_names is None:
            raise HTTPException(
                status_code=400,
                detail=f"Manual correction is not supported for {source_doc.name}",
            )
        if source_doc.chip_id != request.chip_id or source_doc.qid != request.qid:
            raise HTTPException(
                status_code=400,
                detail="Source task result does not match the requested chip and qid",
            )

        unknown_names = sorted(set(request.parameters) - allowed_names)
        if unknown_names:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Parameter(s) not correctable from {source_doc.name}: "
                    f"{', '.join(unknown_names)}. Allowed: {', '.join(sorted(allowed_names))}"
                ),
            )
        return source_doc

    @staticmethod
    def _save_correction_figure(
        source_doc: TaskResultHistoryRecord,
        request: ManualParameterUpdateRequest,
    ) -> tuple[list[str], list[str]]:
        """Persist a marker-overlay figure for later review of a manual correction."""
        if request.correction_point is None:
            return [], []
        if not source_doc.json_figure_path:
            raise HTTPException(
                status_code=400,
                detail="The source task result has no Plotly figure to annotate",
            )

        try:
            source_path = resolve_served_calib_data_path(source_doc.json_figure_path[0])
            output_dir = ManualUpdateService._correction_output_dir(source_path)
        except PathOutsideCalibData:
            raise HTTPException(
                status_code=404, detail="The source Plotly figure is missing"
            ) from None
        if not source_path.exists():
            raise HTTPException(status_code=404, detail="The source Plotly figure is missing")

        try:
            figure = pio.from_json(source_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise HTTPException(
                status_code=400,
                detail=f"Unable to read the source Plotly figure: {error}",
            ) from error

        point = request.correction_point
        figure.add_trace(
            go.Scatter(
                x=[point.x],
                y=[point.y],
                mode="markers+text",
                name="Manual correction",
                text=["Manual correction"],
                textposition="top center",
                marker={"color": "red", "size": 12, "symbol": "x", "line": {"width": 2}},
                hovertemplate="x=%{x}<br>y=%{y}<extra>Manual correction</extra>",
            )
        )
        figure.add_annotation(
            x=point.x,
            y=point.y,
            text=f"Manual correction: x={point.x:.8g}, y={point.y:.8g}",
            showarrow=True,
            arrowhead=2,
            ax=35,
            ay=-35,
        )

        saver = FilesystemCalibDataSaver(str(output_dir.parent))
        return saver.save_figures(
            [figure],
            "ManualParameterEdit",
            "qubit",
            request.qid,
            output_dir=str(output_dir),
        )

    @staticmethod
    def _correction_output_dir(source_path: Path) -> Path:
        """Return the source figure's directory, under the root this process writes to.

        An older record can name a figure under another calibration data root; its correction is
        written at the same place under the active one.
        """
        directory = source_path.parent
        root = next(root for root in calib_data_roots() if directory.is_relative_to(root))
        return resolve_active_calib_data_path(directory.relative_to(root))

    @staticmethod
    def _remove_correction_artifacts(figure_paths: list[str], json_figure_paths: list[str]) -> None:
        """Remove generated correction artifacts after a failed correction write."""
        for artifact_path in [*figure_paths, *json_figure_paths]:
            ManualUpdateService._remove_correction_artifact(artifact_path)

    @staticmethod
    def _remove_correction_artifact(artifact_path: str) -> None:
        """Remove one generated correction artifact without masking the original failure."""
        try:
            resolve_active_calib_data_path(artifact_path).unlink(missing_ok=True)
        except (OSError, PathOutsideCalibData):
            logger.exception("Failed to remove correction artifact %s", artifact_path)

    def get_manual_edits(
        self, project_id: str, qid: str, chip_id: str | None = None
    ) -> ManualEditsResponse:
        """Get all manual edits for a qid (most recent per parameter).

        ``chip_id`` limits the edits to one chip; ``None`` keeps every chip.
        """
        docs = self._param_version_repo.get_recent_by_task_name(
            project_id=project_id,
            qid=qid,
            task_name="ManualParameterEdit",
            limit=100,
            chip_id=chip_id,
        )

        # Keep only the most recent edit per parameter
        seen: set[str] = set()
        edits: list[ManualEditItem] = []
        for doc in docs:
            if doc.parameter_name in seen:
                continue
            seen.add(doc.parameter_name)
            edits.append(
                ManualEditItem(
                    parameter_name=doc.parameter_name,
                    value=doc.value,
                    unit=doc.unit,
                    edited_at=doc.valid_from,
                    execution_id=doc.execution_id,
                )
            )

        return ManualEditsResponse(qid=qid, edits=edits)
