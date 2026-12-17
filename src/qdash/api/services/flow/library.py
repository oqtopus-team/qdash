"""Saved project flows: their stored sources, Prefect deployments, and metadata."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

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
from qdash.api.schemas.success import SuccessResponse
from qdash.api.services.flow.target_defaults import (
    resolve_target_defaults,
    supported_target_modes,
)
from qdash.api.services.flow.validation import (
    normalize_flow_backend,
    normalize_folder,
    validate_flow_code,
    validate_flow_name,
)
from qdash.api.services.orchestration import DeploymentRegistrationError, SchedulePauseError
from qdash.common.config.plugins import get_backend_work_pool
from qdash.common.user_flows import user_flow_logical_path
from qdash.repository.flow import UNSET, DuplicateFlowError

if TYPE_CHECKING:
    from collections.abc import Callable

    from qdash.api.services.flow.execution import ExecutionCoordinator
    from qdash.api.services.flow.save_lock import FlowSaveLock
    from qdash.api.services.orchestration import DeploymentRegistrar
    from qdash.repository import MongoFlowRepository
    from qdash.repository.flow import FlowRecord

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
        save_lock: FlowSaveLock,
        deployment: DeploymentRegistrar,
        coordinator: ExecutionCoordinator,
    ) -> None:
        self._flow_repo = flow_repository
        self._save_lock = save_lock
        self._deployment = deployment
        self._coordinator = coordinator

    async def save_flow(
        self,
        request: SaveFlowRequest,
        username: str,
        project_id: str,
    ) -> SaveFlowResponse:
        """Validate a flow, store its source, deploy it, then record the deployment.

        The source is stored before the deployment is registered, so a new deployment never
        pulls a source other than the one it was registered for. A registration that certainly
        created nothing puts the previous source back (or removes a flow this save created);
        one whose outcome is unknown keeps the new source, which a deployment it may have
        created would pull. A failed final write
        leaves a deployment that pulls its own source; saving again records it. While the
        save runs, the previous deployment may pull the new source, and the previous
        deployment may already have been replaced when registration fails.
        """
        validate_flow_name(request.name)
        # None keeps the stored folder, so a client that does not know about
        # folders (the Agent's save tool) does not move the flow to the root.
        folder = normalize_folder(request.folder) if request.folder is not None else None
        # None keeps the stored backend for the same reason; "" resets it to the default.
        backend_change = (
            _BackendChange(normalize_flow_backend(request.backend))
            if request.backend is not None
            else None
        )

        if request.flow_function_name is None:
            request.flow_function_name = request.name

        # Format first, so the source validated, stored and returned is the same text. A
        # source Ruff cannot parse stays as written and fails validation below.
        request.code = await asyncio.to_thread(format_source_for_save, request.code)

        validate_flow_code(request.code, request.flow_function_name)

        # Saves of one flow run one at a time, also across API processes, so two saves
        # never replace the same deployment at once.
        async with self._save_lock.hold(project_id, request.name):
            return await self._save_flow_locked(
                request, username, project_id, folder, backend_change
            )

    async def _save_flow_locked(
        self,
        request: SaveFlowRequest,
        username: str,
        project_id: str,
        folder: str | None,
        backend_change: _BackendChange | None,
    ) -> SaveFlowResponse:
        """Save a flow while holding its save lock."""
        flow_function_name = request.flow_function_name or request.name
        file_path = user_flow_logical_path(project_id, request.name)
        existing_flow = self._flow_repo.find_by_project_and_name(project_id, request.name)
        if request.create_only and existing_flow is not None:
            raise _flow_exists(request.name)
        if existing_flow is not None and existing_flow.is_archived:
            raise _flow_archived(request.name)
        deployment_name = f"{project_id}-{request.name}"
        if backend_change is not None:
            backend = backend_change.backend
        else:
            backend = existing_flow.backend if existing_flow is not None else None

        if existing_flow is None:
            flow = self._create_flow(request, username, project_id, folder, file_path, backend)

            def undo() -> None:
                self._flow_repo.delete_by_project_and_name(project_id, request.name)

            old_deployment_id = None
        else:
            flow = existing_flow
            old_deployment_id = existing_flow.deployment_id
            previous_code = existing_flow.code
            previous_function = existing_flow.flow_function_name
            previous_path = existing_flow.file_path
            self._store_source(
                existing_flow,
                code=request.code,
                flow_function_name=flow_function_name,
                file_path=file_path,
            )

            def undo() -> None:
                self._flow_repo.update_flow(
                    flow=existing_flow,
                    code=previous_code,
                    flow_function_name=previous_function,
                    file_path=previous_path,
                )

        try:
            deployment_id = await self._deployment.register(
                project_id=project_id,
                flow_name=request.name,
                code=request.code,
                flow_function_name=flow_function_name,
                deployment_name=deployment_name,
                old_deployment_id=old_deployment_id,
                # The flow's target backend picks the pool; a flow without one goes to the
                # pool of the deployment's default backend.
                work_pool_name=get_backend_work_pool(backend),
            )
            logger.info("Registered deployment: %s", deployment_id)
        except Exception as exc:
            if _registration_may_have_succeeded(exc):
                # A deployment may exist that pulls the source stored above; keep it, so
                # that deployment never runs a source it was not built from.
                logger.warning(
                    "The deployment of flow '%s' may have been created although its "
                    "registration failed; keeping the stored source. Save the flow again.",
                    request.name,
                )
            else:
                _undo_quietly(undo, request.name)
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
                    flow=flow,
                    description=request.description,
                    chip_id=request.chip_id,
                    default_parameters=request.default_parameters,
                    default_run_parameters=request.default_run_parameters,
                    deployment_id=deployment_id,
                    tags=request.tags,
                    folder=folder,
                    # An omitted backend leaves the stored one untouched.
                    backend=backend if backend_change is not None else UNSET,
                )
            else:
                self._flow_repo.update_flow(flow=flow, deployment_id=deployment_id)
        except Exception as exc:
            # The new deployment pulls the source stored above, so it runs what it was
            # registered for; only its ID is not recorded until the flow is saved again.
            raise OperationFailedError(
                code=FLOW_METADATA_SAVE_FAILED,
                message=f"Failed to save the metadata of flow '{request.name}'",
            ) from exc

        action = "Created new" if existing_flow is None else "Updated"
        logger.info(
            "%s flow '%s' in project '%s' by user '%s'", action, request.name, project_id, username
        )
        outcome = "created" if existing_flow is None else "updated"
        return SaveFlowResponse(
            name=request.name,
            file_path=file_path,
            message=f"Flow '{request.name}' {outcome} successfully",
            code=request.code,
        )

    def _create_flow(
        self,
        request: SaveFlowRequest,
        username: str,
        project_id: str,
        folder: str | None,
        file_path: str,
        backend: str | None,
    ) -> FlowRecord:
        """Store a new flow with its source and no deployment yet; the name is claimed here."""
        try:
            return self._flow_repo.create_flow(
                project_id=project_id,
                name=request.name,
                username=username,
                chip_id=request.chip_id,
                description=request.description,
                flow_function_name=request.flow_function_name or request.name,
                default_parameters=request.default_parameters,
                file_path=file_path,
                deployment_id=None,
                tags=request.tags,
                default_run_parameters=request.default_run_parameters,
                folder=folder or "",
                code=request.code,
                backend=backend,
            )
        except DuplicateFlowError as exc:
            # Another writer created the flow after the lookup.
            logger.exception("Flow '%s' was created concurrently", request.name)
            raise _flow_exists(request.name) from exc
        except Exception as exc:
            raise _metadata_save_failed(request.name) from exc

    def _store_source(
        self, flow: FlowRecord, *, code: str, flow_function_name: str, file_path: str
    ) -> None:
        """Store the source a replacement deployment will pull, before it is registered."""
        try:
            self._flow_repo.update_flow(
                flow=flow, code=code, flow_function_name=flow_function_name, file_path=file_path
            )
        except Exception as exc:
            raise _metadata_save_failed(flow.name) from exc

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
                    file_exists=flow.code != "",
                    is_archived=flow.is_archived,
                    archived_at=flow.archived_at,
                    backend=flow.backend,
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

        code = flow.code
        if code == "":
            logger.error("Flow '%s' in project '%s' has no stored source", name, project_id)
            raise NotFoundError(missing_source_message(name))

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
            backend=flow.backend,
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

    def _roll_back_archive(self, flow: FlowRecord, *, was_archived: bool) -> bool:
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

    async def delete_flow(self, name: str, username: str, project_id: str) -> SuccessResponse:
        """Delete a flow's deployment and its stored source and metadata."""
        flow = self._flow_repo.find_by_project_and_name(project_id, name)
        if flow is None:
            raise NotFoundError(f"Flow '{name}' not found")

        if flow.deployment_id is not None and flow.deployment_id != "":
            await self._coordinator.delete_deployment(str(flow.deployment_id))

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

        return SuccessResponse(message=f"Flow '{name}' deleted successfully")


@dataclass(frozen=True, slots=True)
class _BackendChange:
    """A save's explicit target backend; ``None`` resets the flow to the default backend."""

    backend: str | None


def _registration_may_have_succeeded(error: Exception) -> bool:
    """Whether a failed registration may still have created the deployment.

    Only a ``DeploymentRegistrationError`` that does not flag an unknown outcome is known to
    have created nothing; any other error is treated as unknown.
    """
    if isinstance(error, DeploymentRegistrationError):
        return error.outcome_unknown
    return True


def _undo_quietly(undo: Callable[[], None], name: str) -> None:
    """Undo the source write of a save whose registration failed; log a failed undo."""
    try:
        undo()
    except Exception:
        logger.exception("Failed to undo the source write of flow '%s'", name)


def _metadata_save_failed(name: str) -> OperationFailedError:
    """The error a save reports when the flow document cannot be written."""
    return OperationFailedError(
        code=FLOW_METADATA_SAVE_FAILED, message=f"Failed to save the metadata of flow '{name}'"
    )


def missing_source_message(name: str) -> str:
    """The 404 detail for a flow whose metadata exists but whose source was never imported."""
    return (
        f"Flow '{name}' has no stored source. If it was saved before sources moved to the "
        "database, its file was not found when the database was migrated."
    )


def _flow_exists(name: str) -> ConflictError:
    """The conflict a create-only save reports for a name that is already taken."""
    return ConflictError(f"Flow '{name}' already exists. Choose another name.")


def _flow_archived(name: str) -> ValidationError:
    """The refusal of a change to an archived flow, which is read-only until restored."""
    return ValidationError(
        f"Flow '{name}' is archived and read-only. Restore it before making changes."
    )
