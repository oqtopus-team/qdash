"""Project management API router."""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, status

from qdash.api.dependencies.aliases import ProjectServiceDep
from qdash.api.lib.auth import CurrentUserDep
from qdash.api.lib.project import (
    ProjectContext,
    get_project_context_from_path,
    get_project_context_owner_from_path,
)
from qdash.api.schemas.project import (
    MemberInvite,
    MemberListResponse,
    MemberResponse,
    MemberUpdate,
    ProjectCreate,
    ProjectListResponse,
    ProjectResponse,
    ProjectUpdate,
)
from qdash.api.services.project_service import ProjectService
from qdash.datamodel.project import ProjectRole

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/projects",
    tags=["projects"],
    responses={404: {"description": "Not found"}},
)


# --- Project CRUD ---


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    summary="Create a new project",
    operation_id="createProject",
)
def create_project(
    project_data: ProjectCreate,
    current_user: CurrentUserDep,
    service: ProjectServiceDep,
) -> ProjectResponse:
    """Create a new project with the current user as owner.

    System administrators and users an administrator allowed to create projects
    (``can_create_projects``) may call this; others receive 403. A user without a default
    project gets the new project as their default.
    """
    logger.debug("Creating project '%s' for user %s", project_data.name, current_user.username)
    project = service.create_owned_project(
        current_user,
        name=project_data.name,
        description=project_data.description,
        tags=project_data.tags,
    )
    return ProjectService.to_project_response(project, ProjectRole.OWNER)


@router.get(
    "",
    summary="List user's projects",
    operation_id="listProjects",
)
def list_projects(
    current_user: CurrentUserDep,
    service: ProjectServiceDep,
) -> ProjectListResponse:
    """List the projects the user is an active member of, with the user's role in each."""
    logger.debug("Listing projects for user %s", current_user.username)

    projects = service.list_projects_with_roles(current_user.username)

    return ProjectListResponse(
        projects=[ProjectService.to_project_response(p, role) for p, role in projects],
        total=len(projects),
    )


@router.get(
    "/{project_id}",
    summary="Get project details",
    operation_id="getProject",
)
def get_project(
    ctx: Annotated[ProjectContext, Depends(get_project_context_from_path)],
) -> ProjectResponse:
    """Get details of a specific project."""
    return ProjectService.to_project_response(ctx.project, ctx.role)


@router.patch(
    "/{project_id}",
    summary="Update project",
    operation_id="updateProject",
)
def update_project(
    project_data: ProjectUpdate,
    ctx: Annotated[ProjectContext, Depends(get_project_context_owner_from_path)],
    service: ProjectServiceDep,
) -> ProjectResponse:
    """Update project settings. Owner only."""
    project = service.update_project(
        ctx.project,
        {
            "name": project_data.name,
            "description": project_data.description,
            "tags": project_data.tags,
            "default_role": project_data.default_role,
        },
    )
    return ProjectService.to_project_response(project, ctx.role)


@router.delete(
    "/{project_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete project",
    operation_id="deleteProject",
)
def delete_project(
    ctx: Annotated[ProjectContext, Depends(get_project_context_owner_from_path)],
    service: ProjectServiceDep,
) -> None:
    """Delete a project and its memberships. Owner only.

    The owner's default project cannot be deleted; set another default first. A project
    with a running workflow or calibration cannot be deleted either (409). Users whose
    default it was are left without a default project.
    """
    service.delete_owned_project(ctx.project, ctx.user)


# --- Member Management ---


@router.get(
    "/{project_id}/members",
    summary="List project members",
    operation_id="listProjectMembers",
)
def list_members(
    ctx: Annotated[ProjectContext, Depends(get_project_context_from_path)],
    service: ProjectServiceDep,
) -> MemberListResponse:
    """List active members of a project."""
    memberships = service.list_members(ctx.project_id)

    return MemberListResponse(
        members=[ProjectService.to_member_response(m) for m in memberships],
        total=len(memberships),
    )


@router.post(
    "/{project_id}/members",
    status_code=status.HTTP_201_CREATED,
    summary="Invite a member",
    operation_id="inviteProjectMember",
)
def invite_member(
    invite_data: MemberInvite,
    ctx: Annotated[ProjectContext, Depends(get_project_context_owner_from_path)],
    service: ProjectServiceDep,
) -> MemberResponse:
    """Invite a user to the project. Owner only."""
    membership = service.invite_member(
        project_id=ctx.project_id,
        username=invite_data.username,
        role=invite_data.role,
        admin_username=ctx.user.username,
    )
    return ProjectService.to_member_response(membership)


@router.patch(
    "/{project_id}/members/{username}",
    summary="Update member role",
    operation_id="updateProjectMember",
)
def update_member(
    username: str,
    update_data: MemberUpdate,
    ctx: Annotated[ProjectContext, Depends(get_project_context_owner_from_path)],
    service: ProjectServiceDep,
) -> MemberResponse:
    """Update a member's role. Owner only."""
    membership = service.update_member(
        project_id=ctx.project_id,
        username=username,
        role=update_data.role,
    )
    return ProjectService.to_member_response(membership)


@router.delete(
    "/{project_id}/members/{username}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Remove member",
    operation_id="removeProjectMember",
)
def remove_member(
    username: str,
    ctx: Annotated[ProjectContext, Depends(get_project_context_owner_from_path)],
    service: ProjectServiceDep,
) -> None:
    """Remove a member from the project. Owner only."""
    service.remove_member(
        project_id=ctx.project_id,
        username=username,
        admin_username=ctx.user.username,
    )


# --- Transfer ownership ---


@router.post(
    "/{project_id}/transfer",
    summary="Transfer project ownership",
    operation_id="transferProjectOwnership",
)
def transfer_ownership(
    project_id: str,
    new_owner: MemberInvite,
    current_user: CurrentUserDep,
    service: ProjectServiceDep,
) -> ProjectResponse:
    """Transfer project ownership to another user.

    The project owner may transfer to an active member; a system administrator may transfer
    to any enabled user. The previous owner stays in the project as an editor, and the
    response's ``role`` is the caller's role after the transfer.
    """
    project = service.transfer_ownership_as(
        current_user, project_id=project_id, new_owner_username=new_owner.username
    )
    # The caller's role after the transfer: a previous owner is now an editor.
    return ProjectService.to_project_response(
        project, service.member_role(project.project_id, current_user)
    )
