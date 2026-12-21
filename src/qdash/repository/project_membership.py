"""Project membership repository implementation."""

from collections.abc import Sequence
from typing import Any, TypeAlias

from qdash.datamodel.project import ProjectRole
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.project_membership import ProjectMembershipDocument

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
        return ProjectMembershipDocument.get_active_membership(project_id, username, user_id)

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
