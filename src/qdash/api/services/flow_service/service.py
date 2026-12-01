"""Application service for project flow CRUD, templates and execution."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from qdash.api.lib.python_format import format_source_for_save
from qdash.api.schemas.execution import (
    ExecutionAvailabilityRequest,
    ExecutionAvailabilityResponse,
)
from qdash.api.schemas.flow import (
    ExecuteFlowRequest,
    ExecuteFlowResponse,
    FlowExecutionPlanResponse,
    FlowSummary,
    FlowTemplate,
    FlowTemplateWithCode,
    GetFlowResponse,
    ListFlowsResponse,
    MoveFlowResponse,
    SaveFlowRequest,
    SaveFlowResponse,
)
from qdash.api.services.flow_service.agent_apply import (
    AGENT_CANDIDATE_APPLY_DEPLOYMENT,
    agent_apply_idempotency_key,
    agent_apply_parameters,
)
from qdash.api.services.flow_service.deployment_client import DeploymentServiceClient
from qdash.api.services.flow_service.execution import (
    DispatchResult,
    ExecutionCoordinator,
    FlowDispatchError,
)
from qdash.api.services.flow_service.execution_plan import uses_manual_rounds
from qdash.api.services.flow_service.flow_metadata import declared_session_name
from qdash.api.services.flow_service.plan_preview import build_execution_plan
from qdash.api.services.flow_service.prefect_gateway import SystemDeploymentUnavailable
from qdash.api.services.flow_service.source_store import FlowSourceStore
from qdash.api.services.flow_service.target_defaults import (
    flow_parameter_names,
    resolve_target_defaults,
    supported_target_modes,
)
from qdash.api.services.flow_service.templates import TemplateCatalog
from qdash.api.services.flow_service.validation import (
    normalize_folder,
    validate_flow_code,
    validate_flow_name,
)
from qdash.api.services.manual_round_checks import load_chip_round_model
from qdash.common.manual_rounds import MANUAL_TARGET_OVERRIDE_REASON
from qdash.common.mux_mapping import resolve_topology_mux_mapping
from qdash.config import get_settings
from qdash.datamodel.calibration_pipeline import CalibrationPipelineSpec, step_name
from qdash.datamodel.calibration_plan import APPROVED_PLAN_CONTRACT, APPROVED_PLAN_CONTRACT_KEY
from qdash.datamodel.flow_targets import TARGET_CONTEXT_KEY, FlowTargetOverride
from qdash.datamodel.run import RUN_CONTEXT_KEY, RunIdentity
from qdash.repository.run_ledger import NOTE_RUN_KEY, NOTE_SESSION_KEY, UNGROUPED_MARKER

if TYPE_CHECKING:
    from collections.abc import Callable
    from uuid import UUID

    from qdash.repository import MongoExecutionLockRepository, MongoFlowRepository
    from qdash.repository.protocols import ChipRepository

logger = logging.getLogger("uvicorn.app")


class FlowService:
    """Coordinate flow storage, deployment registration and execution dispatch."""

    def __init__(
        self,
        flow_repository: MongoFlowRepository,
        execution_lock_repository: MongoExecutionLockRepository | None = None,
        *,
        coordinator: ExecutionCoordinator | None = None,
        source_store: FlowSourceStore | None = None,
        deployment_client: DeploymentServiceClient | None = None,
        templates: TemplateCatalog | None = None,
        chip_repository: ChipRepository | None = None,
        reconcile_locks: Callable[[str], None] | None = None,
    ) -> None:
        """Wire the flow repository and the collaborators it coordinates."""
        self._flow_repo = flow_repository
        self._chip_repo = chip_repository
        self._coordinator = coordinator or ExecutionCoordinator(
            lock_repository=execution_lock_repository,
            reconcile_locks=reconcile_locks,
        )
        self._sources = source_store or FlowSourceStore()
        self._deployment = deployment_client or DeploymentServiceClient()
        self._templates = templates or TemplateCatalog()

    async def save_flow(
        self,
        request: SaveFlowRequest,
        username: str,
        project_id: str,
    ) -> SaveFlowResponse:
        """Validate, store and deploy a flow, then upsert its metadata.

        On an update with an existing file, a failed registration or metadata
        write puts the previous source back; otherwise it removes the file it
        just wrote. The previous deployment may already have been replaced.
        """
        validate_flow_name(request.name)
        # None keeps the stored folder, so a client that does not know about
        # folders (the Agent's save tool) does not move the flow to the root.
        folder = normalize_folder(request.folder) if request.folder is not None else None

        if request.flow_function_name is None:
            request.flow_function_name = request.name

        # Format first, so the source validated, stored and returned is the same text. A
        # source Ruff cannot parse stays as written and fails validation below.
        request.code = await asyncio.to_thread(format_source_for_save, request.code)

        validate_flow_code(request.code, request.flow_function_name)

        file_path = self._sources.path_for(project_id, request.name)
        # Saves of one flow run one at a time, also across API processes, so a
        # create-only save cannot race another save of the same name.
        async with self._sources.lock(file_path):
            return await self._save_flow_locked(request, username, project_id, file_path, folder)

    async def _save_flow_locked(
        self,
        request: SaveFlowRequest,
        username: str,
        project_id: str,
        file_path: Path,
        folder: str | None,
    ) -> SaveFlowResponse:
        """Save a flow while holding its save lock."""
        flow_function_name = request.flow_function_name or request.name
        file_path_str = str(file_path)
        existing_flow = self._flow_repo.find_by_project_and_name(project_id, request.name)
        if request.create_only and existing_flow is not None:
            raise _flow_exists(request.name)
        old_deployment_id = existing_flow.deployment_id if existing_flow is not None else None

        # Read the old source on an update path, so we can restore it if the
        # registration or the metadata write fails later.
        old_source: str | None = None
        if existing_flow is not None and self._sources.exists(file_path):
            old_source = self._sources.read(file_path)

        if request.create_only:
            try:
                self._sources.create(file_path, request.code)
            except FileExistsError:
                # A source without metadata still belongs to someone; never replace it.
                raise _flow_exists(request.name) from None
        else:
            self._sources.write(file_path, request.code)

        deployment_name = f"{project_id}-{request.name}"
        try:
            deployment_id = await self._deployment.register(
                file_path=str(self._sources.to_deployment_path(file_path)),
                flow_function_name=flow_function_name,
                deployment_name=deployment_name,
                old_deployment_id=old_deployment_id,
            )
            logger.info(f"Registered deployment: {deployment_id}")
        except Exception as exc:
            logger.error(f"Failed to register deployment: {exc}")
            if existing_flow is not None and old_source is not None:
                self._sources.write(file_path, old_source)
            else:
                self._discard_file(file_path)
            raise HTTPException(
                status_code=500,
                detail=f"Failed to register deployment: {exc}",
            ) from exc

        try:
            if existing_flow is not None:
                logger.info(
                    f"[TRACE] save_flow default_run_parameters={request.default_run_parameters}"
                )
                self._flow_repo.update_flow(
                    flow=existing_flow,
                    description=request.description,
                    chip_id=request.chip_id,
                    flow_function_name=flow_function_name,
                    default_parameters=request.default_parameters,
                    default_run_parameters=request.default_run_parameters,
                    file_path=file_path_str,
                    deployment_id=deployment_id,
                    tags=request.tags,
                    folder=folder,
                )
                logger.info(
                    f"Updated flow '{request.name}' in project '{project_id}' by user '{username}'"
                )
                message = f"Flow '{request.name}' updated successfully"
            else:
                self._flow_repo.create_flow(
                    project_id=project_id,
                    name=request.name,
                    username=username,
                    chip_id=request.chip_id,
                    description=request.description,
                    flow_function_name=flow_function_name,
                    default_parameters=request.default_parameters,
                    file_path=file_path_str,
                    deployment_id=deployment_id,
                    tags=request.tags,
                    default_run_parameters=request.default_run_parameters,
                    folder=folder or "",
                )
                logger.info(
                    f"Created new flow '{request.name}' in project '{project_id}'"
                    f" by user '{username}'"
                )
                message = f"Flow '{request.name}' created successfully"
        except DuplicateKeyError as exc:
            # Another writer created the flow after the lookup above.
            logger.error(f"Flow '{request.name}' was created concurrently: {exc}")
            if existing_flow is not None and old_source is not None:
                self._sources.write(file_path, old_source)
            else:
                self._discard_file(file_path)
            raise _flow_exists(request.name) from exc
        except Exception as exc:
            logger.error(f"Failed to save flow to database: {exc}")
            # On an update, restore the previous source rather than deleting
            # the new file. The deployment was already registered against the
            # new path, so removing it would leave a dangling registration.
            # On a create, discard the file so a half-saved flow never keeps
            # a source that is not registered.
            if existing_flow is not None and old_source is not None:
                self._sources.write(file_path, old_source)
            else:
                self._discard_file(file_path)
            raise HTTPException(
                status_code=500,
                detail=f"Failed to save flow metadata: {exc}",
            ) from exc

        return SaveFlowResponse(
            name=request.name,
            file_path=file_path_str,
            message=message,
            code=request.code,
        )

    async def list_flows(self, username: str, project_id: str) -> ListFlowsResponse:
        """List the flows stored for a project."""
        try:
            flows = self._flow_repo.list_by_project(project_id)
            logger.info(
                f"Listed {len(flows)} flows in project '{project_id}' for user '{username}'"
            )

            flow_summaries = [
                FlowSummary(
                    name=flow.name,
                    created_by=flow.username,
                    description=flow.description,
                    chip_id=flow.chip_id,
                    flow_function_name=flow.flow_function_name,
                    created_at=flow.created_at,
                    updated_at=flow.updated_at,
                    tags=flow.tags,
                    folder=flow.folder,
                    file_exists=self._sources.exists(Path(flow.file_path)),
                )
                for flow in flows
            ]

            return ListFlowsResponse(flows=flow_summaries)
        except Exception as exc:
            logger.error(f"Failed to list flows: {exc}")
            raise HTTPException(
                status_code=500,
                detail=f"Failed to list flows: {exc}",
            ) from exc

    async def get_flow(self, name: str, username: str, project_id: str) -> GetFlowResponse:
        """Return a flow's metadata together with its stored source."""
        flow = self._flow_repo.find_by_project_and_name(project_id, name)
        if flow is None:
            raise HTTPException(status_code=404, detail=f"Flow '{name}' not found")

        file_path = Path(flow.file_path)
        if not self._sources.exists(file_path):
            logger.error(f"Flow file not found: {file_path}")
            raise HTTPException(status_code=404, detail=f"Flow file not found: {file_path}")

        code = self._sources.read(file_path)
        logger.info(f"[TRACE] get_flow default_run_parameters={flow.default_run_parameters}")
        return GetFlowResponse(
            name=flow.name,
            created_by=flow.username,
            description=flow.description,
            code=code,
            target_defaults=resolve_target_defaults(
                code, flow.flow_function_name, flow.default_parameters
            ),
            target_modes=supported_target_modes(code, flow.flow_function_name),
            flow_function_name=flow.flow_function_name,
            chip_id=flow.chip_id,
            default_parameters=flow.default_parameters,
            default_run_parameters=flow.default_run_parameters,
            file_path=flow.file_path,
            created_at=flow.created_at,
            updated_at=flow.updated_at,
            tags=flow.tags,
            folder=flow.folder,
        )

    async def move_flow(self, name: str, project_id: str, folder: str) -> MoveFlowResponse:
        """Move a Flow to another folder; only the stored metadata changes.

        The name, file and Prefect deployment stay as they are, so a move is
        instant and cannot break a running or scheduled flow.
        """
        flow = self._flow_repo.find_by_project_and_name(project_id, name)
        if flow is None:
            raise HTTPException(status_code=404, detail=f"Flow '{name}' not found")
        normalized = normalize_folder(folder)
        self._flow_repo.update_flow(flow=flow, folder=normalized)
        logger.info(f"Moved flow '{name}' in project '{project_id}' to folder '{normalized}'")
        return MoveFlowResponse(
            name=name,
            folder=normalized,
            message=f"Flow '{name}' moved to '{normalized or '/'}'",
        )

    async def delete_flow(self, name: str, username: str, project_id: str) -> dict[str, str]:
        """Delete a flow's deployment, source file and metadata."""
        flow = self._flow_repo.find_by_project_and_name(project_id, name)
        if flow is None:
            raise HTTPException(status_code=404, detail=f"Flow '{name}' not found")

        if flow.deployment_id is not None and flow.deployment_id != "":
            await self._coordinator.delete_deployment(str(flow.deployment_id))

        file_path = Path(flow.file_path)
        if self._sources.exists(file_path):
            self._sources.delete(file_path)

        try:
            self._flow_repo.delete_by_project_and_name(project_id, name)
            logger.info(f"Deleted flow '{name}' from project '{project_id}' by user '{username}'")
        except Exception as exc:
            logger.error(f"Failed to delete flow from database: {exc}")
            raise HTTPException(
                status_code=500,
                detail=f"Failed to delete flow metadata: {exc}",
            ) from exc

        return {"message": f"Flow '{name}' deleted successfully"}

    async def execute_flow(
        self,
        name: str,
        request: ExecuteFlowRequest,
        username: str,
        project_id: str,
        calibration_run: RunIdentity | None = None,
    ) -> ExecuteFlowResponse:
        """Execute a saved flow through its Prefect deployment."""
        prepared = self.prepare_flow_run(name, request, username, project_id)
        return await self.dispatch_flow_run(prepared, calibration_run)

    def prepare_flow_run(
        self,
        name: str,
        request: ExecuteFlowRequest,
        username: str,
        project_id: str,
    ) -> PreparedFlowRun:
        """Check a saved flow can run and resolve what its launch sends, launching nothing.

        Every refusal of the request (an unknown flow, no deployment, a target override the
        flow cannot take) is raised here, before a run is recorded or a flow run created.
        """
        flow = self._flow_repo.find_by_project_and_name(project_id, name)
        if flow is None:
            raise HTTPException(status_code=404, detail=f"Flow '{name}' not found")

        if flow.deployment_id is None or flow.deployment_id == "":
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Flow '{name}' has no deployment."
                    " Please re-save the flow to register a deployment."
                ),
            )

        parameters: dict[str, Any] = {
            **flow.default_parameters,
            **request.parameters,
            "username": username,
            "flow_name": name,
            "project_id": project_id,
        }
        if "tags" not in parameters and flow.tags:
            parameters["tags"] = flow.tags

        chip_id = str(parameters.get("chip_id") or flow.chip_id or "").strip()
        run_context: dict[str, Any] = {}
        session_name = self._declared_session_name(flow.file_path, flow.flow_function_name)
        if request.target_override is not None:
            code = self._sources.read(Path(flow.file_path))
            if uses_manual_rounds(code):
                raise HTTPException(status_code=400, detail=MANUAL_TARGET_OVERRIDE_REASON)
            mode = request.target_override.mode
            if mode not in supported_target_modes(code, flow.flow_function_name):
                raise HTTPException(
                    status_code=400,
                    detail=f"Flow '{name}' does not accept {mode} target overrides",
                )
            if mode == "coupling_pairs":
                self._validate_coupling_pairs(project_id, chip_id, request.target_override)
            override = request.target_override.model_dump()
            # Omit unselected modes so workers that predate a mode still parse it.
            run_context[TARGET_CONTEXT_KEY] = request.target_override.model_dump(exclude_none=True)
            accepted = flow_parameter_names(code, flow.flow_function_name)
            # Templates may validate targets before running a calibration. Pass
            # them (and clear the other mode) only when the flow can receive
            # this mode; otherwise saved parameters stay and CalibrationSession.run
            # applies the override from the run context.
            if mode in accepted:
                parameters.update(
                    {key: value for key, value in override.items() if key in accepted}
                )
        return PreparedFlowRun(
            name=name,
            project_id=project_id,
            username=username,
            chip_id=chip_id,
            deployment_id=str(flow.deployment_id),
            parameters=parameters,
            tags=list(parameters.get("tags") or flow.tags or []),
            context=run_context,
            session_name=session_name,
        )

    def _declared_session_name(self, file_path: str, function_name: str) -> str | None:
        """The session name the saved source declares; None when it declares none.

        Parsed, never imported. An unreadable source only loses the name: the launch then
        names its automatic session as a flow without one does.
        """
        try:
            code = self._sources.read(Path(file_path))
        except Exception:
            logger.warning("Could not read flow source %s for its session name", file_path)
            return None
        return declared_session_name(code, function_name)

    async def dispatch_flow_run(
        self,
        prepared: PreparedFlowRun,
        calibration_run: RunIdentity | None = None,
    ) -> ExecuteFlowResponse:
        """Launch a prepared saved-flow run, handing the worker its calibration run."""
        name = prepared.name
        context = with_calibration_run(prepared.context, calibration_run)
        logger.info(
            f"Executing flow '{name}' "
            f"(deployment={prepared.deployment_id}) "
            f"with parameters: {prepared.parameters}"
        )

        try:
            result = await self._coordinator.dispatch_run(
                project_id=prepared.project_id,
                username=prepared.username,
                chip_id=prepared.chip_id,
                name=name,
                deployment_id=prepared.deployment_id,
                parameters=prepared.parameters,
                tags=prepared.tags,
                workflow=True,
                note=calibration_note_of(calibration_run),
                context=context or None,
            )
        except FlowDispatchError as exc:
            logger.error(f"Failed to execute flow: {exc}")
            raise HTTPException(
                status_code=500,
                detail=f"Failed to execute flow: {exc}",
            ) from exc

        logger.info(f"Flow run created: {result.flow_run_id}")
        return _execute_response(
            result, f"Flow '{name}' execution started successfully", calibration_run
        )

    async def get_execution_plan(
        self, name: str, username: str, project_id: str, chip_id: str | None
    ) -> FlowExecutionPlanResponse:
        """Preview what the saved source states about its execution on one chip.

        Read-only: the source is parsed, never imported or run, and only the
        chip's wiring file and coupling documents are read. Nothing is reserved,
        scheduled, written or sent to hardware.
        """
        flow = self._flow_repo.find_by_project_and_name(project_id, name)
        if flow is None:
            raise HTTPException(status_code=404, detail=f"Flow '{name}' not found")
        file_path = Path(flow.file_path)
        if not self._sources.exists(file_path):
            raise HTTPException(status_code=404, detail=f"Flow file not found: {file_path}")
        chip = (chip_id or flow.chip_id or "").strip()
        if not chip:
            raise HTTPException(status_code=400, detail="Select a chip to preview the execution")
        repository = self._chips()
        found = repository.find_by_id(project_id, chip)
        if found is None:
            raise HTTPException(status_code=404, detail=f"Chip '{chip}' not found in this project")
        # The chip's topology, resolved as the worker session resolves it.
        topology_id = getattr(found, "topology_id", None)
        # The parameters a run from the execution dialog receives.
        parameters: dict[str, Any] = {
            **flow.default_parameters,
            "username": username,
            "chip_id": chip,
            "flow_name": name,
            "project_id": project_id,
        }
        return build_execution_plan(
            flow_name=name,
            chip_id=chip,
            updated_at=flow.updated_at,
            code=self._sources.read(file_path),
            function_name=flow.flow_function_name,
            parameters=parameters,
            chip_model=lambda: load_chip_round_model(
                project_id,
                chip,
                repository.get_coupling_ids,
                lambda: resolve_topology_mux_mapping(
                    topology_id if isinstance(topology_id, str) else None
                ),
            ),
        )

    def _chips(self) -> ChipRepository:
        if self._chip_repo is None:
            from qdash.repository import MongoChipRepository

            self._chip_repo = MongoChipRepository()
        return self._chip_repo

    def _validate_coupling_pairs(
        self, project_id: str, chip_id: str, override: FlowTargetOverride
    ) -> None:
        """Reject pairs that are not directed couplings of the run's chip before dispatch."""
        known = set(self._chips().get_coupling_ids(project_id, chip_id))
        unknown = [f"{c}-{t}" for c, t in override.pairs() if f"{c}-{t}" not in known]
        if unknown:
            raise HTTPException(
                status_code=400,
                detail=f"Coupling pairs not found on chip '{chip_id}': {', '.join(unknown)}",
            )

    async def execute_single_task_from_snapshot(
        self,
        task_name: str,
        qid: str,
        chip_id: str,
        source_execution_id: str | None,
        username: str,
        project_id: str,
        tags: list[str] | None = None,
        source_task_id: str | None = None,
        parameter_overrides: dict[str, dict[str, Any]] | None = None,
        update_params: bool = True,
        update_calibration_parameters: bool = True,
        reconfigure: bool = False,
        execution_name: str | None = None,
        backend_name: str | None = None,
        default_run_parameters: dict[str, Any] | None = None,
        task_run_parameters: dict[str, dict[str, Any]] | None = None,
        calibration_run: RunIdentity | None = None,
        ungrouped: bool = False,
    ) -> ExecuteFlowResponse:
        """Execute one task for one qubit through the system single-task deployment.

        The deployment is looked up by name, so no FlowDocument is involved, and
        the run claims the same execution lock as a full workflow.
        """
        deployment_name = "single-task-executor/system-single-task"
        deployment_id = await self._system_deployment(deployment_name)

        flow_name = execution_name or f"re-execute:{task_name}"
        parameters: dict[str, Any] = {
            "username": username,
            "chip_id": chip_id,
            "qid": qid,
            "task_name": task_name,
            "source_execution_id": source_execution_id,
            "project_id": project_id,
            "flow_name": flow_name,
            "tags": tags or [],
            "source_task_id": source_task_id,
            "parameter_overrides": parameter_overrides,
            "update_calibration_parameters": update_calibration_parameters,
            "update_params": update_params,
            "reconfigure": reconfigure,
            "backend_name": backend_name,
            "default_run_parameters": default_run_parameters,
            "task_run_parameters": task_run_parameters,
        }

        logger.info(
            f"Executing single task '{task_name}' for qid={qid} "
            f"(deployment={deployment_id}) with parameters: {parameters}"
        )

        try:
            context: dict[str, Any] = (
                {RUN_CONTEXT_KEY: {UNGROUPED_MARKER: True}}
                if ungrouped and calibration_run is None
                else with_calibration_run({}, calibration_run)
            )
            result = await self._coordinator.dispatch_run(
                project_id=project_id,
                username=username,
                chip_id=chip_id,
                name=flow_name,
                deployment_id=deployment_id,
                parameters=parameters,
                tags=tags,
                note=calibration_note_of(calibration_run),
                context=context or None,
            )
        except FlowDispatchError as exc:
            logger.error(f"Failed to execute single task: {exc}")
            raise HTTPException(
                status_code=500,
                detail=f"Failed to execute single task: {exc}",
            ) from exc

        logger.info(f"Single-task flow run created: {result.flow_run_id}")
        return _execute_response(
            result,
            f"Single task '{task_name}' (qid={qid}) "
            f"re-execution started from snapshot {source_execution_id}",
            calibration_run,
        )

    async def execute_calibration_pipeline(
        self,
        *,
        spec: dict[str, Any],
        chip_id: str,
        username: str,
        project_id: str,
        backend_name: str | None = None,
        flow_name: str | None = None,
        tags: list[str] | None = None,
        calibration_run: RunIdentity | None = None,
        approved_plan: dict[str, Any] | None = None,
    ) -> ExecuteFlowResponse:
        """Run a validated pipeline spec through the system pipeline deployment.

        The caller (``CalibrationPipelineService``) has already validated the
        spec; this only claims the execution lock, creates the Prefect run, and
        pre-creates the execution row, exactly as a saved flow would.
        ``approved_plan`` (``ApprovedPipelinePlan`` as JSON) is passed for a run of a stored
        plan, so the worker checks the run against it before measuring; a spec run sends none.
        """
        if approved_plan is not None:
            # Resolved and checked in the same read, so the run goes to the deployment whose
            # schema was checked, never to one that would ignore the approval.
            deployment_id = await self.approved_plan_deployment()
        else:
            deployment_id = await self._system_deployment(
                PIPELINE_DEPLOYMENT,
                unavailable_detail=_PIPELINE_UNAVAILABLE,
            )

        # An unnamed run stays unnamed for the worker, which then names each step's
        # execution after the step alone; only the scheduled row needs a label now.
        run_name = flow_name or (str(spec["name"]) if spec.get("name") else None)
        name = run_name or _first_step_name(spec)
        all_tags = sorted({*(tags or []), *(spec.get("tags") or [])})
        parameters: dict[str, Any] = {
            "username": username,
            "chip_id": chip_id,
            "spec": spec,
            "project_id": project_id,
            "flow_name": run_name,
            "tags": all_tags,
            "backend_name": backend_name,
        }
        if approved_plan is not None:
            parameters["approved_plan"] = approved_plan
        logger.info(
            f"Executing calibration pipeline '{name}' on chip {chip_id} "
            f"(deployment={deployment_id}, steps={len(spec.get('steps') or [])})"
        )

        try:
            result = await self._coordinator.dispatch_run(
                project_id=project_id,
                username=username,
                chip_id=chip_id,
                name=name,
                deployment_id=deployment_id,
                parameters=parameters,
                tags=all_tags,
                workflow=True,
                note=calibration_note_of(calibration_run),
                context=with_calibration_run({}, calibration_run) or None,
            )
        except FlowDispatchError as exc:
            logger.error(f"Failed to execute calibration pipeline: {exc}")
            raise HTTPException(
                status_code=500,
                detail=f"Failed to execute calibration pipeline: {exc}",
            ) from exc

        logger.info(f"Pipeline flow run created: {result.flow_run_id}")
        return _execute_response(result, f"Calibration pipeline '{name}' started", calibration_run)

    async def approved_plan_deployment(self) -> UUID:
        """The pipeline deployment, when it is registered to accept an approved plan.

        A stored plan's run is dispatched only to a deployment whose recorded parameter
        schema advertises ``APPROVED_PLAN_CONTRACT`` on ``approved_plan``. A deployment
        registered from older code has no such parameter (Prefect would drop it, and the run
        would measure unchecked), and one registered before schemas were recorded has no
        schema; both, and a schema that cannot be read, are refused with 503 and nothing is
        dispatched. The schema shows the signature the deployment was registered with, not
        which code a worker runs: the guarantee is that QDash never sends a stored plan to a
        deployment that did not declare it checks one.
        """
        try:
            deployment = await self._coordinator.read_deployment(PIPELINE_DEPLOYMENT)
        except SystemDeploymentUnavailable as exc:
            raise HTTPException(status_code=503, detail=_PIPELINE_UNAVAILABLE) from exc
        advertised = approved_plan_contract(deployment.parameter_schema)
        # Exactly the integer: a bool or a float that compares equal is not this contract.
        if type(advertised) is not int or advertised != APPROVED_PLAN_CONTRACT:
            found = "none" if advertised is None else repr(advertised)
            logger.error(
                f"Pipeline deployment {deployment.id} does not accept approved plans "
                f"(contract {found}, need {APPROVED_PLAN_CONTRACT})"
            )
            raise HTTPException(
                status_code=503,
                detail=(
                    "The calibration pipeline deployment does not accept approved plans "
                    f"(contract {found}, need {APPROVED_PLAN_CONTRACT}); the worker must be "
                    "restarted with the current code to register it. Nothing was started."
                ),
            )
        return deployment.id

    async def execute_agent_candidate_apply(
        self,
        *,
        project_id: str,
        session_id: str,
        commit_id: str,
        push_to_github: bool,
        dispatch_token: str | None = None,
    ) -> ExecuteFlowResponse:
        """Dispatch worker-side application of one audited agent candidate commit."""
        try:
            deployment = await self._coordinator.read_deployment(AGENT_CANDIDATE_APPLY_DEPLOYMENT)
        except SystemDeploymentUnavailable as exc:
            detail = "Agent candidate apply deployment is not available"
            raise HTTPException(status_code=503, detail=detail) from exc
        parameters = agent_apply_parameters(
            deployment,
            project_id=project_id,
            session_id=session_id,
            commit_id=commit_id,
            push_to_github=push_to_github,
            dispatch_token=dispatch_token,
        )
        try:
            operation_id = await self._coordinator.dispatch_background(
                deployment_id=deployment.id,
                parameters=parameters,
                idempotency_key=agent_apply_idempotency_key(commit_id, dispatch_token),
            )
        except FlowDispatchError as exc:
            detail = f"Failed to dispatch agent candidate apply: {exc}"
            logger.error(detail)
            raise HTTPException(status_code=500, detail=detail) from exc

        settings = get_settings()
        return ExecuteFlowResponse(
            execution_id=operation_id,
            flow_run_id=operation_id,
            flow_run_url=f"{settings.public_url}/prefect/runs/flow-run/{operation_id}",
            qdash_ui_url=f"{settings.public_url}/",
            message=f"Agent candidate commit '{commit_id}' queued for backend application",
        )

    async def list_templates(self, backend: str | None = None) -> list[FlowTemplate]:
        """List the available flow templates, optionally only those for one backend."""
        return self._templates.list_templates(backend)

    async def get_template(self, template_id: str) -> FlowTemplateWithCode:
        """Return one flow template together with its source."""
        return self._templates.get_template(template_id)

    async def list_helper_files(self) -> list[str]:
        """List the helper modules importable from a user flow."""
        return self._templates.list_helper_files()

    async def get_helper_file(self, filename: str) -> str:
        """Return the source of one helper module."""
        return self._templates.get_helper_file(filename)

    def check_execution_availability(
        self, request: ExecutionAvailabilityRequest, project_id: str
    ) -> ExecutionAvailabilityResponse:
        """Preview admission using the same saved defaults and wiring as execution."""
        parameters = dict(request.parameters)
        fallback_chip_id = ""
        if request.flow_name is not None:
            flow = self._flow_repo.find_by_project_and_name(project_id, request.flow_name)
            if flow is None:
                raise HTTPException(
                    status_code=404,
                    detail=f"Flow '{request.flow_name}' not found",
                )
            parameters = {**flow.default_parameters, **parameters}
            fallback_chip_id = flow.chip_id or ""

        chip_id = str(parameters.get("chip_id") or fallback_chip_id).strip()
        if not chip_id:
            return ExecutionAvailabilityResponse(
                available=False, reason="Select a chip to check execution availability."
            )

        available, reason = self._coordinator.availability(
            project_id=project_id,
            chip_id=chip_id,
            parameters=parameters,
            workflow=request.flow_name is not None,
        )
        return ExecutionAvailabilityResponse(available=available, reason=reason)

    def ensure_hardware_available(
        self,
        *,
        project_id: str,
        chip_id: str,
        parameters: dict[str, Any],
        workflow: bool,
    ) -> None:
        """Refuse with 409 a launch whose hardware a running execution already holds.

        Checked before the launch records anything; the atomic claim at dispatch still
        decides. ``parameters`` are the run's flow parameters (only its targets matter), and
        ``workflow`` claims the whole chip, as saved flows and pipelines do.
        """
        self._coordinator.ensure_available(
            project_id=project_id,
            chip_id=chip_id,
            parameters=parameters,
            workflow=workflow,
        )

    async def _system_deployment(
        self,
        deployment_name: str,
        *,
        unavailable_detail: str = (
            "System deployment not available. The worker may not have started yet."
        ),
    ) -> UUID:
        """Resolve a system deployment or report it as not started yet."""
        try:
            return await self._coordinator.read_deployment_id(deployment_name)
        except SystemDeploymentUnavailable as exc:
            raise HTTPException(status_code=503, detail=unavailable_detail) from exc

    @staticmethod
    def _discard_file(file_path: Path) -> None:
        """Remove a file written for a save that could not be completed."""
        if file_path.exists():
            file_path.unlink()


PIPELINE_DEPLOYMENT = "calibration-pipeline/system-calibration-pipeline"
_PIPELINE_UNAVAILABLE = (
    "Calibration pipeline deployment not available. The worker may not have started yet."
)


def approved_plan_contract(schema: Any) -> Any:
    """The approved-plan contract a deployment's parameter schema advertises, if any.

    Anything but a schema with an ``approved_plan`` property that names the contract gives
    ``None``; the value is returned as found, so the caller compares it exactly.
    """
    if not isinstance(schema, dict):
        return None
    properties = schema.get("properties")
    if not isinstance(properties, dict):
        return None
    parameter = properties.get("approved_plan")
    if not isinstance(parameter, dict):
        return None
    return parameter.get(APPROVED_PLAN_CONTRACT_KEY)


def _flow_exists(name: str) -> HTTPException:
    """The conflict a create-only save reports for a name that is already taken."""
    return HTTPException(
        status_code=409,
        detail=f"Flow '{name}' already exists. Choose another name.",
    )


@dataclass(frozen=True)
class PreparedFlowRun:
    """What the launch of a checked saved-flow request sends to Prefect."""

    name: str
    project_id: str
    username: str
    chip_id: str
    deployment_id: str
    parameters: dict[str, Any]
    tags: list[str]
    context: dict[str, Any] = field(default_factory=dict)
    session_name: str | None = None
    """The ``@calibration_flow(session_name=...)`` literal, for an automatic session's name."""


def with_calibration_run(
    context: dict[str, Any], calibration_run: RunIdentity | None
) -> dict[str, Any]:
    """The flow-run context with the run identity the worker stamps on every step."""
    if calibration_run is None:
        return dict(context)
    return {**context, RUN_CONTEXT_KEY: calibration_run.model_dump()}


def calibration_note_of(calibration_run: RunIdentity | None) -> dict[str, str]:
    """The note keys of the execution QDash pre-creates for a run."""
    if calibration_run is None:
        return {}
    note = {NOTE_RUN_KEY: calibration_run.run_id}
    if calibration_run.calibration_session_id is not None:
        note[NOTE_SESSION_KEY] = calibration_run.calibration_session_id
    return note


_UNNAMED_PIPELINE_LABEL = "calibration-pipeline"


def _first_step_name(spec: dict[str, Any]) -> str:
    """The name the worker gives an unnamed run's first step execution.

    The scheduled row the API pre-creates becomes that execution, so it carries the
    same name. A spec that does not parse (the route always sends a validated one)
    falls back to the pipeline flow's name.
    """
    try:
        parsed = CalibrationPipelineSpec.model_validate(spec)
    except ValueError:
        return _UNNAMED_PIPELINE_LABEL
    return step_name(parsed.steps[0])


def _execute_response(
    result: DispatchResult,
    message: str,
    calibration_run: RunIdentity | None = None,
) -> ExecuteFlowResponse:
    """Map a dispatched run onto the API response, falling back to the flow run ID."""
    return ExecuteFlowResponse(
        execution_id=result.execution_id or result.flow_run_id,
        flow_run_id=result.flow_run_id,
        flow_run_url=result.flow_run_url,
        qdash_ui_url=result.qdash_ui_url,
        message=message,
        calibration_session_id=(
            calibration_run.calibration_session_id if calibration_run is not None else None
        ),
        calibration_run_id=calibration_run.run_id if calibration_run is not None else None,
    )
