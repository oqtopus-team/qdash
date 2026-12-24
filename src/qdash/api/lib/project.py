"""Project permission dependencies for API endpoints."""

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated

from fastapi import Depends, Header, HTTPException, Path, status

from qdash.api.lib.auth import get_current_active_user
from qdash.api.lib.auth_cache import cached_membership_role, cached_project
from qdash.api.schemas.auth import User
from qdash.datamodel.project import ProjectPermission, ProjectRole, role_has_permission
from qdash.datamodel.user import SystemRole
from qdash.repository.project import MongoProjectRepository
from qdash.repository.project_membership import MongoProjectMembershipRepository

if TYPE_CHECKING:
    from qdash.repository.project import ProjectDocument

logger = logging.getLogger(__name__)


@dataclass
class ProjectContext:
    """Context object containing project and user information."""

    project_id: str
    project: "ProjectDocument"
    user: User
    role: ProjectRole


def get_project_id_from_header(
    x_project_id: Annotated[str | None, Header(alias="X-Project-Id")] = None,
) -> str | None:
    """Extract project_id from X-Project-Id header."""
    return x_project_id


def get_project_id_from_path(
    project_id: Annotated[str, Path(description="Project identifier")],
) -> str:
    """Extract project_id from path parameter."""
    return project_id


def _resolve_project_id(
    user: User,
    project_id_header: str | None = None,
    project_id_path: str | None = None,
) -> str:
    """Resolve the effective project_id from various sources.

    Priority:
    1. Path parameter (explicit)
    2. Header (X-Project-Id)
    3. User's default project
    4. The only project the user owns (fallback)

    A user without a default who owns several projects must name one: picking any of them
    would send requests to a project the user did not choose.
    """
    if project_id_path is not None and project_id_path != "":
        return project_id_path
    if project_id_header is not None and project_id_header != "":
        return project_id_header
    if user.default_project_id is not None and user.default_project_id != "":
        return str(user.default_project_id)

    owned_projects = (
        MongoProjectRepository().find({"owner_user_id": user.user_id}) if user.user_id else []
    )
    if len(owned_projects) == 1:
        return str(owned_projects[0].project_id)

    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail=(
            "Project ID is required. Provide it with the X-Project-Id header or a path "
            "parameter, or set a default project."
        ),
    )


def _get_membership_role(project_id: str, username: str, user_id: str | None) -> ProjectRole | None:
    """Get the user's role from an active membership in the project."""
    if user_id is None or user_id == "":
        return None

    def load() -> ProjectRole | None:
        membership = MongoProjectMembershipRepository().get_active_membership(
            project_id, username, user_id
        )
        return membership.role if membership is not None else None

    return cached_membership_role(project_id, user_id, load)


def effective_project_role(
    project: "ProjectDocument", user_id: str | None, membership_role: ProjectRole | None
) -> ProjectRole | None:
    """The user's role in the project, with the project's owner field as the single owner.

    An active membership gives its role, except that an owner membership of anyone but the
    owner named by ``project.owner_user_id``, such as one an interrupted transfer left
    behind, counts as Editor. Without a membership, only that owner has access, as Owner.
    """
    if membership_role is None:
        is_owner = bool(user_id) and project.owner_user_id == user_id
        return ProjectRole.OWNER if is_owner else None
    return effective_membership_role(project, user_id, membership_role)


def effective_membership_role(
    project: "ProjectDocument", user_id: str | None, membership_role: ProjectRole
) -> ProjectRole:
    """An active membership's role, an owner one of anyone but the project's owner as Editor."""
    is_owner = bool(user_id) and project.owner_user_id == user_id
    if membership_role == ProjectRole.OWNER and not is_owner:
        return ProjectRole.EDITOR
    return membership_role


def _check_permission(
    project_id: str,
    user: User,
    required_permission: ProjectPermission = ProjectPermission.READ,
) -> tuple["ProjectDocument", ProjectRole]:
    """Check if user has permission to access project.

    Args:
        project_id: The project identifier
        user: The authenticated user
        required_permission: Coarse project permission required for this endpoint.

    Returns:
        Tuple of (ProjectDocument, user's role)

    Raises:
        HTTPException: If project not found or user lacks permission
    """
    # Find project
    project = cached_project(project_id, lambda: MongoProjectRepository().find_by_id(project_id))
    if project is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project '{project_id}' not found",
        )

    role = effective_project_role(
        project, user.user_id, _get_membership_role(project_id, user.username, user.user_id)
    )
    if role is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"You do not have access to project '{project_id}'",
        )

    if not role_has_permission(role, required_permission):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Insufficient permissions. Required: {required_permission.value}",
        )

    return project, role


def get_project_context(
    user: Annotated[User, Depends(get_current_active_user)],
    project_id_header: Annotated[str | None, Depends(get_project_id_from_header)] = None,
) -> ProjectContext:
    """Get project context with viewer or higher permission.

    Use this dependency for read-only endpoints.
    """
    project_id = _resolve_project_id(user, project_id_header)
    project, role = _check_permission(project_id, user)
    return ProjectContext(project_id=project_id, project=project, user=user, role=role)


def get_project_context_owner(
    user: Annotated[User, Depends(get_current_active_user)],
    project_id_header: Annotated[str | None, Depends(get_project_id_from_header)] = None,
) -> ProjectContext:
    """Get project context with owner permission only.

    Use this dependency for admin endpoints (e.g., project settings, member management).
    """
    project_id = _resolve_project_id(user, project_id_header)
    project, role = _check_permission(project_id, user, required_permission=ProjectPermission.ADMIN)
    return ProjectContext(project_id=project_id, project=project, user=user, role=role)


def get_project_context_editor(
    user: Annotated[User, Depends(get_current_active_user)],
    project_id_header: Annotated[str | None, Depends(get_project_id_from_header)] = None,
) -> ProjectContext:
    """Get project context with editor or owner permission.

    Use this dependency for operational write endpoints.
    """
    project_id = _resolve_project_id(user, project_id_header)
    project, role = _check_permission(project_id, user, required_permission=ProjectPermission.WRITE)
    return ProjectContext(project_id=project_id, project=project, user=user, role=role)


MUTATING_PLUGIN_TOOL_FORBIDDEN = (
    "Plugin agent tools that change state need editor permission on a project named with "
    "the X-Project-Id header, or system admin privileges"
)


def authorize_plugin_agent_tool(
    user: User, project_id_header: str | None, *, read_only: bool
) -> ProjectContext | None:
    """Check that ``user`` may run a plugin agent tool and return the project it runs in.

    A read-only tool needs viewer access to the project the ``X-Project-Id`` header names,
    and runs without a project when the header is absent. A tool that changes state needs
    editor access to the named project, or, without the header, system admin privileges.

    Raises:
        HTTPException: 404 for an unknown project, 403 when the user lacks the permission.
    """
    if project_id_header is not None and project_id_header != "":
        permission = ProjectPermission.READ if read_only else ProjectPermission.WRITE
        project, role = _check_permission(project_id_header, user, permission)
        return ProjectContext(project_id=project_id_header, project=project, user=user, role=role)
    if not read_only and user.system_role != SystemRole.ADMIN:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=MUTATING_PLUGIN_TOOL_FORBIDDEN
        )
    return None


SOURCE_PROJECT_NOT_FOUND = "Source project not found"


def require_viewable_source_project(project_id: str, user: User) -> None:
    """Check that ``user`` can view a project named in a request body, not in the path.

    An unknown project and one the user cannot view both raise the same 404, so a caller
    cannot probe which project IDs exist.

    Raises:
        HTTPException: 404 when the project is unknown or not viewable.
    """
    try:
        _check_permission(project_id, user, ProjectPermission.READ)
    except HTTPException as exc:
        if exc.status_code in (status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail=SOURCE_PROJECT_NOT_FOUND
            ) from None
        raise


# --- Path-based dependencies for /projects/{project_id} endpoints ---


def get_project_context_from_path(
    project_id: Annotated[str, Path(description="Project identifier")],
    user: Annotated[User, Depends(get_current_active_user)],
) -> ProjectContext:
    """Get project context from path parameter with viewer or higher permission.

    Use this dependency for project router read endpoints with /{project_id}.
    """
    project, role = _check_permission(project_id, user)
    return ProjectContext(project_id=project_id, project=project, user=user, role=role)


def get_project_context_owner_from_path(
    project_id: Annotated[str, Path(description="Project identifier")],
    user: Annotated[User, Depends(get_current_active_user)],
) -> ProjectContext:
    """Get project context from path parameter with owner permission only.

    Use this dependency for project router admin endpoints with /{project_id}.
    """
    project, role = _check_permission(project_id, user, required_permission=ProjectPermission.ADMIN)
    return ProjectContext(project_id=project_id, project=project, user=user, role=role)


def get_project_context_editor_from_path(
    project_id: Annotated[str, Path(description="Project identifier")],
    user: Annotated[User, Depends(get_current_active_user)],
) -> ProjectContext:
    """Get project context from path parameter with editor or owner permission."""
    project, role = _check_permission(project_id, user, required_permission=ProjectPermission.WRITE)
    return ProjectContext(project_id=project_id, project=project, user=user, role=role)


ProjectContextDep = Annotated[ProjectContext, Depends(get_project_context)]
EditorProjectContextDep = Annotated[ProjectContext, Depends(get_project_context_editor)]
OwnerProjectContextDep = Annotated[ProjectContext, Depends(get_project_context_owner)]
