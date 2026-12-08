"""Saved project flows: their sources, Prefect deployments, and stored metadata."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import TYPE_CHECKING

from pymongo.errors import DuplicateKeyError

from qdash.api.lib.errors import (
    ConflictError,
    ExternalDependencyError,
    NotFoundError,
    OperationFailedError,
    ValidationError,
)
from qdash.api.lib.python_format import format_source_for_save
from qdash.api.schemas.flow import (
    ArchiveFlowResponse,
    FlowSummary,
    GetFlowResponse,
    ListFlowsResponse,
    MoveFlowResponse,
    SaveFlowRequest,
    SaveFlowResponse,
)
from qdash.api.services.flow.prefect_gateway import SchedulePauseError
from qdash.api.services.flow.target_defaults import (
    resolve_target_defaults,
    supported_target_modes,
)
from qdash.api.services.flow.validation import (
    normalize_folder,
    validate_flow_code,
    validate_flow_name,
)

if TYPE_CHECKING:
    from qdash.api.services.flow.deployment_client import PrefectDeploymentClient
    from qdash.api.services.flow.execution import ExecutionCoordinator
    from qdash.api.services.flow.source_store import FlowSourceStore
    from qdash.dbmodel.flow import FlowDocument
    from qdash.repository import MongoFlowRepository

logger = logging.getLogger("uvicorn.app")

# Codes of unexpected flow library failures; the handler logs the cause under an error ID.
FLOW_DEPLOYMENT_REGISTER_FAILED = "flow_deployment_register_failed"
FLOW_METADATA_SAVE_FAILED = "flow_metadata_save_failed"
FLOW_METADATA_DELETE_FAILED = "flow_metadata_delete_failed"
FLOW_LIST_FAILED = "flow_list_failed"


class FlowLibrary:
    """Save, list, read, move and delete the flows of a project."""

    def __init__(
        self,
        flow_repository: MongoFlowRepository,
        sources: FlowSourceStore,
        deployment: PrefectDeploymentClient,
        coordinator: ExecutionCoordinator,
    ) -> None:
        self._flow_repo = flow_repository
        self._sources = sources
        self._deployment = deployment
        self._coordinator = coordinator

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
        if existing_flow is not None and existing_flow.is_archived:
            raise _flow_archived(request.name)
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
                source_path=file_path,
                file_path=str(self._sources.to_deployment_path(file_path)),
                flow_function_name=flow_function_name,
                deployment_name=deployment_name,
                old_deployment_id=old_deployment_id,
            )
            logger.info("Registered deployment: %s", deployment_id)
        except Exception as exc:
            if existing_flow is not None and old_source is not None:
                self._sources.write(file_path, old_source)
            else:
                self._discard_file(file_path)
            raise OperationFailedError(
                code=FLOW_DEPLOYMENT_REGISTER_FAILED,
                message=f"Failed to register the deployment of flow '{request.name}'",
            ) from exc

        try:
            if existing_flow is not None:
                logger.info(
                    "[TRACE] save_flow default_run_parameters=%s", request.default_run_parameters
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
                    "Updated flow '%s' in project '%s' by user '%s'",
                    request.name,
                    project_id,
                    username,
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
                    "Created new flow '%s' in project '%s' by user '%s'",
                    request.name,
                    project_id,
                    username,
                )
                message = f"Flow '{request.name}' created successfully"
        except DuplicateKeyError as exc:
            # Another writer created the flow after the lookup above.
            logger.exception("Flow '%s' was created concurrently", request.name)
            if existing_flow is not None and old_source is not None:
                self._sources.write(file_path, old_source)
            else:
                self._discard_file(file_path)
            raise _flow_exists(request.name) from exc
        except Exception as exc:
            # On an update, restore the previous source rather than deleting
            # the new file. The deployment was already registered against the
            # new path, so removing it would leave a dangling registration.
            # On a create, discard the file so a half-saved flow never keeps
            # a source that is not registered.
            if existing_flow is not None and old_source is not None:
                self._sources.write(file_path, old_source)
            else:
                self._discard_file(file_path)
            raise OperationFailedError(
                code=FLOW_METADATA_SAVE_FAILED,
                message=f"Failed to save the metadata of flow '{request.name}'",
            ) from exc

        return SaveFlowResponse(
            name=request.name,
            file_path=file_path_str,
            message=message,
            code=request.code,
        )

    def list_flows(
        self, username: str, project_id: str, *, include_archived: bool = False
    ) -> ListFlowsResponse:
        """List the flows stored for a project; archived ones only when asked."""
        try:
            flows = self._flow_repo.list_by_project(project_id, include_archived=include_archived)
            logger.info(
                "Listed %s flows in project '%s' for user '%s'", len(flows), project_id, username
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
                    is_archived=flow.is_archived,
                    archived_at=flow.archived_at,
                )
                for flow in flows
            ]

            return ListFlowsResponse(flows=flow_summaries)
        except Exception as exc:
            raise OperationFailedError(
                code=FLOW_LIST_FAILED, message="Failed to list the flows"
            ) from exc

    def get_flow(self, name: str, username: str, project_id: str) -> GetFlowResponse:
        """Return a flow's metadata together with its stored source."""
        flow = self._flow_repo.find_by_project_and_name(project_id, name)
        if flow is None:
            raise NotFoundError(f"Flow '{name}' not found")

        file_path = Path(flow.file_path)
        if not self._sources.exists(file_path):
            logger.error("Flow file not found: %s", file_path)
            raise NotFoundError(f"Flow file not found: {file_path}")

        code = self._sources.read(file_path)
        logger.info("[TRACE] get_flow default_run_parameters=%s", flow.default_run_parameters)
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
            is_archived=flow.is_archived,
            archived_at=flow.archived_at,
        )

    def move_flow(self, name: str, project_id: str, folder: str) -> MoveFlowResponse:
        """Move a Flow to another folder; only the stored metadata changes.

        The name, file and Prefect deployment stay as they are, so a move is
        instant and cannot break a running or scheduled flow.
        """
        flow = self._flow_repo.find_by_project_and_name(project_id, name)
        if flow is None:
            raise NotFoundError(f"Flow '{name}' not found")
        if flow.is_archived:
            raise _flow_archived(name)
        normalized = normalize_folder(folder)
        self._flow_repo.update_flow(flow=flow, folder=normalized)
        logger.info("Moved flow '%s' in project '%s' to folder '%s'", name, project_id, normalized)
        return MoveFlowResponse(
            name=name,
            folder=normalized,
            message=f"Flow '{name}' moved to '{normalized or '/'}'",
        )

    async def archive_flow(
        self, name: str, username: str, project_id: str, *, archived: bool
    ) -> ArchiveFlowResponse:
        """Archive or restore a flow; archiving also stops its scheduled runs.

        The archive is recorded first and the deployment's schedules are stopped after it
        (active cron schedules paused, scheduled one-time runs deleted). A schedule written
        before the archive is recorded is therefore found and stopped here, and one written
        after it sees the archive on its own re-check and is undone there. If Prefect fails
        (503), an archive this call recorded is rolled back, so the archive state is left as
        it was. Archiving an archived flow stops its schedules again and keeps its
        ``archived_at``, so a retry converges.
        """
        flow = self._flow_repo.find_by_project_and_name(project_id, name)
        if flow is None:
            raise NotFoundError(f"Flow '{name}' not found")

        was_archived = flow.is_archived
        if was_archived == archived and not archived:
            return ArchiveFlowResponse(
                name=name,
                is_archived=False,
                archived_at=None,
                paused_schedules=0,
                message=f"Flow '{name}' is already active",
            )
        if was_archived != archived:
            self._flow_repo.set_archived(flow, is_archived=archived)

        paused = 0
        if archived and flow.deployment_id is not None and flow.deployment_id != "":
            try:
                paused = await self._coordinator.pause_deployment_schedules(str(flow.deployment_id))
            except SchedulePauseError as exc:
                unchanged = self._roll_back_archive(flow, was_archived=was_archived)
                outcome = (
                    "so its archive state was not changed"
                    if unchanged
                    else "and the flow stays archived"
                )
                raise ExternalDependencyError(
                    f"Could not stop the schedules of flow '{name}', {outcome}. Try again."
                ) from exc

        if was_archived == archived:
            return ArchiveFlowResponse(
                name=name,
                is_archived=flow.is_archived,
                archived_at=flow.archived_at,
                paused_schedules=paused,
                message=f"Flow '{name}' is already archived",
            )

        action = "archived" if archived else "restored"
        logger.info(
            "Flow '%s' in project '%s' %s by user '%s' (paused %s schedule(s))",
            name,
            project_id,
            action,
            username,
            paused,
        )
        return ArchiveFlowResponse(
            name=name,
            is_archived=flow.is_archived,
            archived_at=flow.archived_at,
            paused_schedules=paused,
            message=f"Flow '{name}' {action} successfully",
        )

    def _roll_back_archive(self, flow: FlowDocument, *, was_archived: bool) -> bool:
        """Undo an archive this request recorded; return whether the state is as it was.

        A flow that was already archived stays archived. A failed rollback is logged and the
        flow stays archived; it is read-only, which is safer than leaving it schedulable.
        """
        if was_archived:
            return True
        try:
            self._flow_repo.set_archived(flow, is_archived=False)
        except Exception:
            logger.exception("Failed to roll back the archive of flow '%s'", flow.name)
            return False
        return True

    async def delete_flow(self, name: str, username: str, project_id: str) -> dict[str, str]:
        """Delete a flow's deployment, source file and metadata."""
        flow = self._flow_repo.find_by_project_and_name(project_id, name)
        if flow is None:
            raise NotFoundError(f"Flow '{name}' not found")

        if flow.deployment_id is not None and flow.deployment_id != "":
            await self._coordinator.delete_deployment(str(flow.deployment_id))

        file_path = Path(flow.file_path)
        if self._sources.exists(file_path):
            self._sources.delete(file_path)

        try:
            self._flow_repo.delete_by_project_and_name(project_id, name)
            logger.info(
                "Deleted flow '%s' from project '%s' by user '%s'", name, project_id, username
            )
        except Exception as exc:
            raise OperationFailedError(
                code=FLOW_METADATA_DELETE_FAILED,
                message=f"Failed to delete the metadata of flow '{name}'",
            ) from exc

        return {"message": f"Flow '{name}' deleted successfully"}

    @staticmethod
    def _discard_file(file_path: Path) -> None:
        """Remove a file written for a save that could not be completed."""
        if file_path.exists():
            file_path.unlink()


def _flow_exists(name: str) -> ConflictError:
    """The conflict a create-only save reports for a name that is already taken."""
    return ConflictError(f"Flow '{name}' already exists. Choose another name.")


def _flow_archived(name: str) -> ValidationError:
    """The refusal of a change to an archived flow, which is read-only until restored."""
    return ValidationError(
        f"Flow '{name}' is archived and read-only. Restore it before making changes."
    )
