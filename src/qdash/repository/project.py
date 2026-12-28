"""Project repository implementation."""

from datetime import datetime, timedelta
from typing import Any, TypeAlias

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from qdash.common.utils.datetime import now
from qdash.datamodel.project import ProjectRole
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.identity.project import ProjectDocument

# The stored project this repository returns and accepts. Services name it through this alias
# so they depend on the repository's contract, not on the persistence model.
ProjectRecord: TypeAlias = ProjectDocument


class DuplicateProjectNameError(Exception):
    """The owner already has a project with this name (its unique index rejected the write)."""


def _is_name_clash(exc: DuplicateKeyError) -> bool:
    """Return whether the write broke the unique owner/name index, not another unique key.

    MongoDB names the violated index keys in ``keyPattern``; when a server or test double
    leaves it out, the owner/name index is assumed, as project IDs are random UUIDs.
    """
    details = exc.details or {}
    key_pattern = details.get("keyPattern")
    return not isinstance(key_pattern, dict) or "name" in key_pattern


def _held_lock(token: str) -> dict[str, Any]:
    """Query terms matching a project whose transfer lock ``token`` holds and has not expired."""
    return {"transfer_lock.token": token, "transfer_lock.expires_at": {"$gt": now()}}


class MongoProjectRepository:
    """MongoDB implementation of Project repository."""

    def find_by_id(self, project_id: str) -> ProjectDocument | None:
        """Find project by project ID.

        Args:
            project_id: Project identifier

        Returns:
            ProjectDocument if found, None otherwise
        """
        return ProjectDocument.find_one({"project_id": project_id}).run()

    def find_one(self, query: dict[str, Any]) -> ProjectDocument | None:
        """Find a single project document by query.

        Args:
            query: MongoDB query dict

        Returns:
            ProjectDocument if found, None otherwise
        """
        return ProjectDocument.find_one(query).run()

    def find(self, query: dict[str, Any]) -> list[ProjectDocument]:
        """Find projects by query.

        Args:
            query: MongoDB query dict

        Returns:
            List of ProjectDocument objects
        """
        return list(ProjectDocument.find(query).run())

    def insert(self, project: ProjectDocument) -> None:
        """Insert a new project document.

        Args:
            project: Project document to insert

        Raises:
            DuplicateProjectNameError: If the owner already has a project with its name.
        """
        try:
            project.insert()
        except DuplicateKeyError as exc:
            if not _is_name_clash(exc):
                raise
            raise DuplicateProjectNameError(project.name) from exc

    def save(self, project: ProjectDocument) -> None:
        """Save (update) an existing project document.

        Args:
            project: Project document to save

        Raises:
            DuplicateProjectNameError: If the owner already has a project with its name.
        """
        try:
            project.save()
        except DuplicateKeyError as exc:
            if not _is_name_clash(exc):
                raise
            raise DuplicateProjectNameError(project.name) from exc

    def replace_owner(
        self,
        project_id: str,
        *,
        expected_owner_user_id: str,
        new_owner_user_id: str,
        new_owner_username: str,
        lock_token: str,
        updated_at: datetime,
    ) -> int | None:
        """Hand the project to a new owner and return the transfer's epoch, or None.

        The write applies only while ``expected_owner_user_id`` owns the project and
        ``lock_token`` holds its unexpired transfer lock, compared and set in one update: of
        two concurrent transfers one fails, and so does one whose lock expired meanwhile.
        It also increments the project's ``transfer_epoch``, a stored field outside the
        model, and returns the new value: the fencing token the transfer's membership writes
        carry, so that a later transfer's writes always win.

        Raises:
            DuplicateProjectNameError: If the new owner already has a project with its name.
        """
        try:
            updated = ProjectDocument.get_collection().find_one_and_update(
                {
                    "project_id": project_id,
                    "owner_user_id": expected_owner_user_id,
                    **_held_lock(lock_token),
                },
                {
                    "$set": {
                        "owner_user_id": new_owner_user_id,
                        "owner_username": new_owner_username,
                        "system_info.updated_at": updated_at,
                    },
                    "$inc": {"transfer_epoch": 1},
                },
                projection={"transfer_epoch": 1},
                return_document=ReturnDocument.AFTER,
            )
        except DuplicateKeyError as exc:
            if not _is_name_clash(exc):
                raise
            raise DuplicateProjectNameError(project_id) from exc
        return None if updated is None else int(updated["transfer_epoch"])

    def restore_owner_if_epoch(
        self,
        project_id: str,
        *,
        epoch: int,
        expected_owner_user_id: str,
        owner_user_id: str,
        owner_username: str,
        updated_at: datetime,
    ) -> bool:
        """Give the project back to ``owner_user_id`` if transfer ``epoch`` was the last one."""
        result = ProjectDocument.get_collection().update_one(
            {
                "project_id": project_id,
                "owner_user_id": expected_owner_user_id,
                "transfer_epoch": epoch,
            },
            {
                "$set": {
                    "owner_user_id": owner_user_id,
                    "owner_username": owner_username,
                    "system_info.updated_at": updated_at,
                }
            },
        )
        return result.matched_count > 0

    def has_transfer_lock(self, project_id: str, token: str) -> bool:
        """Return whether ``token`` still holds the project's unexpired transfer lock."""
        return (
            ProjectDocument.get_collection().count_documents(
                {"project_id": project_id, **_held_lock(token)}, limit=1
            )
            > 0
        )

    def acquire_transfer_lock(self, project_id: str, token: str, ttl_seconds: int = 30) -> bool:
        """Claim the project's ownership-transfer lock for ``token``; whether it was claimed.

        The lock is an undeclared ``transfer_lock`` field of the stored project, which reads
        of ``ProjectDocument`` leave out and its saves keep. It is free when absent or past
        its expiry, so a holder that died releases it after ``ttl_seconds``.
        """
        moment = now()
        result = ProjectDocument.get_collection().update_one(
            {
                "project_id": project_id,
                "$or": [
                    {"transfer_lock": {"$exists": False}},
                    {"transfer_lock.expires_at": {"$lte": moment}},
                ],
            },
            {
                "$set": {
                    "transfer_lock": {
                        "token": token,
                        "expires_at": moment + timedelta(seconds=ttl_seconds),
                    }
                }
            },
        )
        return result.matched_count > 0

    def release_transfer_lock(self, project_id: str, token: str) -> None:
        """Release the project's ownership-transfer lock if ``token`` still holds it."""
        ProjectDocument.get_collection().update_one(
            {"project_id": project_id, "transfer_lock.token": token},
            {"$unset": {"transfer_lock": ""}},
        )

    def update_fields(self, project_id: str, fields: dict[str, Any]) -> ProjectDocument | None:
        """Set only ``fields`` and the update time, and return the stored project, or None.

        The owner and the transfer lock and epoch are never written, so an edit that runs
        alongside an ownership transfer cannot hand the project back to the owner it read.

        Raises:
            DuplicateProjectNameError: If the owner already has a project with the new name.
        """
        try:
            result = ProjectDocument.get_collection().update_one(
                {"project_id": project_id},
                {"$set": {**fields, "system_info.updated_at": now()}},
            )
        except DuplicateKeyError as exc:
            if not _is_name_clash(exc):
                raise
            raise DuplicateProjectNameError(str(fields.get("name", project_id))) from exc
        if result.matched_count == 0:
            return None
        return ProjectDocument.find_one({"project_id": project_id}).run()

    def delete_project_atomically(
        self, project_id: str, *, expected_owner_user_id: str | None = None
    ) -> bool:
        """Delete the project unless a transfer holds its lock or it changed owner; whether so.

        The check and the delete are one write: a transfer that completed or began after the
        caller's authorization leaves the project in place, for the caller to refuse.
        """
        query: dict[str, Any] = {
            "project_id": project_id,
            "$or": [
                {"transfer_lock": {"$exists": False}},
                {"transfer_lock": None},
                {"transfer_lock.expires_at": {"$lte": now()}},
            ],
        }
        if expected_owner_user_id is not None:
            query["owner_user_id"] = expected_owner_user_id
        return ProjectDocument.get_collection().delete_one(query).deleted_count > 0

    def delete(self, project: ProjectDocument) -> None:
        """Delete a project document.

        Args:
            project: Project document to delete
        """
        project.delete()

    def count(self) -> int:
        """Count every project."""
        return ProjectDocument.find_all().count()

    def list_page(self, *, skip: int, limit: int) -> list[ProjectDocument]:
        """List projects in storage order, one page at a time."""
        return list(ProjectDocument.find_all().skip(skip).limit(limit).run())

    def create_project(
        self,
        owner_username: str,
        name: str,
        owner_user_id: str,
        description: str | None = None,
        tags: list[str] | None = None,
        default_role: ProjectRole = ProjectRole.VIEWER,
    ) -> ProjectDocument:
        """Create a new project.

        Args:
            owner_username: Owner username
            name: Project display name
            description: Project description
            tags: Project tags
            default_role: Default role for invite links

        Returns:
            Created ProjectDocument
        """
        project = ProjectDocument(
            owner_user_id=owner_user_id,
            owner_username=owner_username,
            name=name,
            description=description,
            tags=tags or [],
            default_role=default_role,
            system_info=SystemInfoModel(),
        )
        project.insert()
        return project
