"""Document model for the rate limit of agent feedback."""

from datetime import datetime
from typing import Annotated, ClassVar

from pydantic import BaseModel, ConfigDict, Field
from pymongo import ASCENDING, IndexModel

from qdash.dbmodel.odm import Document


class AgentFeedbackReservation(BaseModel):
    """One report that counts toward the limits."""

    id: str
    at: datetime


class AgentFeedbackQuotaDocument(Document):
    """The latest agent feedback reports of one user in one project, newest first."""

    project_id: Annotated[str, Field(description="Project the reports were made in")]
    user_id: Annotated[str, Field(description="User whose agents made them")]
    entries: Annotated[
        list[AgentFeedbackReservation],
        Field(default_factory=list, description="Newest first, at most the largest limit"),
    ]
    expires_at: Annotated[
        datetime, Field(description="When the newest report leaves the longest window")
    ]

    class Settings:
        """Settings for the document."""

        name = "agent_feedback_quota"
        indexes: ClassVar = [
            IndexModel(
                [("project_id", ASCENDING), ("user_id", ASCENDING)],
                unique=True,
                name="project_user_unique_idx",
            ),
            IndexModel(
                [("expires_at", ASCENDING)], expireAfterSeconds=0, name="expires_at_ttl_idx"
            ),
        ]

    model_config = ConfigDict(from_attributes=True)
