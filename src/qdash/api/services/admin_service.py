"""Admin service for user and project management."""

from __future__ import annotations

import csv
import logging
import secrets
from io import StringIO
from typing import TYPE_CHECKING

from fastapi import HTTPException, status

from qdash.api.lib.auth import get_password_hash
from qdash.api.lib.auth_cache import (
    invalidate_membership_cache,
    invalidate_user_auth_cache,
)
from qdash.api.lib.errors import ConflictError, NotFoundError, PermissionDeniedError
from qdash.api.schemas.admin import (
    BulkUserImportResponse,
    BulkUserImportResult,
    MemberItem,
    MemberListResponse,
    ProjectListItem,
    ProjectListResponse,
    UserDetailResponse,
    UserListItem,
    UserListResponse,
)
from qdash.api.schemas.success import SuccessResponse
from qdash.api.services.auth_service import generate_temporary_password
from qdash.api.services.project_service import ProjectService
from qdash.common.utils.datetime import now
from qdash.datamodel.project import ProjectRole
from qdash.datamodel.system_info import SystemInfoModel
from qdash.datamodel.user import (
    USERNAME_PATTERN_DESCRIPTION,
    SystemRole,
    generate_user_id,
    is_valid_username,
)
from qdash.repository.project import MongoProjectRepository
from qdash.repository.project_membership import (
    MongoProjectMembershipRepository,
    ProjectMembershipRecord,
)
from qdash.repository.user import MongoUserRepository, UserRecord

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash.repository.user import UserProfileRow


MAX_BULK_IMPORT_ROWS = 500
REQUIRED_BULK_IMPORT_COLUMNS = {"username"}
SUPPORTED_BULK_IMPORT_COLUMNS = {
    "username",
    "display_name",
    "organization",
    "system_role",
}


class AdminService:
    """Service for admin user and project management operations."""

    def __init__(
        self,
        user_repo: MongoUserRepository | None = None,
        project_repo: MongoProjectRepository | None = None,
        membership_repo: MongoProjectMembershipRepository | None = None,
        project_service: ProjectService | None = None,
    ) -> None:
        self._user_repo = user_repo or MongoUserRepository()
        self._project_repo = project_repo or MongoProjectRepository()
        self._membership_repo = membership_repo or MongoProjectMembershipRepository()
        self._project_service = project_service or ProjectService(
            project_repo=self._project_repo,
            membership_repo=self._membership_repo,
            user_repo=self._user_repo,
        )

    @staticmethod
    def _user_to_detail(user: UserRecord) -> UserDetailResponse:
        """Convert a UserRecord to UserDetailResponse."""
        return UserDetailResponse(
            user_id=user.user_id,
            username=user.username,
            display_name=user.display_name,
            organization=user.organization,
            avatar_key=user.avatar_key,
            disabled=user.disabled,
            system_role=user.system_role,
            can_create_projects=user.can_create_projects,
            default_project_id=user.default_project_id,
            must_change_password=user.must_change_password,
            created_at=user.system_info.created_at if user.system_info else None,
            updated_at=user.system_info.updated_at if user.system_info else None,
        )

    # --- User Management ---

    @staticmethod
    def _parse_system_role(value: str | None) -> SystemRole:
        """Parse system role from CSV."""
        if value is None or value.strip() == "":
            return SystemRole.USER
        try:
            return SystemRole(value.strip().lower())
        except ValueError as exc:
            raise ValueError(f"Invalid system_role '{value}'") from exc

    @staticmethod
    def _bulk_result(
        row_number: int,
        row: Mapping[str, str],
        status_value: str,
        message: str | None = None,
        initial_password: str | None = None,
        system_role: SystemRole = SystemRole.USER,
    ) -> BulkUserImportResult:
        """Build a result row for bulk import."""
        return BulkUserImportResult(
            row_number=row_number,
            username=(row.get("username") or "").strip(),
            display_name=(row.get("display_name") or "").strip() or None,
            organization=(row.get("organization") or "").strip() or None,
            system_role=system_role,
            initial_password=initial_password,
            status=status_value,
            message=message,
        )

    def bulk_import_users(self, csv_content: str) -> BulkUserImportResponse:
        """Create users from CSV and return generated temporary passwords."""
        stream = StringIO(csv_content)
        reader = csv.DictReader(stream)
        if reader.fieldnames is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="CSV header is required",
            )

        fieldnames = {field.strip() for field in reader.fieldnames if field}
        missing = REQUIRED_BULK_IMPORT_COLUMNS - fieldnames
        if missing:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Missing required columns: {', '.join(sorted(missing))}",
            )

        unsupported = fieldnames - SUPPORTED_BULK_IMPORT_COLUMNS
        if unsupported:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Unsupported columns: {', '.join(sorted(unsupported))}",
            )

        results: list[BulkUserImportResult] = []

        for index, raw_row in enumerate(reader, start=2):
            if len(results) >= MAX_BULK_IMPORT_ROWS:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"CSV row limit exceeded: maximum {MAX_BULK_IMPORT_ROWS}",
                )

            row = {key.strip(): (value or "").strip() for key, value in raw_row.items() if key}
            username = row.get("username", "")
            if not username:
                results.append(self._bulk_result(index, row, "failed", "username is required"))
                continue
            if not is_valid_username(username):
                results.append(
                    self._bulk_result(index, row, "failed", USERNAME_PATTERN_DESCRIPTION)
                )
                continue

            try:
                system_role = self._parse_system_role(row.get("system_role"))

                existing_user = self._user_repo.find_by_username(username)
                if existing_user:
                    results.append(
                        self._bulk_result(
                            index,
                            row,
                            "skipped",
                            "user already exists",
                            system_role=existing_user.system_role,
                        )
                    )
                    continue

                initial_password = generate_temporary_password()
                user = UserRecord(
                    user_id=generate_user_id(),
                    username=username,
                    display_name=row.get("display_name") or None,
                    organization=row.get("organization") or None,
                    hashed_password=get_password_hash(initial_password),
                    access_token=secrets.token_urlsafe(32),
                    disabled=False,
                    system_role=system_role,
                    must_change_password=True,
                    system_info=SystemInfoModel(),
                )
                self._user_repo.insert(user)

                results.append(
                    self._bulk_result(
                        index,
                        row,
                        "created",
                        initial_password=initial_password,
                        system_role=system_role,
                    )
                )
            except Exception as exc:
                logger.warning("Failed to import user from row %s: %s", index, exc)
                results.append(self._bulk_result(index, row, "failed", str(exc)))

        created = sum(1 for result in results if result.status == "created")
        skipped = sum(1 for result in results if result.status == "skipped")
        failed = sum(1 for result in results if result.status == "failed")

        return BulkUserImportResponse(
            results=results,
            created=created,
            skipped=skipped,
            failed=failed,
            total=len(results),
        )

    def list_users(self, skip: int = 0, limit: int = 100) -> UserListResponse:
        """List all users with project mapping."""
        total = self._user_repo.count()
        users = self._user_repo.list_page(skip=skip, limit=limit)

        usernames = [u.username for u in users]
        projects = self._project_repo.find({"owner_username": {"$in": usernames}})
        owner_project_map = {p.owner_username: p.project_id for p in projects}

        user_list = []
        for u in users:
            project_id = u.default_project_id or owner_project_map.get(u.username)
            user_list.append(
                UserListItem(
                    user_id=u.user_id,
                    username=u.username,
                    display_name=u.display_name,
                    organization=u.organization,
                    avatar_key=u.avatar_key,
                    disabled=u.disabled,
                    system_role=u.system_role,
                    can_create_projects=u.can_create_projects,
                    default_project_id=project_id,
                    must_change_password=u.must_change_password,
                )
            )

        return UserListResponse(users=user_list, total=total)

    def get_user_details(self, username: str) -> UserDetailResponse:
        """Get detailed information about a user."""
        user = self._user_repo.find_by_username(username)
        if not user:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"User '{username}' not found",
            )
        return self._user_to_detail(user)

    def update_user(
        self,
        username: str,
        admin_username: str,
        display_name: str | None = None,
        organization: str | None = None,
        avatar_key: str | None = None,
        disabled: bool | None = None,
        system_role: SystemRole | None = None,
        can_create_projects: bool | None = None,
    ) -> UserDetailResponse:
        """Update user settings with validation."""
        user = self._user_repo.find_by_username(username)
        if not user:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"User '{username}' not found",
            )

        # Prevent demoting the last admin
        if (
            system_role is not None
            and system_role != user.system_role
            and user.system_role == SystemRole.ADMIN
        ):
            admin_count = self._user_repo.count_with_role(SystemRole.ADMIN)
            if admin_count <= 1:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Cannot demote the last admin user",
                )

        # Prevent admin from changing their own role
        if (
            system_role is not None
            and username == admin_username
            and system_role != user.system_role
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot change your own system role",
            )

        if display_name is not None:
            user.display_name = display_name
        if organization is not None:
            user.organization = organization
        if avatar_key is not None:
            user.avatar_key = avatar_key.strip() or None
        if disabled is not None:
            user.disabled = disabled
        if system_role is not None:
            user.system_role = system_role
        if can_create_projects is not None:
            user.can_create_projects = can_create_projects

        if user.system_info:
            user.system_info.updated_at = now()

        self._user_repo.save(user)
        invalidate_user_auth_cache(user.user_id)
        return self._user_to_detail(user)

    def delete_user(self, username: str, admin_username: str) -> SuccessResponse:
        """Delete a user with safety checks."""
        if username == admin_username:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot delete your own account",
            )

        user = self._user_repo.find_by_username(username)
        if not user:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"User '{username}' not found",
            )

        if user.system_role == SystemRole.ADMIN:
            admin_count = self._user_repo.count_with_role(SystemRole.ADMIN)
            if admin_count <= 1:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Cannot delete the last admin user",
                )

        owned_projects = self._project_repo.find(
            {
                "$or": [
                    {"owner_user_id": user.user_id},
                    {"owner_username": username},
                ]
            }
        )
        for project in owned_projects:
            # Deleted as an owner's deletion is: under the execution lock, and only while the
            # owner read above still owns it. A project transferred or deleted meanwhile is
            # no longer the user's and is left alone; a running execution or a transfer in
            # progress of a project the user still owns refuses the user's deletion (409).
            try:
                self._project_service.delete_project(
                    project.project_id, expected_owner_user_id=project.owner_user_id
                )
            except (PermissionDeniedError, NotFoundError):
                self._log_project_left(project.project_id, username)
            except ConflictError:
                # The lock is taken before ownership is checked, so a deleted project's kept
                # lock or a new owner's run also answers 409; only the user's own project
                # refuses the deletion.
                current = self._project_repo.find_by_id(project.project_id)
                if current is not None and current.owner_user_id == project.owner_user_id:
                    raise
                self._log_project_left(project.project_id, username)

        self._membership_repo.delete_for_user(user_id=user.user_id, username=username)
        self._user_repo.delete(user)
        invalidate_user_auth_cache()
        invalidate_membership_cache(user_id=user.user_id)
        return SuccessResponse(message=f"User '{username}' deleted successfully")

    @staticmethod
    def _log_project_left(project_id: str, username: str) -> None:
        logger.info("Project %s left in place: it no longer belongs to %s", project_id, username)

    # --- Project Management ---

    def list_projects(self, skip: int = 0, limit: int = 100) -> ProjectListResponse:
        """List all projects with active member counts."""
        total = self._project_repo.count()
        projects = self._project_repo.list_page(skip=skip, limit=limit)

        member_counts = self._membership_repo.count_active_by_project(
            [p.project_id for p in projects]
        )
        project_list = []
        for p in projects:
            member_count = member_counts.get(p.project_id, 0)
            project_list.append(
                ProjectListItem(
                    project_id=p.project_id,
                    name=p.name,
                    owner_user_id=p.owner_user_id,
                    owner_username=p.owner_username,
                    description=p.description,
                    member_count=member_count,
                    created_at=p.system_info.created_at if p.system_info else None,
                )
            )

        return ProjectListResponse(projects=project_list, total=total)

    def delete_project(self, project_id: str, admin_username: str) -> SuccessResponse:
        """Delete a project with cascade cleanup.

        Raises
        ------
        ConflictError
            If a workflow or calibration of the project is running, or an ownership
            transfer of it is in progress.

        """
        project = self._project_repo.find_by_id(project_id)
        if not project:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Project '{project_id}' not found",
            )

        admin_user_id = self._user_repo.user_id_for_username(admin_username)
        if (
            admin_user_id is not None
            and admin_user_id != ""
            and project.owner_user_id == admin_user_id
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot delete your own project",
            )

        self._project_service.delete_project(project_id)

        logger.info("Deleted project %s (%s)", project_id, project.name)
        return SuccessResponse(message=f"Project '{project.name}' deleted successfully")

    # --- Member Management ---

    def list_project_members(self, project_id: str) -> MemberListResponse:
        """List active members of a project."""
        project = self._project_repo.find_by_id(project_id)
        if not project:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Project '{project_id}' not found",
            )

        memberships = self._membership_repo.find_by_project(project_id, status="active")

        profiles = self._user_repo.find_profiles([m.username for m in memberships])
        members = []
        for m in memberships:
            user: UserProfileRow = profiles.get(m.username, {})
            members.append(
                MemberItem(
                    user_id=m.user_id,
                    username=m.username,
                    display_name=user.get("display_name"),
                    organization=user.get("organization"),
                    avatar_key=user.get("avatar_key"),
                    role=m.role,
                    status=m.status,
                )
            )

        return MemberListResponse(members=members, total=len(members))

    def add_project_member(
        self, project_id: str, username: str, role: ProjectRole, admin_username: str
    ) -> MemberItem:
        """Add a member to a project."""
        project = self._project_repo.find_by_id(project_id)
        if not project:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Project '{project_id}' not found",
            )

        user = self._user_repo.find_by_username(username)
        if not user:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"User '{username}' not found",
            )

        # The project names its owner; only a transfer changes it, never a membership.
        if role == ProjectRole.OWNER:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Use ownership transfer to assign the owner role",
            )

        existing = self._membership_repo.find_for_user(
            project_id=project_id,
            username=username,
            user_id=user.user_id,
        )

        if existing is not None:
            if existing.status == "active":
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"User '{username}' is already a member",
                )
            existing.role = role
            existing.status = "active"
            existing.user_id = user.user_id
            existing.invited_by = admin_username
            existing.invited_by_user_id = self._user_repo.user_id_for_username(admin_username)
            existing.system_info.update_time()
            self._membership_repo.save(existing)
            invalidate_membership_cache(project_id)
            logger.info("Reactivated %s in project %s as %s", username, project_id, role.value)
            return MemberItem(
                user_id=existing.user_id,
                username=existing.username,
                display_name=user.display_name,
                organization=user.organization,
                avatar_key=user.avatar_key,
                role=existing.role,
                status=existing.status,
            )

        membership = ProjectMembershipRecord(
            project_id=project_id,
            user_id=user.user_id,
            username=username,
            role=role,
            status="active",
            invited_by_user_id=self._user_repo.user_id_for_username(admin_username),
            invited_by=admin_username,
            system_info=SystemInfoModel(),
        )
        self._membership_repo.insert(membership)

        logger.info("Added %s to project %s as %s", username, project_id, role.value)
        return MemberItem(
            user_id=membership.user_id,
            username=membership.username,
            display_name=user.display_name,
            organization=user.organization,
            avatar_key=user.avatar_key,
            role=membership.role,
            status=membership.status,
        )

    def remove_project_member(self, project_id: str, username: str) -> SuccessResponse:
        """Remove a member from a project."""
        project = self._project_repo.find_by_id(project_id)
        if not project:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Project '{project_id}' not found",
            )

        user = self._user_repo.find_by_username(username)
        if not user:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"User '{username}' not found",
            )

        if user.user_id == project.owner_user_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot remove the project owner",
            )

        membership = self._membership_repo.find_for_user(
            project_id=project_id,
            username=username,
            user_id=user.user_id,
            status="active",
        )

        if membership is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Member '{username}' not found in project",
            )

        try:
            # Only an active non-owner membership is revoked, checked in the same write: a
            # transfer that made the member owner after the checks above keeps its owner.
            revoked = self._membership_repo.revoke_non_owner(
                project_id, user.user_id, updated_at=now()
            )
        finally:
            invalidate_membership_cache(project_id)
        if not revoked:
            raise ConflictError(
                f"The membership of '{username}' changed meanwhile, for example by an "
                "ownership transfer. Reload and try again."
            )
        # A removed member's default must not keep pointing at a project they cannot read.
        self._user_repo.clear_default_project_for_user(user.user_id, project_id)
        invalidate_user_auth_cache(user.user_id)

        return SuccessResponse(message=f"Member '{username}' removed from project")

    def create_project_for_user(self, username: str) -> UserDetailResponse:
        """Create a default project for a user."""
        user = self._user_repo.find_by_username(username)
        if not user:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"User '{username}' not found",
            )

        existing_project = self._project_repo.find_one({"owner_user_id": user.user_id})
        if existing_project:
            user.default_project_id = existing_project.project_id
            if user.system_info:
                user.system_info.updated_at = now()
            self._user_repo.save(user)
            invalidate_user_auth_cache(user.user_id)
            logger.info("Linked existing project to user %s", username)
            return self._user_to_detail(user)

        if user.default_project_id is not None and user.default_project_id != "":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"User '{username}' already has a project",
            )

        project = self._project_service.create_project(
            owner_username=username,
            name=f"{username}'s project",
        )

        user.default_project_id = project.project_id
        if user.system_info:
            user.system_info.updated_at = now()
        self._user_repo.save(user)
        invalidate_user_auth_cache(user.user_id)

        return self._user_to_detail(user)
