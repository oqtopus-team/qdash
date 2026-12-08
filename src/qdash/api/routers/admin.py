"""Admin router for user and system management."""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, File, UploadFile, status

from qdash.agent.config import clear_agent_config_cache
from qdash.api.dependencies import get_admin_execution_lock_service, get_admin_service
from qdash.api.lib.auth import get_admin_user
from qdash.api.schemas.admin import (
    AddMemberRequest,
    AdminExecutionLockListResponse,
    BulkUserImportResponse,
    ConfigReloadResponse,
    ForceReleaseExecutionLockRequest,
    ForceReleaseExecutionLockResponse,
    MemberItem,
    MemberListResponse,
    ProjectListResponse,
    ReconcileExecutionLockResponse,
    UpdateUserRequest,
    UserDetailResponse,
    UserListResponse,
)
from qdash.api.schemas.auth import User
from qdash.api.services.admin_execution_lock_service import AdminExecutionLockService
from qdash.api.services.admin_service import AdminService
from qdash.common.config.loader import ConfigLoader
from qdash.common.config.metrics import clear_metrics_config_cache

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/admin",
    responses={404: {"description": "Not found"}},
)


@router.post(
    "/config/reload",
    summary="Reload configuration caches",
    operation_id="reloadConfigCaches",
)
def reload_config_caches(
    admin: Annotated[User, Depends(get_admin_user)],
) -> ConfigReloadResponse:
    """Reload cached YAML configuration (admin only)."""
    logger.debug("Admin %s reloading config caches", admin.username)
    ConfigLoader.clear_cache()
    clear_metrics_config_cache()
    clear_agent_config_cache()
    return ConfigReloadResponse(
        cleared=[
            "app/settings.yaml",
            "domain/metrics.yaml",
            "agent/config.yaml",
            "agent/chat.yaml",
            "agent/evaluation.yaml",
            "app/backend.yaml",
            "app/workflow.yaml",
        ]
    )


@router.get(
    "/users",
    summary="List all users",
    operation_id="listAllUsers",
)
def list_all_users(
    admin: Annotated[User, Depends(get_admin_user)],
    service: Annotated[AdminService, Depends(get_admin_service)],
    skip: int = 0,
    limit: int = 100,
) -> UserListResponse:
    """List all users in the system (admin only)."""
    logger.debug("Admin %s listing all users", admin.username)
    return service.list_users(skip=skip, limit=limit)


@router.get(
    "/users/{username}",
    summary="Get user details",
    operation_id="getUserDetails",
)
def get_user_details(
    username: str,
    admin: Annotated[User, Depends(get_admin_user)],
    service: Annotated[AdminService, Depends(get_admin_service)],
) -> UserDetailResponse:
    """Get detailed information about a specific user (admin only)."""
    logger.debug("Admin %s getting details for user %s", admin.username, username)
    return service.get_user_details(username)


@router.put(
    "/users/{username}",
    summary="Update user settings",
    operation_id="updateUserSettings",
)
def update_user_settings(
    username: str,
    request: UpdateUserRequest,
    admin: Annotated[User, Depends(get_admin_user)],
    service: Annotated[AdminService, Depends(get_admin_service)],
) -> UserDetailResponse:
    """Update user settings (admin only)."""
    logger.debug("Admin %s updating user %s", admin.username, username)
    return service.update_user(
        username=username,
        admin_username=admin.username,
        display_name=request.display_name,
        organization=request.organization,
        avatar_key=request.avatar_key,
        disabled=request.disabled,
        system_role=request.system_role,
    )


@router.delete(
    "/users/{username}",
    summary="Delete user",
    operation_id="deleteUser",
)
def delete_user(
    username: str,
    admin: Annotated[User, Depends(get_admin_user)],
    service: Annotated[AdminService, Depends(get_admin_service)],
) -> dict[str, str]:
    """Delete a user account (admin only)."""
    logger.debug("Admin %s deleting user %s", admin.username, username)
    return service.delete_user(username=username, admin_username=admin.username)


@router.post(
    "/users/bulk-import",
    summary="Bulk import users from CSV",
    operation_id="bulkImportUsers",
)
async def bulk_import_users(
    admin: Annotated[User, Depends(get_admin_user)],
    service: Annotated[AdminService, Depends(get_admin_service)],
    file: Annotated[UploadFile, File()],
) -> BulkUserImportResponse:
    """Create users from a CSV file and return generated temporary passwords."""
    logger.debug("Admin %s bulk importing users from %s", admin.username, file.filename)
    content = await file.read()
    return service.bulk_import_users(content.decode("utf-8-sig"))


# --- Project Management ---


@router.get(
    "/projects",
    summary="List all projects",
    operation_id="listAllProjects",
)
def list_all_projects(
    admin: Annotated[User, Depends(get_admin_user)],
    service: Annotated[AdminService, Depends(get_admin_service)],
    skip: int = 0,
    limit: int = 100,
) -> ProjectListResponse:
    """List all projects in the system (admin only)."""
    logger.debug("Admin %s listing all projects", admin.username)
    return service.list_projects(skip=skip, limit=limit)


@router.delete(
    "/projects/{project_id}",
    summary="Delete project",
    operation_id="adminDeleteProject",
)
def admin_delete_project(
    project_id: str,
    admin: Annotated[User, Depends(get_admin_user)],
    service: Annotated[AdminService, Depends(get_admin_service)],
) -> dict[str, str]:
    """Delete a project and all its memberships (admin only)."""
    logger.debug("Admin %s deleting project %s", admin.username, project_id)
    return service.delete_project(project_id=project_id, admin_username=admin.username)


# --- Member Management ---


@router.get(
    "/projects/{project_id}/members",
    summary="List project members",
    operation_id="listProjectMembersAdmin",
)
def list_project_members_admin(
    project_id: str,
    admin: Annotated[User, Depends(get_admin_user)],
    service: Annotated[AdminService, Depends(get_admin_service)],
) -> MemberListResponse:
    """List all members of a project (admin only)."""
    logger.debug("Admin %s listing members for project %s", admin.username, project_id)
    return service.list_project_members(project_id)


@router.post(
    "/projects/{project_id}/members",
    status_code=status.HTTP_201_CREATED,
    summary="Add member to project",
    operation_id="addProjectMemberAdmin",
)
def add_project_member_admin(
    project_id: str,
    request: AddMemberRequest,
    admin: Annotated[User, Depends(get_admin_user)],
    service: Annotated[AdminService, Depends(get_admin_service)],
) -> MemberItem:
    """Add a member to a project (admin only)."""
    logger.debug("Admin %s adding %s to project %s", admin.username, request.username, project_id)
    return service.add_project_member(
        project_id=project_id,
        username=request.username,
        role=request.role,
        admin_username=admin.username,
    )


@router.delete(
    "/projects/{project_id}/members/{username}",
    summary="Remove member from project",
    operation_id="removeProjectMemberAdmin",
)
def remove_project_member_admin(
    project_id: str,
    username: str,
    admin: Annotated[User, Depends(get_admin_user)],
    service: Annotated[AdminService, Depends(get_admin_service)],
) -> dict[str, str]:
    """Remove a member from a project (admin only)."""
    logger.debug("Admin %s removing %s from project %s", admin.username, username, project_id)
    return service.remove_project_member(project_id=project_id, username=username)


@router.post(
    "/users/{username}/project",
    status_code=status.HTTP_201_CREATED,
    summary="Create project for user",
    operation_id="createProjectForUser",
)
def create_project_for_user(
    username: str,
    admin: Annotated[User, Depends(get_admin_user)],
    service: Annotated[AdminService, Depends(get_admin_service)],
) -> UserDetailResponse:
    """Create a default project for a user who doesn't have one (admin only)."""
    logger.debug("Admin %s creating project for user %s", admin.username, username)
    return service.create_project_for_user(username)


# --- Execution Locks ---


@router.get(
    "/execution-locks",
    summary="List held execution locks",
    operation_id="listAdminExecutionLocks",
)
def list_admin_execution_locks(
    admin: Annotated[User, Depends(get_admin_user)],
    service: Annotated[AdminExecutionLockService, Depends(get_admin_execution_lock_service)],
) -> AdminExecutionLockListResponse:
    """List every project whose execution lock is held, with its claims and open executions."""
    logger.debug("Admin %s listing execution locks", admin.username)
    return service.list_locks()


@router.post(
    "/execution-locks/{project_id}/reconcile",
    summary="Reconcile an execution lock against Prefect",
    operation_id="reconcileAdminExecutionLock",
    responses={404: {"description": "The project has no execution lock"}},
)
def reconcile_admin_execution_lock(
    project_id: str,
    admin: Annotated[User, Depends(get_admin_user)],
    service: Annotated[AdminExecutionLockService, Depends(get_admin_execution_lock_service)],
) -> ReconcileExecutionLockResponse:
    """Release claims whose flow runs Prefect reports as ended; running claims are kept."""
    logger.info("Admin %s reconciling the execution lock of %s", admin.username, project_id)
    return service.reconcile(project_id)


@router.post(
    "/execution-locks/{project_id}/release",
    summary="Force-release an execution lock",
    operation_id="forceReleaseAdminExecutionLock",
    responses={404: {"description": "The lock or the claim owner was not found"}},
)
def force_release_admin_execution_lock(
    project_id: str,
    request: ForceReleaseExecutionLockRequest,
    admin: Annotated[User, Depends(get_admin_user)],
    service: Annotated[AdminExecutionLockService, Depends(get_admin_execution_lock_service)],
) -> ForceReleaseExecutionLockResponse:
    """Cancel the Prefect runs best-effort, fail open executions and tasks, and clear claims.

    Omitting ``execution_id`` releases every claim on the project. Prefect errors are
    returned as warnings and never block the release.
    """
    return service.force_release(
        project_id=project_id,
        execution_id=request.execution_id,
        admin_username=admin.username,
    )
