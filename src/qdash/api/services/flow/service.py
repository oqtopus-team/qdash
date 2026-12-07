"""Application service for project flow CRUD, templates and execution."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException

from qdash.api.schemas.execution import (
    ExecutionAvailabilityRequest,
    ExecutionAvailabilityResponse,
)
from qdash.api.services.flow.deployment_client import DeploymentServiceClient
from qdash.api.services.flow.dispatch import (
    PreparedFlowRun,
    calibration_note_of,
    execute_response,
    with_calibration_run,
)
from qdash.api.services.flow.execution import ExecutionCoordinator, FlowDispatchError
from qdash.api.services.flow.execution_plan import uses_manual_rounds
from qdash.api.services.flow.flow_metadata import declared_session_name
from qdash.api.services.flow.library import FlowLibrary
from qdash.api.services.flow.plan_preview import build_execution_plan
from qdash.api.services.flow.source_store import FlowSourceStore
from qdash.api.services.flow.system_flows import SystemFlowLauncher
from qdash.api.services.flow.target_defaults import (
    flow_parameter_names,
    supported_target_modes,
)
from qdash.api.services.flow.templates import TemplateCatalog
from qdash.api.services.manual_round_checks import load_chip_round_model
from qdash.common.manual_rounds import MANUAL_TARGET_OVERRIDE_REASON
from qdash.common.mux_mapping import resolve_topology_mux_mapping
from qdash.datamodel.flow_targets import TARGET_CONTEXT_KEY

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from uuid import UUID

    from qdash.api.schemas.flow import (
        ArchiveFlowResponse,
        ExecuteFlowRequest,
        ExecuteFlowResponse,
        FlowExecutionPlanResponse,
        FlowTemplate,
        FlowTemplateWithCode,
        GetFlowResponse,
        ListFlowsResponse,
        MoveFlowResponse,
        SaveFlowRequest,
        SaveFlowResponse,
    )
    from qdash.api.services.flow.types import ApprovedPlanContract, FlowRunContext
    from qdash.datamodel.flow_targets import FlowTargetOverride
    from qdash.datamodel.run import RunIdentity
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
        self._library = FlowLibrary(
            flow_repository, self._sources, self._deployment, self._coordinator
        )
        self._system_flows = SystemFlowLauncher(self._coordinator)

    async def save_flow(
        self,
        request: SaveFlowRequest,
        username: str,
        project_id: str,
    ) -> SaveFlowResponse:
        """Validate, store and deploy a flow, then upsert its metadata."""
        return await self._library.save_flow(request, username, project_id)

    def list_flows(
        self, username: str, project_id: str, *, include_archived: bool = False
    ) -> ListFlowsResponse:
        """List the flows stored for a project; archived ones only when asked."""
        return self._library.list_flows(username, project_id, include_archived=include_archived)

    def get_flow(self, name: str, username: str, project_id: str) -> GetFlowResponse:
        """Return a flow's metadata together with its stored source."""
        return self._library.get_flow(name, username, project_id)

    def move_flow(self, name: str, project_id: str, folder: str) -> MoveFlowResponse:
        """Move a Flow to another folder; only the stored metadata changes."""
        return self._library.move_flow(name, project_id, folder)

    async def archive_flow(
        self, name: str, username: str, project_id: str, *, archived: bool
    ) -> ArchiveFlowResponse:
        """Archive or restore a flow; archiving stops its cron and one-time schedules."""
        return await self._library.archive_flow(name, username, project_id, archived=archived)

    async def delete_flow(self, name: str, username: str, project_id: str) -> dict[str, str]:
        """Delete a flow's deployment, source file and metadata."""
        return await self._library.delete_flow(name, username, project_id)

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

        if flow.is_archived:
            raise HTTPException(
                status_code=400,
                detail=f"Flow '{name}' is archived. Restore it before running it.",
            )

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
        run_context: FlowRunContext = {}
        session_name = self._declared_session_name(flow.file_path, flow.flow_function_name)
        if request.target_override is not None:
            code = self._sources.read(Path(flow.file_path))
            if uses_manual_rounds(code):
                raise HTTPException(status_code=400, detail=MANUAL_TARGET_OVERRIDE_REASON)
            mode = request.target_override.mode
            if mode not in supported_target_modes(code, flow.flow_function_name):
                raise HTTPException(
                    status_code=400, detail=f"Flow '{name}' does not accept {mode} target overrides"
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
        """Launch a prepared saved-flow run, handing the worker its calibration run.

        The flow is read again just before the launch, so one archived after it was prepared
        (while the run was being recorded) is refused rather than started.
        """
        name = prepared.name
        current = self._flow_repo.find_by_project_and_name(prepared.project_id, name)
        if current is not None and current.is_archived:
            raise HTTPException(
                status_code=400,
                detail=f"Flow '{name}' is archived. Restore it before running it.",
            )
        context = with_calibration_run(prepared.context, calibration_run)
        logger.info(
            "Executing flow '%s' (deployment=%s) with parameters: %s",
            name,
            prepared.deployment_id,
            prepared.parameters,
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
            logger.exception("Failed to execute flow")
            raise HTTPException(status_code=500, detail=f"Failed to execute flow: {exc}") from exc

        logger.info("Flow run created: %s", result.flow_run_id)
        return execute_response(
            result, f"Flow '{name}' execution started successfully", calibration_run
        )

    def get_execution_plan(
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

    def list_templates(self, backend: str | None = None) -> list[FlowTemplate]:
        """List the available flow templates, optionally only those for one backend."""
        return self._templates.list_templates(backend)

    def get_template(self, template_id: str) -> FlowTemplateWithCode:
        """Return one flow template together with its source."""
        return self._templates.get_template(template_id)

    def list_helper_files(self) -> list[str]:
        """List the helper modules importable from a user flow."""
        return self._templates.list_helper_files()

    def get_helper_file(self, filename: str) -> str:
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
                raise HTTPException(status_code=404, detail=f"Flow '{request.flow_name}' not found")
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
        parameters: Mapping[str, Any],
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

    async def execute_single_task_from_snapshot(
        self,
        *,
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
        """Execute one task for one qubit through the system single-task deployment."""
        return await self._system_flows.execute_single_task_from_snapshot(
            task_name=task_name,
            qid=qid,
            chip_id=chip_id,
            source_execution_id=source_execution_id,
            username=username,
            project_id=project_id,
            tags=tags,
            source_task_id=source_task_id,
            parameter_overrides=parameter_overrides,
            update_params=update_params,
            update_calibration_parameters=update_calibration_parameters,
            reconfigure=reconfigure,
            execution_name=execution_name,
            backend_name=backend_name,
            default_run_parameters=default_run_parameters,
            task_run_parameters=task_run_parameters,
            calibration_run=calibration_run,
            ungrouped=ungrouped,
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
        approved_plan: ApprovedPlanContract | None = None,
    ) -> ExecuteFlowResponse:
        """Run a validated pipeline spec through the system pipeline deployment."""
        return await self._system_flows.execute_calibration_pipeline(
            spec=spec,
            chip_id=chip_id,
            username=username,
            project_id=project_id,
            backend_name=backend_name,
            flow_name=flow_name,
            tags=tags,
            calibration_run=calibration_run,
            approved_plan=approved_plan,
        )

    async def approved_plan_deployment(self) -> UUID:
        """The pipeline deployment, refused with 503 unless it accepts an approved plan."""
        return await self._system_flows.approved_plan_deployment()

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
        return await self._system_flows.execute_agent_candidate_apply(
            project_id=project_id,
            session_id=session_id,
            commit_id=commit_id,
            push_to_github=push_to_github,
            dispatch_token=dispatch_token,
        )
