"""Service for project and membership management."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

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
from qdash.api.schemas.project import MemberResponse, ProjectResponse
from qdash.datamodel.project import ProjectRole
from qdash.datamodel.user import SystemRole
from qdash.repository import (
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


class ProjectService:
    """Service for project lifecycle and membership operations."""

    def __init__(
        self,
        project_repo: MongoProjectRepository | None = None,
        membership_repo: MongoProjectMembershipRepository | None = None,
        user_repo: MongoUserRepository | None = None,
    ) -> None:
        """Initialize the service with repositories.

        Repositories default to new instances if not provided,
        for backward compatibility with ``ProjectService()`` usage.
        """
        self._project_repo = project_repo or MongoProjectRepository()
        self._membership_repo = membership_repo or MongoProjectMembershipRepository()
        self._user_repo = user_repo or MongoUserRepository()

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

    def _user_id_for_username(self, username: str | None) -> str | None:
        """Resolve a username to a user_id for relationship writes."""
        if username is None or username == "":
            return None
        user = self._user_repo.find_one({"username": username})
        return user.user_id if user is not None else None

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
        self._project_repo.insert(project)
        logger.debug("Created project %s for %s", project.project_id, owner_username)
        self._ensure_membership(
            project_id=project.project_id,
            username=owner_username,
            role=ProjectRole.OWNER,
            status="active",
        )
        return project

    @staticmethod
    def can_create_projects(user: User) -> bool:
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

        """
        if not self.can_create_projects(requester):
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
        if self._user_repo.set_default_project(
            requester.user_id, project.project_id, only_if_unset=True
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
        membership = self._membership_repo.get_active_membership(
            project_id, requester.username, requester.user_id
        )
        if membership is None and project.owner_user_id != requester.user_id:
            raise PermissionDeniedError(f"You do not have access to project '{project_id}'")
        if not self._user_repo.set_default_project(requester.user_id, project_id):
            raise NotFoundError(f"User '{requester.username}' not found")
        invalidate_user_auth_cache(requester.user_id)
        user = self._user_repo.find_one({"user_id": requester.user_id})
        if user is None:
            raise NotFoundError(f"User '{requester.username}' not found")
        return user

    def ensure_default_project(self, user: UserRecord) -> ProjectRecord:
        """Ensure the given user has a default project and return it.

        Parameters
        ----------
        user : UserRecord
            The user document.

        Returns
        -------
        ProjectRecord
            The user's default project.

        """
        if user.default_project_id is not None and user.default_project_id != "":
            existing = self._project_repo.find_by_id(user.default_project_id)
            if existing is not None:
                self._ensure_membership(
                    project_id=existing.project_id,
                    username=user.username,
                    role=ProjectRole.OWNER,
                    status="active",
                )
                return existing
            logger.warning(
                "Default project %s missing for user %s, creating a new one",
                user.default_project_id,
                user.username,
            )

        project_name = f"{user.username}'s project"
        new_project = self.create_project(owner_username=user.username, name=project_name)
        self.set_user_default_project(user, new_project.project_id)
        return new_project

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
        return [(project, roles[project.project_id]) for project in projects]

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

        """
        if data.get("name") is not None:
            project.name = data["name"].strip()
        if data.get("description") is not None:
            project.description = data["description"]
        if data.get("tags") is not None:
            project.tags = data["tags"]
        if data.get("default_role") is not None:
            project.default_role = data["default_role"]

        project.system_info.update_time()
        self._project_repo.save(project)
        invalidate_project_cache(project.project_id)
        return project

    def delete_project(self, project_id: str, project: ProjectRecord) -> None:
        """Delete a project and its memberships.

        Users whose default project it was are left without a default, so their requests
        no longer resolve to a project that does not exist.

        Parameters
        ----------
        project_id : str
            The project ID.
        project : ProjectRecord
            The project document to delete.

        """
        self._membership_repo.delete_by_project(project_id)
        self._user_repo.clear_default_project(project_id)
        self._project_repo.delete(project)
        invalidate_project_cache(project_id)
        invalidate_membership_cache(project_id)
        invalidate_user_auth_cache()

    def delete_owned_project(self, project: ProjectRecord, requester: User) -> None:
        """Delete a project at its owner's request.

        Raises
        ------
        ValidationError
            If the project is the requester's default project; the owner chooses another
            default first, so deleting a project never leaves them without one by accident.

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
        self.delete_project(project.project_id, project)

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
        )
        if membership is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Member '{username}' not found in project",
            )

        membership.role = role
        membership.system_info.update_time()
        self._membership_repo.save(membership)
        invalidate_membership_cache(project_id)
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

        membership.status = "revoked"
        membership.system_info.update_time()
        self._membership_repo.save(membership)
        invalidate_membership_cache(project_id)

        logger.info("Admin %s removed %s from project %s", admin_username, username, project_id)

    def transfer_ownership(
        self,
        project_id: str,
        new_owner_username: str,
        admin_username: str,
    ) -> ProjectRecord:
        """Transfer project ownership to another user.

        Parameters
        ----------
        project_id : str
            The project ID.
        new_owner_username : str
            The new owner's username.
        admin_username : str
            The admin performing the transfer.

        Returns
        -------
        ProjectRecord
            The updated project.

        Raises
        ------
        HTTPException
            404 if project or user not found.
            400 if new owner is already the owner.
        ConflictError
            If the new owner already owns a project with the same name; memberships are
            left unchanged.

        """
        project = self._project_repo.find_one({"project_id": project_id})
        if project is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Project '{project_id}' not found",
            )

        target_user = self._user_repo.find_one({"username": new_owner_username})
        if target_user is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"User '{new_owner_username}' not found",
            )

        if target_user.user_id == project.owner_user_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="User is already the owner",
            )

        # Project names are unique per owner; refuse before any membership changes.
        if self._new_owner_has_project_named(target_user.user_id, new_owner_username, project):
            raise ConflictError(
                f"User '{new_owner_username}' already owns a project named '{project.name}'"
            )

        old_owner_membership = self._membership_repo.find_one(
            {"project_id": project_id, "user_id": project.owner_user_id}
        )
        new_owner_membership = self._membership_repo.find_for_user(
            project_id=project_id,
            username=new_owner_username,
            user_id=target_user.user_id,
        )
        # Snapshots restore the roles if the project write fails after the membership writes.
        old_owner_snapshot = (
            old_owner_membership.model_copy(deep=True) if old_owner_membership else None
        )
        new_owner_snapshot = (
            new_owner_membership.model_copy(deep=True) if new_owner_membership else None
        )
        created_membership: ProjectMembershipRecord | None = None

        try:
            # Keep the previous owner as an editor after transferring administration.
            if old_owner_membership is not None:
                old_owner_membership.role = ProjectRole.EDITOR
                old_owner_membership.system_info.update_time()
                self._membership_repo.save(old_owner_membership)

            if new_owner_membership is not None:
                new_owner_membership.role = ProjectRole.OWNER
                new_owner_membership.status = "active"
                new_owner_membership.user_id = target_user.user_id
                new_owner_membership.system_info.update_time()
                self._membership_repo.save(new_owner_membership)
            else:
                created_membership = self._membership_repo.create_membership(
                    project_id=project_id,
                    user_id=target_user.user_id,
                    username=new_owner_username,
                    role=ProjectRole.OWNER,
                    status="active",
                    invited_by_user_id=self._user_id_for_username(admin_username),
                    invited_by=admin_username,
                )

            project.owner_user_id = target_user.user_id
            project.owner_username = new_owner_username
            project.system_info.update_time()
            self._project_repo.save(project)
        except DuplicateProjectNameError as err:
            self._restore_memberships(old_owner_snapshot, new_owner_snapshot, created_membership)
            raise ConflictError(
                f"User '{new_owner_username}' already owns a project named '{project.name}'"
            ) from err
        except Exception:
            self._restore_memberships(old_owner_snapshot, new_owner_snapshot, created_membership)
            raise
        finally:
            invalidate_membership_cache(project_id)
            invalidate_project_cache(project_id)

        logger.warning(
            "Admin %s transferred project %s ownership to %s",
            admin_username,
            project_id,
            new_owner_username,
        )

        return project

    def _new_owner_has_project_named(
        self, user_id: str, username: str, project: ProjectRecord
    ) -> bool:
        """Return whether the user already owns another project with ``project``'s name."""
        clash = self._project_repo.find_one(
            {
                "$or": [{"owner_user_id": user_id}, {"owner_username": username}],
                "name": project.name,
                "project_id": {"$ne": project.project_id},
            }
        )
        return clash is not None

    def _restore_memberships(
        self,
        old_owner_snapshot: ProjectMembershipRecord | None,
        new_owner_snapshot: ProjectMembershipRecord | None,
        created_membership: ProjectMembershipRecord | None,
    ) -> None:
        """Undo the membership writes of a transfer whose project write failed."""
        for snapshot in (old_owner_snapshot, new_owner_snapshot):
            if snapshot is not None:
                self._membership_repo.save(snapshot)
        if created_membership is not None:
            self._membership_repo.delete(created_membership)

    def transfer_ownership_as(
        self, requester: User, project_id: str, new_owner_username: str
    ) -> ProjectRecord:
        """Transfer ownership at the request of the project owner or a system administrator.

        Raises
        ------
        NotFoundError
            If the project or the named user does not exist.
        PermissionDeniedError
            If the requester is neither the project owner nor a system administrator.
        ValidationError
            If an owner names a user who is not an active member of the project.

        """
        project = self._project_repo.find_by_id(project_id)
        if project is None:
            raise NotFoundError(f"Project '{project_id}' not found")
        if requester.system_role != SystemRole.ADMIN:
            membership = self._membership_repo.get_active_membership(
                project_id, requester.username, requester.user_id
            )
            is_owner = (
                membership.role == ProjectRole.OWNER
                if membership is not None
                else project.owner_user_id == requester.user_id
            )
            if not is_owner:
                raise PermissionDeniedError(
                    "Only the project owner or a system administrator can transfer ownership"
                )
            # An owner hands the project only to someone already in it; administrators may
            # assign any user, as they provision projects.
            target_user_id = self._user_id_for_username(new_owner_username)
            if target_user_id is None:
                # Match the administrator path, so a typo is told apart from a non-member.
                raise NotFoundError(f"User '{new_owner_username}' not found")
            target_membership = self._membership_repo.get_active_membership(
                project_id, new_owner_username, target_user_id
            )
            if target_membership is None:
                raise ValidationError(
                    f"User '{new_owner_username}' must be an active member of the project"
                )
        return self.transfer_ownership(
            project_id=project_id,
            new_owner_username=new_owner_username,
            admin_username=requester.username,
        )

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
