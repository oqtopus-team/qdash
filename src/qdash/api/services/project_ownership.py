"""Ownership transfer of a project, mixed into ``ProjectService``."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING
from uuid import uuid4

from fastapi import HTTPException, status

from qdash.api.lib.auth_cache import invalidate_membership_cache, invalidate_project_cache
from qdash.api.lib.errors import (
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from qdash.api.lib.project import effective_project_role
from qdash.common.utils.datetime import now
from qdash.datamodel.project import ProjectRole
from qdash.datamodel.user import SystemRole
from qdash.repository.project import DuplicateProjectNameError

if TYPE_CHECKING:
    from qdash.api.schemas.auth import User
    from qdash.repository import (
        MongoProjectMembershipRepository,
        MongoProjectRepository,
        MongoUserRepository,
    )
    from qdash.repository.project import ProjectRecord
    from qdash.repository.project_membership import ProjectMembershipRecord

logger = logging.getLogger(__name__)


@dataclass
class _TransferUndo:
    """What a transfer wrote, so that a failure puts back exactly that.

    ``written`` holds each membership as it was read, before the transfer changed it.
    """

    project_id: str
    epoch: int
    new_owner_user_id: str
    old_owner_user_id: str
    old_owner_username: str
    written: list[ProjectMembershipRecord] = field(default_factory=list)
    created: list[ProjectMembershipRecord] = field(default_factory=list)


class ProjectOwnershipMixin:
    """Transfer a project to a new owner, one transfer per project at a time."""

    _project_repo: MongoProjectRepository
    _membership_repo: MongoProjectMembershipRepository
    _user_repo: MongoUserRepository

    def _user_id_for_username(self, username: str | None) -> str | None:
        """Resolve a username to a user_id for relationship writes."""
        if username is None or username == "":
            return None
        user = self._user_repo.find_one({"username": username})
        return user.user_id if user is not None else None

    def transfer_ownership(
        self,
        project_id: str,
        new_owner_username: str,
        admin_username: str,
        expected_owner_user_id: str | None = None,
    ) -> ProjectRecord:
        """Transfer project ownership to another user.

        Transfers of one project run one at a time: another one still in progress is
        refused with ``ConflictError``. If a membership read or write fails after the owner
        changed, the memberships and the owner are restored and that error is raised.

        Parameters
        ----------
        project_id : str
            The project ID.
        new_owner_username : str
            The new owner's username.
        admin_username : str
            The admin performing the transfer.
        expected_owner_user_id : str | None
            When set, the owner the requester was authorized as; the transfer is refused
            if the project has another owner once the lock is held.

        Returns
        -------
        ProjectRecord
            The updated project.

        Raises
        ------
        HTTPException
            404 if project or user not found.
            400 if new owner is already the owner.
        ValidationError
            If the new owner's account is disabled.
        PermissionDeniedError
            If ``expected_owner_user_id`` no longer owns the project.
        ConflictError
            If another transfer of the project is in progress or changed the owner first, or
            the new owner already owns a project with the same name; memberships are left
            unchanged.

        """
        # A chained transfer (owner to A, then A to B) could otherwise write its memberships
        # while the first one still writes its own, leaving two owners.
        token = uuid4().hex
        if not self._project_repo.acquire_transfer_lock(project_id, token):
            if self._project_repo.find_by_id(project_id) is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Project '{project_id}' not found",
                )
            raise ConflictError(
                "Another ownership transfer of this project is in progress. Try again shortly."
            )
        try:
            return self._transfer_ownership_locked(
                project_id, new_owner_username, admin_username, token, expected_owner_user_id
            )
        finally:
            self._release_transfer_lock(project_id, token)

    def _release_transfer_lock(self, project_id: str, token: str) -> None:
        """Release the transfer lock; a failure is logged, as the lock expires on its own."""
        try:
            self._project_repo.release_transfer_lock(project_id, token)
        except Exception:
            logger.exception("Could not release the transfer lock of project %s", project_id)

    def _transfer_ownership_locked(
        self,
        project_id: str,
        new_owner_username: str,
        admin_username: str,
        token: str,
        expected_owner_user_id: str | None,
    ) -> ProjectRecord:
        """Transfer ownership while ``token`` holds the project's transfer lock.

        Each write is fenced by the lock: a transfer whose lock expired, so that another one
        may have run meanwhile, is refused with ``ConflictError`` before it writes.
        """
        project = self._project_repo.find_one({"project_id": project_id})
        if project is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Project '{project_id}' not found",
            )
        # An owner's request was authorized before the lock: a transfer that completed
        # meanwhile made someone else the owner, whom the request may not overrule.
        if expected_owner_user_id is not None and project.owner_user_id != expected_owner_user_id:
            raise PermissionDeniedError(
                "Only the project owner or a system administrator can transfer ownership"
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

        if target_user.disabled:
            raise ValidationError(f"User '{new_owner_username}' is disabled")

        # Project names are unique per owner; refuse before any membership changes.
        if self._new_owner_has_project_named(target_user.user_id, new_owner_username, project):
            raise ConflictError(
                f"User '{new_owner_username}' already owns a project named '{project.name}'"
            )

        old_owner_user_id = project.owner_user_id
        old_owner_username = project.owner_username
        updated_at = now()
        # The owner is compared and replaced in one write before any membership changes: of
        # two concurrent transfers only one finds the owner it read, and the other leaves
        # every membership as it was. The write hands out this transfer's epoch.
        try:
            epoch = self._project_repo.replace_owner(
                project_id,
                expected_owner_user_id=old_owner_user_id,
                new_owner_user_id=target_user.user_id,
                new_owner_username=new_owner_username,
                lock_token=token,
                updated_at=updated_at,
            )
        except DuplicateProjectNameError as err:
            raise ConflictError(
                f"User '{new_owner_username}' already owns a project named '{project.name}'"
            ) from err
        finally:
            invalidate_project_cache(project_id)
        if epoch is None:
            raise ConflictError(
                "The project's owner changed during the transfer. Reload and try again."
            )
        project.owner_user_id = target_user.user_id
        project.owner_username = new_owner_username
        project.system_info.updated_at = updated_at

        undo = _TransferUndo(
            project_id=project_id,
            epoch=epoch,
            new_owner_user_id=target_user.user_id,
            old_owner_user_id=old_owner_user_id,
            old_owner_username=old_owner_username,
        )
        try:
            completed = self._write_transfer_memberships(
                undo, target_user.user_id, new_owner_username, admin_username, token
            )
        except Exception:
            self._undo_transfer(undo)
            raise
        finally:
            invalidate_membership_cache(project_id)
            invalidate_project_cache(project_id)
        if not completed:
            # A later transfer took over: undo only what this one wrote and it left alone.
            self._undo_transfer(undo)
            invalidate_membership_cache(project_id)
            invalidate_project_cache(project_id)
            raise ConflictError(
                "Another ownership transfer changed the project meanwhile. Reload and try again."
            )

        logger.warning(
            "Admin %s transferred project %s ownership to %s",
            admin_username,
            project_id,
            new_owner_username,
        )

        return project

    def _write_transfer_memberships(
        self,
        undo: _TransferUndo,
        new_owner_user_id: str,
        new_owner_username: str,
        admin_username: str,
        token: str,
    ) -> bool:
        """Demote the other owners and promote the new one, fenced by the transfer's epoch.

        Each write lands only while no later transfer wrote the membership, and is recorded
        in ``undo``. Returns False, after writing nothing more, once the lock has expired or
        a later transfer overtook a membership.
        """
        project_id, epoch = undo.project_id, undo.epoch
        old_owner_membership = self._membership_repo.find_one(
            {"project_id": project_id, "user_id": undo.old_owner_user_id}
        )
        new_owner_membership = self._membership_repo.find_for_user(
            project_id=project_id, username=new_owner_username, user_id=new_owner_user_id
        )
        # Every other owner membership is demoted too, so the project keeps a single owner
        # even after a transfer that was overtaken left one behind.
        demoted = [
            membership
            for membership in self._membership_repo.find_by_project(project_id, "active")
            if membership.role == ProjectRole.OWNER
            and membership.user_id not in (new_owner_user_id, undo.old_owner_user_id)
        ]
        if old_owner_membership is not None:
            demoted.insert(0, old_owner_membership)
        if not self._project_repo.has_transfer_lock(project_id, token):
            return False

        invited_by_user_id = self._user_id_for_username(admin_username)
        if old_owner_membership is None:
            # An owner without a membership row still stays in the project, as an editor.
            kept = self._membership_repo.create_membership_with_epoch(
                project_id,
                user_id=undo.old_owner_user_id,
                username=undo.old_owner_username,
                role=ProjectRole.EDITOR,
                invited_by_user_id=invited_by_user_id,
                invited_by=admin_username,
                epoch=epoch,
            )
            if kept is None:
                return False
            undo.created.append(kept)

        # The previous owner stays as an editor after handing over administration.
        changes = [(membership, ProjectRole.EDITOR, membership.status) for membership in demoted]
        if new_owner_membership is not None:
            changes.append((new_owner_membership, ProjectRole.OWNER, "active"))
        for membership, role, member_status in changes:
            if membership.id is None:
                continue
            written = self._membership_repo.update_role_with_epoch(
                membership.id,
                role=role,
                status=member_status,
                user_id=new_owner_user_id if role == ProjectRole.OWNER else membership.user_id,
                updated_at=now(),
                epoch=epoch,
            )
            if not written:
                return False
            undo.written.append(membership)
        if new_owner_membership is None:
            created = self._membership_repo.create_membership_with_epoch(
                project_id,
                user_id=new_owner_user_id,
                username=new_owner_username,
                role=ProjectRole.OWNER,
                invited_by_user_id=invited_by_user_id,
                invited_by=admin_username,
                epoch=epoch,
            )
            if created is None:
                return False
            undo.created.append(created)
            # The membership did not exist to carry a later transfer's epoch, so the lock
            # tells whether one overtook this transfer before the insert.
            if not self._project_repo.has_transfer_lock(project_id, token):
                return False
        return True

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

    def _undo_transfer(self, undo: _TransferUndo) -> None:
        """Give the project back to its previous owner after a failed transfer.

        The owner is restored first, and only while the transfer's epoch is still the
        project's: once a later transfer took over, the memberships it relies on stay as
        they are. Each membership write is conditional on the epoch too, so nothing a later
        transfer wrote is touched. A failure is logged, never raised, so the caller reports
        why the transfer failed rather than why its undo did.
        """
        repo, epoch = self._membership_repo, undo.epoch
        try:
            for created in undo.created:
                if created.id is not None:
                    repo.delete_if_epoch(created.id, epoch)
            restored = self._project_repo.restore_owner_if_epoch(
                undo.project_id,
                epoch=epoch,
                expected_owner_user_id=undo.new_owner_user_id,
                owner_user_id=undo.old_owner_user_id,
                owner_username=undo.old_owner_username,
                updated_at=now(),
            )
        except Exception:
            logger.exception(
                "Could not restore the owner of project %s after a failed transfer",
                undo.project_id,
            )
            return
        if not restored:
            logger.warning("Owner of project %s left as a later transfer set it", undo.project_id)
            return
        try:
            self._restore_memberships(undo)
        except Exception:
            logger.exception(
                "Could not restore the memberships of project %s after a failed transfer",
                undo.project_id,
            )

    def _restore_memberships(self, undo: _TransferUndo) -> None:
        """Put back the memberships ``undo`` records, with the restored owner as OWNER.

        The previous owner's membership becomes an active OWNER one rather than the role
        read before, and is matched by user rather than by that read: an earlier transfer
        interrupted midway may have left the owner it set without the role, and this
        transfer may have failed before reading the membership at all.
        """
        repo, epoch = self._membership_repo, undo.epoch
        for membership in undo.written:
            if membership.id is None or membership.user_id == undo.old_owner_user_id:
                continue
            repo.restore_role_with_epoch(
                membership.id,
                role=membership.role,
                status=membership.status,
                user_id=membership.user_id,
                updated_at=membership.system_info.updated_at,
                epoch=epoch,
            )
        ensured = repo.ensure_owner_role_with_epoch(
            undo.project_id, undo.old_owner_user_id, updated_at=now(), epoch=epoch
        )
        if not ensured:
            # The owner may have had no membership; one a later transfer wrote is kept, as
            # the unique membership index refuses the insert.
            repo.create_membership_with_epoch(
                undo.project_id,
                user_id=undo.old_owner_user_id,
                username=undo.old_owner_username,
                role=ProjectRole.OWNER,
                invited_by_user_id=None,
                invited_by=None,
                epoch=epoch,
            )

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
            # As for every project permission, an owner membership left behind by an
            # interrupted transfer does not make its holder the owner.
            role = effective_project_role(
                project, requester.user_id, membership.role if membership is not None else None
            )
            if role != ProjectRole.OWNER:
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
        is_admin = requester.system_role == SystemRole.ADMIN
        return self.transfer_ownership(
            project_id=project_id,
            new_owner_username=new_owner_username,
            admin_username=requester.username,
            expected_owner_user_id=None if is_admin else requester.user_id,
        )

    def member_role(self, project: ProjectRecord, user: User) -> ProjectRole | None:
        """Return ``user``'s role in the project as permission checks give it, or None."""
        membership = self._membership_repo.get_active_membership(
            project.project_id, user.username, user.user_id
        )
        return effective_project_role(
            project, user.user_id, membership.role if membership is not None else None
        )
