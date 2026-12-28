from __future__ import annotations

from datetime import datetime  # noqa: TC003
from typing import Annotated, ClassVar, cast

from pydantic import ConfigDict, Field
from pymongo import ASCENDING, IndexModel

from qdash.datamodel.agent_feedback import DEFAULT_AGENT_FEEDBACK_MODE, AgentFeedbackMode
from qdash.datamodel.project import ProjectRole
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.odm import Document


class ProjectMembershipDocument(Document):
    """Represents a user's membership state in a project.

    A membership an ownership transfer wrote also stores ``transfer_epoch``, the project's
    transfer epoch at that write, outside this model: reads leave it out and saves keep it.
    """

    project_id: Annotated[str, Field(description="Project identifier")]
    user_id: Annotated[str, Field(description="Member user ID")]
    username: Annotated[str, Field(description="Member username snapshot")]
    role: Annotated[
        ProjectRole, Field(default=ProjectRole.VIEWER, description="Assigned project role")
    ]
    status: Annotated[str, Field(default="pending", description="Invitation status")]
    invited_by_user_id: Annotated[str | None, Field(default=None, description="Inviter user ID")]
    invited_by: Annotated[str | None, Field(default=None, description="Inviter username snapshot")]
    last_accessed_at: Annotated[
        datetime | None, Field(default=None, description="Last access timestamp")
    ]
    agent_feedback_mode: Annotated[
        AgentFeedbackMode,
        Field(
            default=DEFAULT_AGENT_FEEDBACK_MODE,
            description=(
                "This member's policy for agent-submitted MCP feedback in this project: "
                "off, ask, or auto"
            ),
        ),
    ]
    system_info: Annotated[
        SystemInfoModel,
        Field(default_factory=SystemInfoModel, description="System info timestamps"),
    ]

    model_config = ConfigDict(from_attributes=True)

    class Settings:
        """Mongo metadata."""

        name = "project_membership"
        indexes: ClassVar = [
            IndexModel(
                [("project_id", ASCENDING), ("user_id", ASCENDING)],
                name="membership_project_user_id_idx",
            ),
            IndexModel([("project_id", ASCENDING), ("username", ASCENDING)], unique=True),
            IndexModel([("user_id", ASCENDING), ("status", ASCENDING)]),
            IndexModel([("username", ASCENDING), ("status", ASCENDING)]),
        ]

    @classmethod
    def get_active_membership(
        cls, project_id: str, username: str, user_id: str | None = None
    ) -> ProjectMembershipDocument | None:
        """Fetch active membership for the user/project pair."""
        if user_id is None or user_id == "":
            return None
        query: dict[str, object] = {
            "project_id": project_id,
            "user_id": user_id,
            "status": "active",
        }
        result = cls.find_one(query).run()
        return cast("ProjectMembershipDocument | None", result)
