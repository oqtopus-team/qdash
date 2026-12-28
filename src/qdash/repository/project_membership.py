"""Project membership repository implementation."""

from collections.abc import Sequence
from datetime import datetime
from typing import Any, TypeAlias

from bson import ObjectId
from pymongo.errors import DuplicateKeyError

from qdash.common.utils.datetime import now
from qdash.datamodel.agent_feedback import AgentFeedbackMode
from qdash.datamodel.project import ProjectRole
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.identity.project_membership import ProjectMembershipDocument

# The stored project membership this repository returns and accepts. Services name it through this alias
# so they depend on the repository's contract, not on the persistence model.
ProjectMembershipRecord: TypeAlias = ProjectMembershipDocument


class MongoProjectMembershipRepository:
    """MongoDB implementation of Project Membership repository."""

    def get_active_membership(
        self, project_id: str, username: str, user_id: str | None = None
    ) -> ProjectMembershipDocument | None:
        """Fetch active membership for the user/project pair.

        Args:
            project_id: Project identifier
            username: Member username

        Returns:
            ProjectMembershipDocument if found, None otherwise
        """
        if user_id is None or user_id == "":
            return None
        query: dict[str, object] = {
            "project_id": project_id,
            "user_id": user_id,
            "status": "active",
        }
        return ProjectMembershipDocument.find_one(query).run()

    def agent_feedback_mode(self, project_id: str, user_id: str) -> AgentFeedbackMode | None:
        """The user's own agent feedback mode in the project; None without active membership."""
        membership = self.find_one(self._active(project_id, user_id))
        return membership.agent_feedback_mode if membership is not None else None

    def set_agent_feedback_mode(
        self, project_id: str, user_id: str, mode: AgentFeedbackMode
    ) -> bool:
        """Set only the user's own agent feedback mode; False without active membership.

        One field is written, so a role change or ownership transfer that runs alongside is
        never undone.
        """
        result = ProjectMembershipDocument.get_collection().update_one(
            self._active(project_id, user_id),
            {"$set": {"agent_feedback_mode": mode, "system_info.updated_at": now()}},
        )
        return result.matched_count > 0

    @staticmethod
    def _active(project_id: str, user_id: str) -> dict[str, Any]:
        return {"project_id": project_id, "user_id": user_id, "status": "active"}

    def find_one(self, query: dict[str, Any]) -> ProjectMembershipDocument | None:
        """Find a single membership document by query.

        Args:
            query: MongoDB query dict

        Returns:
            ProjectMembershipDocument if found, None otherwise
        """
        return ProjectMembershipDocument.find_one(query).run()

    def find_for_user(
        self,
        project_id: str,
        username: str,
        user_id: str,
        *,
        status: str | None = None,
    ) -> ProjectMembershipDocument | None:
        """Find membership by current user_id, then repair stale rows by username.

        Historical rows can retain an old user_id when an account is deleted and
        recreated with the same username. In that case the username is still the
        durable external key the operator sees, so reconcile the row in place.
        """
        query: dict[str, Any] = {"project_id": project_id, "user_id": user_id}
        if status is not None:
            query["status"] = status
        membership = self.find_one(query)
        if membership is not None:
            return membership

        fallback_query: dict[str, Any] = {"project_id": project_id, "username": username}
        if status is not None:
            fallback_query["status"] = status
        membership = self.find_one(fallback_query)
        if membership is not None and membership.user_id != user_id:
            membership.user_id = user_id
            membership.system_info.update_time()
            self.save(membership)
        return membership

    def find(self, query: dict[str, Any]) -> list[ProjectMembershipDocument]:
        """Find memberships by query.

        Args:
            query: MongoDB query dict

        Returns:
            List of ProjectMembershipDocument objects
        """
        return list(ProjectMembershipDocument.find(query).run())

    def find_by_user(
        self, user_id: str | None, status: str = "active"
    ) -> list[ProjectMembershipDocument]:
        """Find all memberships for a user."""
        if user_id is None or user_id == "":
            return []
        query: dict[str, Any] = {"user_id": user_id, "status": status}
        return list(ProjectMembershipDocument.find(query).run())

    def find_by_project(
        self, project_id: str, status: str | None = None
    ) -> list[ProjectMembershipDocument]:
        """Find memberships for a project, optionally filtered by status.

        Args:
            project_id: Project identifier
            status: Membership status to match, or None to return all statuses

        Returns:
            List of ProjectMembershipDocument objects
        """
        query: dict[str, Any] = {"project_id": project_id}
        if status is not None:
            query["status"] = status
        return list(ProjectMembershipDocument.find(query).run())

    def delete_by_project(self, project_id: str) -> None:
        """Delete all memberships for a project.

        Args:
            project_id: Project identifier
        """
        ProjectMembershipDocument.find({"project_id": project_id}).delete().run()

    def insert(self, membership: ProjectMembershipDocument) -> None:
        """Insert a new membership document.

        Args:
            membership: Membership document to insert
        """
        membership.insert()

    def save(self, membership: ProjectMembershipDocument) -> None:
        """Save (update) an existing membership document.

        Args:
            membership: Membership document to save
        """
        membership.save()

    def delete(self, membership: ProjectMembershipDocument) -> None:
        """Delete a single membership document."""
        membership.delete()

    def create_membership(
        self,
        project_id: str,
        user_id: str,
        username: str,
        role: ProjectRole,
        status: str = "active",
        invited_by_user_id: str | None = None,
        invited_by: str | None = None,
    ) -> ProjectMembershipDocument:
        """Create a new project membership.

        Args:
            project_id: Project identifier
            username: Member username
            role: Assigned project role
            status: Invitation status
            invited_by: Inviter username

        Returns:
            Created ProjectMembershipDocument
        """
        membership = ProjectMembershipDocument(
            project_id=project_id,
            user_id=user_id,
            username=username,
            role=role,
            status=status,
            invited_by_user_id=invited_by_user_id,
            invited_by=invited_by,
            system_info=SystemInfoModel(),
        )
        membership.insert()
        return membership

    # Ownership transfers write memberships fenced by the project's transfer epoch, which
    # ``MongoProjectRepository.replace_owner`` hands out. Each membership a transfer writes
    # stores it in ``transfer_epoch``, a field kept outside the model: reads leave it out and
    # saves keep it. A write carrying an older epoch than the stored one is refused, so a
    # transfer that stalled never overwrites what a later transfer wrote.

    def update_role_with_epoch(
        self,
        membership_id: ObjectId,
        *,
        role: ProjectRole,
        status: str,
        user_id: str | None,
        updated_at: datetime,
        epoch: int,
    ) -> bool:
        """Write a membership's role for transfer ``epoch``; False when a later one wrote it."""
        result = ProjectMembershipDocument.get_collection().update_one(
            {
                "_id": membership_id,
                "$or": [
                    {"transfer_epoch": {"$exists": False}},
                    {"transfer_epoch": {"$lt": epoch}},
                ],
            },
            {
                "$set": {
                    "role": role,
                    "status": status,
                    "user_id": user_id,
                    "system_info.updated_at": updated_at,
                    "transfer_epoch": epoch,
                }
            },
        )
        return result.matched_count > 0

    def create_membership_with_epoch(
        self,
        project_id: str,
        *,
        user_id: str,
        username: str,
        role: ProjectRole,
        invited_by_user_id: str | None,
        invited_by: str | None,
        epoch: int,
    ) -> ProjectMembershipDocument | None:
        """Create an active membership for transfer ``epoch``; None when one already exists."""
        membership = ProjectMembershipDocument(
            project_id=project_id,
            user_id=user_id,
            username=username,
            role=role,
            status="active",
            invited_by_user_id=invited_by_user_id,
            invited_by=invited_by,
            system_info=SystemInfoModel(),
        )
        row = membership.to_bson(include_id=True)
        row["transfer_epoch"] = epoch
        try:
            membership.id = ProjectMembershipDocument.get_collection().insert_one(row).inserted_id
        except DuplicateKeyError:
            return None
        return membership

    def restore_role_with_epoch(
        self,
        membership_id: ObjectId,
        *,
        role: ProjectRole,
        status: str,
        user_id: str | None,
        updated_at: datetime,
        epoch: int,
    ) -> bool:
        """Put back a membership transfer ``epoch`` wrote, only while no later one rewrote it."""
        result = ProjectMembershipDocument.get_collection().update_one(
            {"_id": membership_id, "transfer_epoch": epoch},
            {
                "$set": {
                    "role": role,
                    "status": status,
                    "user_id": user_id,
                    "system_info.updated_at": updated_at,
                }
            },
        )
        return result.matched_count > 0

    def ensure_owner_role_with_epoch(
        self, project_id: str, user_id: str, *, updated_at: datetime, epoch: int
    ) -> bool:
        """Make the user's membership an active owner one for transfer ``epoch``.

        Matches the membership directly rather than one read before, so a transfer that
        failed while reading still restores its previous owner. Writes nothing when a later
        transfer wrote the membership, or when the user has none.
        """
        result = ProjectMembershipDocument.get_collection().update_one(
            {
                "project_id": project_id,
                "user_id": user_id,
                "$or": [
                    {"transfer_epoch": {"$exists": False}},
                    {"transfer_epoch": {"$lte": epoch}},
                ],
            },
            {
                "$set": {
                    "role": ProjectRole.OWNER.value,
                    "status": "active",
                    "system_info.updated_at": updated_at,
                    "transfer_epoch": epoch,
                }
            },
        )
        return result.matched_count > 0

    def delete_if_epoch(self, membership_id: ObjectId, epoch: int) -> bool:
        """Delete a membership transfer ``epoch`` created, only while no later one rewrote it."""
        result = ProjectMembershipDocument.get_collection().delete_one(
            {"_id": membership_id, "transfer_epoch": epoch}
        )
        return result.deleted_count > 0

    # A member's role and removal are written only while the membership is an active
    # non-owner one, checked in the same update: a transfer that promoted the member after
    # the caller read the membership is never undone by it.
    @staticmethod
    def _active_non_owner(project_id: str, user_id: str) -> dict[str, Any]:
        return {
            "project_id": project_id,
            "user_id": user_id,
            "status": "active",
            "role": {"$ne": ProjectRole.OWNER.value},
        }

    def update_non_owner_role(
        self, project_id: str, user_id: str, *, role: ProjectRole, updated_at: datetime
    ) -> bool:
        """Set an active non-owner member's role; False when no such membership matched."""
        result = ProjectMembershipDocument.get_collection().update_one(
            self._active_non_owner(project_id, user_id),
            {"$set": {"role": role.value, "system_info.updated_at": updated_at}},
        )
        return result.matched_count > 0

    def revoke_non_owner(self, project_id: str, user_id: str, *, updated_at: datetime) -> bool:
        """Revoke an active non-owner membership; False when no such membership matched."""
        result = ProjectMembershipDocument.get_collection().update_one(
            self._active_non_owner(project_id, user_id),
            {"$set": {"status": "revoked", "system_info.updated_at": updated_at}},
        )
        return result.matched_count > 0

    def delete_for_user(self, *, user_id: str, username: str) -> None:
        """Delete every membership held by the user, matched by user ID or username."""
        ProjectMembershipDocument.find(
            {"$or": [{"user_id": user_id}, {"username": username}]}
        ).delete().run()

    def count_active_by_project(self, project_ids: Sequence[str]) -> dict[str, int]:
        """Count active members per project in one aggregation; absent projects have none."""
        if not project_ids:
            return {}
        rows = ProjectMembershipDocument.get_collection().aggregate(
            [
                {"$match": {"project_id": {"$in": list(project_ids)}, "status": "active"}},
                {"$group": {"_id": "$project_id", "count": {"$sum": 1}}},
            ]
        )
        return {row["_id"]: row["count"] for row in rows}
