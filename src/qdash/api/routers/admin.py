"""Admin router for user and system management."""

import asyncio
import logging
from typing import Annotated

from fastapi import APIRouter, Depends, File, Query, UploadFile, status

from qdash.agent.config import clear_agent_config_cache
from qdash.api.dependencies import get_admin_execution_lock_service
from qdash.api.dependencies.aliases import (
    AdminServiceDep,
    McpUsageServiceDep,
    PluginHookServiceDep,
)
from qdash.api.lib.auth import AdminUserDep
from qdash.api.lib.request_limits import BULK_USER_IMPORT_MAX_BODY_BYTES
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
from qdash.api.schemas.error import Detail
from qdash.api.schemas.mcp_usage import (
    AdminMcpUsageSummaryParams,
    AdminMcpUsageTimeseriesParams,
    McpUsageSummaryResponse,
    McpUsageTimeseriesResponse,
)
from qdash.api.schemas.plugin_hooks import (
    ListPluginHooksResponse,
    PluginHookSetting,
    UpdatePluginHookRequest,
)
from qdash.api.schemas.success import SuccessResponse
from qdash.api.services.admin_execution_lock_service import AdminExecutionLockService
from qdash.common.config.loader import ConfigLoader
from qdash.common.config.metrics import clear_metrics_config_cache
from qdash.common.config.topology import clear_topology_cache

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
    admin: AdminUserDep,
) -> ConfigReloadResponse:
    """Reload cached YAML configuration (admin only).

    `app/plugins.yaml` is not reloaded: the API and the workflow workers load the enabled
    plugins, their event hooks, and the backend configuration once per process. Restart both
    after changing it.
    """
    logger.debug("Admin %s reloading config caches", admin.username)
    ConfigLoader.clear_cache()
    clear_metrics_config_cache()
    clear_agent_config_cache()
    clear_topology_cache()
    return ConfigReloadResponse(
        cleared=[
            "app/settings.yaml",
            "domain/metrics.yaml",
            "agent/config.yaml",
            "agent/chat.yaml",
            "agent/evaluation.yaml",
            "app/workflow.yaml",
            "domain/topologies",
        ],
        restart_required=["app/plugins.yaml"],
        message=(
            "Configuration caches reloaded. Changes to app/plugins.yaml take effect only after "
            "the API and the workflow workers restart."
        ),
    )


@router.get(
    "/users",
    summary="List all users",
    operation_id="listAllUsers",
)
def list_all_users(
    admin: AdminUserDep,
    service: AdminServiceDep,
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
    admin: AdminUserDep,
    service: AdminServiceDep,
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
    admin: AdminUserDep,
    service: AdminServiceDep,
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
        can_create_projects=request.can_create_projects,
    )


@router.delete(
    "/users/{username}",
    summary="Delete user",
    operation_id="deleteUser",
)
def delete_user(
    username: str,
    admin: AdminUserDep,
    service: AdminServiceDep,
) -> SuccessResponse:
    """Delete a user account (admin only)."""
    logger.debug("Admin %s deleting user %s", admin.username, username)
    return service.delete_user(username=username, admin_username=admin.username)


@router.post(
    "/users/bulk-import",
    summary="Bulk import users from CSV",
    operation_id="bulkImportUsers",
    max_body_size=BULK_USER_IMPORT_MAX_BODY_BYTES,
)
async def bulk_import_users(
    admin: AdminUserDep,
    service: AdminServiceDep,
    file: Annotated[UploadFile, File()],
) -> BulkUserImportResponse:
    """Create users from a CSV file and return generated temporary passwords."""
    logger.debug("Admin %s bulk importing users from %s", admin.username, file.filename)
    content = await file.read()
    # Password hashing and the inserts are blocking; keep them off the event loop.
    return await asyncio.to_thread(service.bulk_import_users, content.decode("utf-8-sig"))


# --- Project Management ---


@router.get(
    "/projects",
    summary="List all projects",
    operation_id="listAllProjects",
)
def list_all_projects(
    admin: AdminUserDep,
    service: AdminServiceDep,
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
    admin: AdminUserDep,
    service: AdminServiceDep,
) -> SuccessResponse:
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
    admin: AdminUserDep,
    service: AdminServiceDep,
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
    admin: AdminUserDep,
    service: AdminServiceDep,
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
    admin: AdminUserDep,
    service: AdminServiceDep,
) -> SuccessResponse:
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
    admin: AdminUserDep,
    service: AdminServiceDep,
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
    admin: AdminUserDep,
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
    admin: AdminUserDep,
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
    admin: AdminUserDep,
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


@router.get(
    "/mcp-usage/summary",
    summary="Summarize MCP tool usage across projects",
    operation_id="getAdminMcpUsageSummary",
    responses={
        400: {"model": Detail, "description": "since is not before until"},
        403: {"model": Detail, "description": "The user is not an admin"},
    },
)
def get_admin_mcp_usage_summary(
    admin: AdminUserDep,
    service: McpUsageServiceDep,
    params: Annotated[AdminMcpUsageSummaryParams, Query()],
) -> McpUsageSummaryResponse:
    """Rank the MCP tools of one project or of all by errors, truncation, size, or calls.

    An admin need not be a member of the project. Calls are counted per hour and kept for 90 days.
    """
    logger.debug("Admin %s reading the MCP usage summary", admin.username)
    return service.summary(params.project_id, params)


@router.get(
    "/mcp-usage/timeseries",
    summary="Get MCP tool usage over time",
    operation_id="getAdminMcpUsageTimeseries",
    responses={
        400: {
            "model": Detail,
            "description": "since is not before until, or the window is too long for hourly buckets",
        },
        403: {"model": Detail, "description": "The user is not an admin"},
    },
)
def get_admin_mcp_usage_timeseries(
    admin: AdminUserDep,
    service: McpUsageServiceDep,
    params: Annotated[AdminMcpUsageTimeseriesParams, Query()],
) -> McpUsageTimeseriesResponse:
    """Count the MCP tool calls of one project or of all in each UTC hour or day of a window.

    An admin need not be a member of the project. Buckets without calls are included.
    """
    logger.debug("Admin %s reading the MCP usage time series", admin.username)
    return service.timeseries(params.project_id, params)


# --- Plugin hooks ---


@router.get(
    "/plugins/hooks",
    summary="List plugin hook delivery settings",
    operation_id="listAdminPluginHooks",
    responses={403: {"model": Detail, "description": "The user is not an admin"}},
)
def list_admin_plugin_hooks(
    admin: AdminUserDep,
    service: PluginHookServiceDep,
) -> ListPluginHooksResponse:
    """List the event hooks of the enabled plugins with their runtime delivery settings."""
    logger.debug("Admin %s listing plugin hooks", admin.username)
    return service.list_hooks()


@router.put(
    "/plugins/{plugin_id}/hooks/{hook_name}",
    summary="Set the delivery settings of a plugin hook",
    operation_id="updateAdminPluginHook",
    responses={
        400: {"model": Detail, "description": "events names an event the hook does not receive"},
        403: {"model": Detail, "description": "The user is not an admin"},
        404: {"model": Detail, "description": "No enabled plugin declares the hook"},
    },
)
def update_admin_plugin_hook(
    plugin_id: str,
    hook_name: str,
    request: UpdatePluginHookRequest,
    admin: AdminUserDep,
    service: PluginHookServiceDep,
) -> PluginHookSetting:
    """Replace the hook's runtime delivery settings; an omitted optional field is cleared.

    This API process applies them at once, and other processes within a few seconds. They only
    narrow what the hook receives: credentials and the plugin's own event filter stay in its
    deployment configuration.
    """
    logger.info("Admin %s updating plugin hook %s/%s", admin.username, plugin_id, hook_name)
    return service.update_hook(plugin_id, hook_name, request, admin_username=admin.username)


@router.delete(
    "/plugins/{plugin_id}/hooks/{hook_name}",
    summary="Reset the delivery settings of a plugin hook",
    operation_id="resetAdminPluginHook",
    responses={
        403: {"model": Detail, "description": "The user is not an admin"},
        404: {"model": Detail, "description": "No enabled plugin declares the hook"},
    },
)
def reset_admin_plugin_hook(
    plugin_id: str,
    hook_name: str,
    admin: AdminUserDep,
    service: PluginHookServiceDep,
) -> PluginHookSetting:
    """Remove the hook's runtime override, if any, and return its default settings."""
    logger.info("Admin %s resetting plugin hook %s/%s", admin.username, plugin_id, hook_name)
    return service.reset_hook(plugin_id, hook_name)
