"""Service for project and membership management."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, NoReturn
from uuid import uuid4

from fastapi import HTTPException, status

from qdash.api.lib.auth_cache import (
    invalidate_membership_cache,
    invalidate_project_cache,
    invalidate_user_auth_cache,
)
from qdash.api.lib.errors import (
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from qdash.api.lib.project import effective_membership_role
from qdash.api.schemas.project import MemberResponse, ProjectResponse
from qdash.api.services.project_ownership import ProjectOwnershipMixin
from qdash.common.utils.datetime import now
from qdash.datamodel.execution import ExecutionStatusModel
from qdash.datamodel.project import ProjectRole
from qdash.datamodel.user import SystemRole
from qdash.repository import (
    MongoExecutionHistoryRepository,
    MongoExecutionLockRepository,
    MongoProjectMembershipRepository,
    MongoProjectRepository,
    MongoUserRepository,
)
from qdash.repository.project import DuplicateProjectNameError, ProjectRecord
from qdash.repository.project_membership import ProjectMembershipRecord

if TYPE_CHECKING:
    from collections.abc import Iterable

    from qdash.api.schemas.auth import User
    from qdash.repository.user import UserRecord

logger = logging.getLogger(__name__)

_RUNNING_MESSAGE = (
    "A workflow or calibration is running in this project. "
    "Wait for it to finish or cancel it before deleting the project."
)
_MEMBER_CHANGED_MESSAGE = (
    "The membership of '{username}' changed meanwhile, for example by an ownership transfer. "
    "Reload and try again."
)


class ProjectService(ProjectOwnershipMixin):
    """Service for project lifecycle and membership operations."""

    def __init__(
        self,
        project_repo: MongoProjectRepository | None = None,
        membership_repo: MongoProjectMembershipRepository | None = None,
        user_repo: MongoUserRepository | None = None,
        execution_lock_repo: MongoExecutionLockRepository | None = None,
        execution_history_repo: MongoExecutionHistoryRepository | None = None,
    ) -> None:
        """Initialize the service with repositories.

        Repositories default to new instances if not provided,
        for backward compatibility with ``ProjectService()`` usage.
        """
        self._project_repo = project_repo or MongoProjectRepository()
        self._membership_repo = membership_repo or MongoProjectMembershipRepository()
        self._user_repo = user_repo or MongoUserRepository()
        self._execution_lock_repo = execution_lock_repo or MongoExecutionLockRepository()
        self._execution_history_repo = execution_history_repo or MongoExecutionHistoryRepository()

    @staticmethod
    def to_project_response(
        project: ProjectRecord, role: ProjectRole | None = None
    ) -> ProjectResponse:
        """Convert ProjectRecord to ProjectResponse, with the caller's role when known."""
        return ProjectResponse(
            project_id=project.project_id,
            owner_user_id=project.owner_user_id,
            owner_username=project.owner_username,
            name=project.name,
            description=project.description,
            tags=project.tags,
            default_role=project.default_role,
            role=role,
            created_at=project.system_info.created_at,
            updated_at=project.system_info.updated_at,
        )

    @staticmethod
    def to_member_response(
        membership: ProjectMembershipRecord,
    ) -> MemberResponse:
        """Convert ProjectMembershipRecord to MemberResponse."""
        user = MongoUserRepository().find_one({"user_id": membership.user_id})
        return MemberResponse(
            project_id=membership.project_id,
            user_id=membership.user_id,
            username=membership.username,
            display_name=user.display_name if user else None,
            organization=user.organization if user else None,
            avatar_key=user.avatar_key if user else None,
            role=membership.role,
            status=membership.status,
            invited_by_user_id=membership.invited_by_user_id,
            invited_by=membership.invited_by,
            last_accessed_at=membership.last_accessed_at,
        )

    def create_project(
        self,
        owner_username: str,
        name: str,
        description: str | None = None,
        tags: Iterable[str] | None = None,
        default_role: ProjectRole = ProjectRole.VIEWER,
    ) -> ProjectRecord:
        """Create a project and register owner membership.

        Parameters
        ----------
        owner_username : str
            Username of the project owner.
        name : str
            Project name.
        description : str | None
            Project description.
        tags : Iterable[str] | None
            Project tags.
        default_role : ProjectRole
            Default role for new members.

        Returns
        -------
        ProjectRecord
            The created project.

        Raises
        ------
        ConflictError
            If the owner already has a project with this name.

        """
        owner_user_id = self._user_id_for_username(owner_username)
        if owner_user_id is None or owner_user_id == "":
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"User '{owner_username}' not found",
            )
        project = ProjectRecord(
            owner_user_id=owner_user_id,
            owner_username=owner_username,
            name=name,
            description=description,
            tags=list(tags or []),
            default_role=default_role,
        )
        try:
            self._project_repo.insert(project)
        except DuplicateProjectNameError as err:
            raise ConflictError(
                f"User '{owner_username}' already owns a project named '{project.name}'"
            ) from err
        logger.debug("Created project %s for %s", project.project_id, owner_username)
        try:
            self._ensure_membership(
                project_id=project.project_id,
                username=owner_username,
                role=ProjectRole.OWNER,
                status="active",
            )
        except Exception:
            # A project without its owner membership is unreachable for the owner, so the
            # insert is undone; the membership error is the one reported.
            self._delete_orphan_project(project)
            raise
        return project

    def ensure_owner_membership(self, project: ProjectRecord) -> None:
        """Give the project's owner the active owner membership ``create_project`` writes.

        Idempotent; it restores the membership of a project whose creation was interrupted
        after the insert.
        """
        self._ensure_membership(
            project_id=project.project_id,
            username=project.owner_username,
            role=ProjectRole.OWNER,
            status="active",
        )

    def _delete_orphan_project(self, project: ProjectRecord) -> None:
        """Remove a project whose owner membership could not be written, logging a failure."""
        try:
            self._project_repo.delete(project)
        except Exception:
            logger.exception("Could not remove project %s left without owner", project.project_id)

    @staticmethod
    def can_create_projects(user: User | UserRecord) -> bool:
        """Return whether ``user`` may create a project they own.

        Project creation is an explicit grant: system administrators always hold it, and a
        regular user holds it only after an administrator sets ``can_create_projects``. The
        owner of a project has editor rights in it, including creating chips and running
        flows, so the grant is not given implicitly by joining or owning another project.
        """
        return user.system_role == SystemRole.ADMIN or user.can_create_projects

    def create_owned_project(
        self,
        requester: User,
        name: str,
        description: str | None = None,
        tags: Iterable[str] | None = None,
    ) -> ProjectRecord:
        """Create a project owned by ``requester`` after checking the creation grant.

        A user without a default project gets the new project as their default, so the
        API context resolves without an explicit ``X-Project-Id`` header.

        Raises
        ------
        PermissionDeniedError
            If the requester may not create projects.
        ConflictError
            If the requester already owns a project with this name.

        """
        # Read the grant from storage: the auth snapshot may be cached, and an administrator
        # revoking ``can_create_projects`` takes effect at once.
        stored = self._user_repo.find_one({"user_id": requester.user_id})
        if stored is None or not self.can_create_projects(stored):
            raise PermissionDeniedError(
                "You are not allowed to create projects. Ask an administrator for access."
            )
        project = self.create_project(
            owner_username=requester.username,
            name=name.strip(),
            description=description,
            tags=tags,
        )
        # The auth snapshot may be stale, so the write itself carries the no-default condition.
        if (
            self._user_repo.set_default_project(
                requester.user_id, project.project_id, only_if_unset=True
            )
            is not None
        ):
            invalidate_user_auth_cache(requester.user_id)
        logger.info("User %s created project %s", requester.username, project.project_id)
        return project

    def set_default_project(self, requester: User, project_id: str) -> UserRecord:
        """Make ``project_id`` the requester's default project.

        The requester must be an active member or the owner of the project, so a default
        never points at a project the user cannot read.

        Raises
        ------
        NotFoundError
            If the project or the user does not exist.
        PermissionDeniedError
            If the requester has no access to the project.

        """
        project = self._project_repo.find_by_id(project_id)
        if project is None:
            raise NotFoundError(f"Project '{project_id}' not found")
        if not self._has_access(project_id, requester, project):
            raise PermissionDeniedError(f"You do not have access to project '{project_id}'")
        written = self._user_repo.set_default_project(requester.user_id, project_id)
        if written is None:
            raise NotFoundError(f"User '{requester.username}' not found")
        invalidate_user_auth_cache(requester.user_id)
        # A removal that ran between the check and the write cleared no default yet: check
        # again and take the default back, so it never names a project the user left. Only
        # this write is taken back; a later one, after the user was invited again, is kept.
        if not self._has_access(project_id, requester):
            self._user_repo.clear_default_project_for_user(
                requester.user_id, project_id, expected_token=written
            )
            invalidate_user_auth_cache(requester.user_id)
            raise PermissionDeniedError(f"You do not have access to project '{project_id}'")
        user = self._user_repo.find_one({"user_id": requester.user_id})
        if user is None:
            raise NotFoundError(f"User '{requester.username}' not found")
        return user

    def _has_access(
        self, project_id: str, user: User, project: ProjectRecord | None = None
    ) -> bool:
        """Return whether ``user`` is an active member or the owner of the project."""
        if project is None:
            project = self._project_repo.find_by_id(project_id)
            if project is None:
                return False
        membership = self._membership_repo.get_active_membership(
            project_id, user.username, user.user_id
        )
        return membership is not None or project.owner_user_id == user.user_id

    def set_user_default_project(self, user: UserRecord, project_id: str) -> None:
        """Set the default project for a user and persist only that field.

        Parameters
        ----------
        user : UserRecord
            The user document; its ``default_project_id`` is updated in place.
        project_id : str
            The project ID to set as default.

        """
        self._user_repo.set_default_project(user.user_id, project_id)
        user.default_project_id = project_id
        invalidate_user_auth_cache(user.user_id)

    def list_projects(self, username: str) -> list[ProjectRecord]:
        """List all projects the user has access to.

        Parameters
        ----------
        username : str
            The username to list projects for.

        Returns
        -------
        list[ProjectRecord]
            List of projects.

        """
        return [project for project, _ in self.list_projects_with_roles(username)]

    def list_projects_with_roles(self, username: str) -> list[tuple[ProjectRecord, ProjectRole]]:
        """List the user's active projects, sorted by name, each with the user's role."""
        user_id = self._user_id_for_username(username)
        memberships = self._membership_repo.find_by_user(user_id, status="active")
        roles = {m.project_id: m.role for m in memberships}
        projects = self._project_repo.find({"project_id": {"$in": list(roles)}})
        projects.sort(key=lambda project: (project.name.casefold(), project.project_id))
        # The same role the project's permission checks give, an owner membership of
        # anyone but the project's owner counting as Editor.
        return [
            (project, effective_membership_role(project, user_id, roles[project.project_id]))
            for project in projects
        ]

    def update_project(self, project: ProjectRecord, data: dict[str, Any]) -> ProjectRecord:
        """Update project fields.

        Parameters
        ----------
        project : ProjectRecord
            The project to update.
        data : dict
            Fields to update (name, description, tags, default_role).

        Returns
        -------
        ProjectRecord
            The updated project.

        Raises
        ------
        ConflictError
            If the owner already has another project with the new name.

        """
        fields: dict[str, Any] = {}
        if data.get("name") is not None:
            fields["name"] = data["name"].strip()
        if data.get("description") is not None:
            fields["description"] = data["description"]
        if data.get("tags") is not None:
            fields["tags"] = data["tags"]
        if data.get("default_role") is not None:
            fields["default_role"] = ProjectRole(data["default_role"]).value

        # Only the edited fields are written: saving the whole project read before would put
        # back the owner of a transfer that completed meanwhile.
        try:
            updated = self._project_repo.update_fields(project.project_id, fields)
        except DuplicateProjectNameError as err:
            raise ConflictError(
                f"User '{project.owner_username}' already owns a project named "
                f"'{fields.get('name', project.name)}'"
            ) from err
        finally:
            invalidate_project_cache(project.project_id)
        if updated is None:
            raise NotFoundError(f"Project '{project.project_id}' not found")
        return updated

    def delete_project(self, project_id: str, *, expected_owner_user_id: str | None = None) -> None:
        """Delete a project and its memberships.

        The project's execution lock is held for the deletion, so no workflow or calibration
        is dispatched meanwhile, and kept once the project is gone, so a request authorized
        before the deletion cannot dispatch one after it. The project document is deleted
        first, in one write that
        also checks no ownership transfer holds its lock and, for an owner's request, that
        ``expected_owner_user_id`` still owns it; only then are its memberships and the
        defaults naming it removed. Users whose default it was are left without one.

        Raises
        ------
        ConflictError
            If a workflow or calibration of the project is running, or an ownership transfer
            of it is in progress.
        PermissionDeniedError
            If ``expected_owner_user_id`` no longer owns the project.
        NotFoundError
            If the project no longer exists.

        """
        holder = f"project-deletion:{uuid4().hex}"
        if not self._execution_lock_repo.try_lock(project_id, execution_id=holder):
            raise ConflictError(_RUNNING_MESSAGE)
        deleted = False
        try:
            running = self._execution_history_repo.list_with_status(
                project_id=project_id, statuses=[ExecutionStatusModel.RUNNING]
            )
            if running:
                raise ConflictError(_RUNNING_MESSAGE)
            deleted = self._project_repo.delete_project_atomically(
                project_id, expected_owner_user_id=expected_owner_user_id
            )
            if not deleted:
                self._refuse_undeleted_project(project_id, expected_owner_user_id)
            self._membership_repo.delete_by_project(project_id)
            self._user_repo.clear_default_project(project_id)
        finally:
            if not deleted:
                self._execution_lock_repo.unlock(project_id, execution_id=holder)
            invalidate_project_cache(project_id)
            invalidate_membership_cache(project_id)
            invalidate_user_auth_cache()

    def _refuse_undeleted_project(
        self, project_id: str, expected_owner_user_id: str | None
    ) -> NoReturn:
        """Raise the reason ``delete_project_atomically`` left the project in place."""
        project = self._project_repo.find_by_id(project_id)
        if project is None:
            raise NotFoundError(f"Project '{project_id}' not found")
        if expected_owner_user_id is not None and project.owner_user_id != expected_owner_user_id:
            raise PermissionDeniedError("Only the project owner can delete the project")
        raise ConflictError(
            "An ownership transfer of this project is in progress. Try again shortly."
        )

    def delete_owned_project(self, project: ProjectRecord, requester: User) -> None:
        """Delete a project at its owner's request.

        Raises
        ------
        ValidationError
            If the project is the requester's default project; the owner chooses another
            default first, so deleting a project never leaves them without one by accident.
        ConflictError
            If a workflow or calibration of the project is running.

        """
        # The auth snapshot may be cached by another worker, so read the stored default.
        stored = self._user_repo.find_one({"user_id": requester.user_id})
        default_project_id = (
            stored.default_project_id if stored is not None else requester.default_project_id
        )
        if default_project_id == project.project_id:
            raise ValidationError(
                "This is your default project. Set another default project before deleting it."
            )
        logger.warning("Deleting project %s by user %s", project.project_id, requester.username)
        self.delete_project(project.project_id, expected_owner_user_id=requester.user_id)

    def list_members(self, project_id: str) -> list[ProjectMembershipRecord]:
        """List active members of a project.

        Parameters
        ----------
        project_id : str
            The project ID.

        Returns
        -------
        list[ProjectMembershipRecord]
            List of active memberships.

        """
        return self._membership_repo.find_by_project(project_id, status="active")

    def invite_member(
        self,
        project_id: str,
        username: str,
        role: ProjectRole,
        admin_username: str,
    ) -> ProjectMembershipRecord:
        """Invite a user to a project.

        Parameters
        ----------
        project_id : str
            The project ID.
        username : str
            The username to invite.
        role : ProjectRole
            The role to assign.
        admin_username : str
            The admin performing the invitation.

        Returns
        -------
        ProjectMembershipRecord
            The created or updated membership.

        Raises
        ------
        HTTPException
            404 if project or user not found.
            409 if user is already an active member.

        """
        project = self._project_repo.find_one({"project_id": project_id})
        if project is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Project '{project_id}' not found",
            )

        if role == ProjectRole.OWNER:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Use ownership transfer to assign the owner role",
            )

        target_user = self._user_repo.find_one({"username": username})
        if target_user is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"User '{username}' not found",
            )

        existing = self._membership_repo.find_for_user(
            project_id=project_id,
            username=username,
            user_id=target_user.user_id,
        )

        if existing is not None:
            if existing.status == "active":
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"User '{username}' is already a member",
                )
            existing.role = role
            existing.status = "active"
            existing.user_id = target_user.user_id
            existing.invited_by = admin_username
            existing.invited_by_user_id = self._user_id_for_username(admin_username)
            existing.system_info.update_time()
            self._membership_repo.save(existing)
            invalidate_membership_cache(project_id)
            return existing

        membership = self._membership_repo.create_membership(
            project_id=project_id,
            user_id=target_user.user_id,
            username=username,
            role=role,
            status="active",
            invited_by_user_id=self._user_id_for_username(admin_username),
            invited_by=admin_username,
        )

        logger.info(
            "Admin %s invited %s to project %s as %s", admin_username, username, project_id, role
        )
        return membership

    def update_member(
        self,
        project_id: str,
        username: str,
        role: ProjectRole,
    ) -> ProjectMembershipRecord:
        """Update a member's role.

        Parameters
        ----------
        project_id : str
            The project ID.
        username : str
            The member's username.
        role : ProjectRole
            The new role.

        Returns
        -------
        ProjectMembershipRecord
            The updated membership.

        Raises
        ------
        HTTPException
            404 if project or member not found.
            400 if trying to change the owner's role.

        """
        project = self._project_repo.find_one({"project_id": project_id})
        if project is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Project '{project_id}' not found",
            )

        target_user = self._user_repo.find_one({"username": username})
        if target_user is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"User '{username}' not found",
            )
        target_user_id = target_user.user_id

        if target_user_id and target_user_id == project.owner_user_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot change the owner's role",
            )

        if role == ProjectRole.OWNER:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Use ownership transfer to assign the owner role",
            )

        membership = self._membership_repo.find_for_user(
            project_id=project_id,
            username=username,
            user_id=target_user_id,
            status="active",
        )
        if membership is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Member '{username}' not found in project",
            )

        membership.role = role
        membership.system_info.update_time()
        try:
            # The membership is written only while it is still an active non-owner one, so a
            # transfer that made the member owner after the check above is never undone.
            updated = self._membership_repo.update_non_owner_role(
                project_id,
                target_user_id,
                role=role,
                updated_at=membership.system_info.updated_at,
            )
        finally:
            invalidate_membership_cache(project_id)
        if not updated:
            raise ConflictError(_MEMBER_CHANGED_MESSAGE.format(username=username))
        return membership

    def remove_member(
        self,
        project_id: str,
        username: str,
        admin_username: str,
    ) -> None:
        """Remove a member from a project.

        Parameters
        ----------
        project_id : str
            The project ID.
        username : str
            The member's username.
        admin_username : str
            The admin performing the removal.

        Raises
        ------
        HTTPException
            404 if project or member not found.
            400 if trying to remove the owner.

        """
        project = self._project_repo.find_one({"project_id": project_id})
        if project is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Project '{project_id}' not found",
            )

        target_user = self._user_repo.find_one({"username": username})
        if target_user is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"User '{username}' not found",
            )
        target_user_id = target_user.user_id

        if target_user_id and target_user_id == project.owner_user_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot remove the project owner",
            )

        membership = self._membership_repo.find_for_user(
            project_id=project_id,
            username=username,
            user_id=target_user_id,
            status="active",
        )
        if membership is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Member '{username}' not found in project",
            )

        try:
            revoked = self._membership_repo.revoke_non_owner(
                project_id, target_user_id, updated_at=now()
            )
        finally:
            invalidate_membership_cache(project_id)
        if not revoked:
            raise ConflictError(_MEMBER_CHANGED_MESSAGE.format(username=username))
        # A removed member's default must not keep pointing at a project they cannot read.
        self._user_repo.clear_default_project_for_user(target_user_id, project_id)
        invalidate_user_auth_cache(target_user_id)

        logger.info("Admin %s removed %s from project %s", admin_username, username, project_id)

    def invite_viewer(
        self, project_id: str, username: str, invited_by: str
    ) -> ProjectMembershipRecord:
        """Create/update a pending viewer membership invitation."""
        return self._ensure_membership(
            project_id=project_id,
            username=username,
            role=ProjectRole.VIEWER,
            status="pending",
            invited_by=invited_by,
        )

    def _ensure_membership(
        self,
        project_id: str,
        username: str,
        role: ProjectRole,
        status: str = "pending",
        invited_by: str | None = None,
    ) -> ProjectMembershipRecord:
        """Insert or update a membership entry."""
        user_id = self._user_id_for_username(username)
        if user_id is None or user_id == "":
            raise HTTPException(
                status_code=404,
                detail=f"User '{username}' not found",
            )
        membership = self._membership_repo.find_for_user(
            project_id=project_id,
            username=username,
            user_id=user_id,
        )
        invited_by_user_id = self._user_id_for_username(invited_by)
        if membership is not None:
            membership.user_id = user_id
            membership.role = role
            membership.status = status
            membership.invited_by_user_id = invited_by_user_id
            membership.invited_by = invited_by
            membership.system_info.update_time()
            self._membership_repo.save(membership)
            invalidate_membership_cache(project_id)
            return membership

        membership = ProjectMembershipRecord(
            project_id=project_id,
            user_id=user_id,
            username=username,
            role=role,
            status=status,
            invited_by_user_id=invited_by_user_id,
            invited_by=invited_by,
        )
        self._membership_repo.insert(membership)
        return membership
