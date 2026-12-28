"""Document model for project forum discussions."""

from datetime import datetime
from typing import Annotated, Any, ClassVar

from pydantic import BaseModel, ConfigDict, Field
from pymongo import ASCENDING, DESCENDING, IndexModel

from qdash.datamodel.agent_feedback import AgentFeedbackCategory
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.odm import Document


class ForumCategoryDocument(Document):
    """Project-scoped forum category."""

    project_id: Annotated[str, Field(description="Owning project identifier")]
    key: Annotated[str, Field(description="Stable category key")]
    name: Annotated[str, Field(description="Display name")]
    description: Annotated[str, Field(default="", description="Short category description")]
    color: Annotated[str, Field(default="neutral", description="Display color token")]
    icon: Annotated[str, Field(default="message-square", description="Display icon token")]
    sort_order: Annotated[int, Field(default=100, description="Display order")]
    is_archived: Annotated[
        bool, Field(default=False, description="Whether this category is hidden")
    ]
    system_info: Annotated[
        SystemInfoModel, Field(default_factory=SystemInfoModel, description="System timestamps")
    ]

    class Settings:
        """Settings for the document."""

        name = "forum_category"
        indexes: ClassVar = [
            IndexModel(
                [("project_id", ASCENDING), ("key", ASCENDING)],
                unique=True,
                name="project_key_unique_idx",
            ),
            IndexModel(
                [
                    ("project_id", ASCENDING),
                    ("is_archived", ASCENDING),
                    ("sort_order", ASCENDING),
                    ("system_info.created_at", DESCENDING),
                ],
                name="project_archived_order_idx",
            ),
        ]

    model_config = ConfigDict(from_attributes=True)


class ForumLabelDocument(Document):
    """Project-scoped forum label.

    A deleted label whose key is a default label key stays as a row with ``is_deleted``
    set. The row keeps the key taken in the unique project/key index, so default label
    seeding, which only ever inserts, cannot bring the deleted default back. Creating a
    label whose generated key matches such a row reuses the row.
    """

    project_id: Annotated[str, Field(description="Owning project identifier")]
    key: Annotated[str, Field(description="Stable label key")]
    name: Annotated[str, Field(description="Display name")]
    description: Annotated[str, Field(default="", description="Short label description")]
    color: Annotated[str, Field(description="Display color as a lowercase hex string")]
    is_deleted: Annotated[
        bool,
        Field(
            default=False, description="Whether this row only reserves a deleted default label key"
        ),
    ]
    system_info: Annotated[
        SystemInfoModel, Field(default_factory=SystemInfoModel, description="System timestamps")
    ]

    class Settings:
        """Settings for the document."""

        name = "forum_label"
        indexes: ClassVar = [
            IndexModel(
                [("project_id", ASCENDING), ("key", ASCENDING)],
                unique=True,
                name="project_key_unique_idx",
            ),
        ]

    model_config = ConfigDict(from_attributes=True)


FORUM_THREAD_STATUSES = {"open", "investigating", "identified", "resolved"}


class AgentFeedbackMetadata(BaseModel):
    """What QDash records about the agent feedback a root thread was opened for."""

    category: AgentFeedbackCategory
    fingerprint: str = Field(
        pattern=r"^[0-9a-f]{16}$",
        description="Hash of the category, related tools, objective, and problem; equal reports match",
    )
    occurrence_count: int = Field(default=1, ge=1, description="Reports this thread stands for")
    first_reported_at: datetime
    last_reported_at: datetime
    reported_by_usernames: list[str] = Field(default_factory=list)
    mcp_versions: list[str] = Field(default_factory=list)
    client_names: list[str] = Field(default_factory=list)
    related_tools: list[str] = Field(default_factory=list)
    linked_issue_url: str | None = None
    resolved_in_version: str | None = None


class ForumPostDocument(Document):
    """Project-scoped forum thread or reply."""

    project_id: Annotated[str, Field(description="Owning project identifier")]
    number: Annotated[
        int | None, Field(default=None, description="Project-scoped human-readable thread number")
    ]
    category: Annotated[str, Field(description="Forum category for root threads")]
    user_id: Annotated[str | None, Field(default=None, description="Post author user ID")]
    username: Annotated[str, Field(description="Post author username snapshot")]
    title: Annotated[
        str | None, Field(default=None, description="Thread title. Only for root posts.")
    ]
    content: Annotated[str, Field(description="Markdown post content")]
    content_blocks: Annotated[
        list[dict[str, Any]],
        Field(
            default_factory=list,
            description="BlockNote document JSON. Source of truth for rich content; content is derived.",
        ),
    ]
    labels: Annotated[
        list[str], Field(default_factory=list, description="Operator labels for root forum threads")
    ]
    assignee_username: Annotated[
        str | None, Field(default=None, description="Assigned project member username")
    ]
    status: Annotated[str, Field(default="open", description="Thread workflow status")]
    chip_id: Annotated[str | None, Field(default=None, description="Linked chip identifier")]
    target_type: Annotated[
        str | None, Field(default=None, description="Linked target type: qubit or coupling")
    ]
    target_id: Annotated[str | None, Field(default=None, description="Linked target identifier")]
    task_id: Annotated[
        str | None,
        Field(default=None, description="Linked task result; the thread is about that result"),
    ]
    cooldown_id: Annotated[
        str | None, Field(default=None, description="Linked cool-down identifier")
    ]
    parent_id: Annotated[
        str | None,
        Field(default=None, description="Parent forum post ID for replies. None for root threads."),
    ]
    is_deleted: Annotated[
        bool, Field(default=False, description="Whether this post is archived/deleted")
    ]
    is_ai_reply: Annotated[
        bool, Field(default=False, description="Whether this reply was generated by AI")
    ]
    agent_intervention_id: Annotated[
        str | None,
        Field(
            default=None,
            description=(
                "The agent intervention QDash opened this root thread for. Set only by QDash, "
                "never edited; at most one thread per intervention, archived or not."
            ),
        ),
    ]
    agent_session_id: Annotated[
        str | None, Field(default=None, description="The agent session of agent_intervention_id")
    ]
    agent_feedback: Annotated[
        AgentFeedbackMetadata | None,
        Field(
            default=None,
            description=(
                "The agent feedback QDash opened this root thread for. Set only by QDash; "
                "user_id is then the user whose agent reported it."
            ),
        ),
    ]
    agent_feedback_key: Annotated[
        str | None,
        Field(
            default=None,
            description=(
                "The fingerprint of agent_feedback while this thread is unresolved and not "
                "deleted, else None. Unique in the project: one thread collects the reports."
            ),
        ),
    ]
    system_info: Annotated[
        SystemInfoModel, Field(default_factory=SystemInfoModel, description="System timestamps")
    ]

    class Settings:
        """Settings for the document."""

        name = "forum_post"
        indexes: ClassVar = [
            IndexModel(
                [
                    ("project_id", ASCENDING),
                    ("number", ASCENDING),
                    ("parent_id", ASCENDING),
                ],
                name="project_number_parent_idx",
            ),
            IndexModel(
                [
                    ("project_id", ASCENDING),
                    ("user_id", ASCENDING),
                    ("system_info.created_at", DESCENDING),
                ],
                name="project_user_id_created_idx",
            ),
            IndexModel(
                [
                    ("project_id", ASCENDING),
                    ("parent_id", ASCENDING),
                    ("is_deleted", ASCENDING),
                    ("status", ASCENDING),
                    ("system_info.created_at", ASCENDING),
                ],
                name="project_parent_deleted_status_created_idx",
            ),
            IndexModel(
                [
                    ("project_id", ASCENDING),
                    ("task_id", ASCENDING),
                    ("is_deleted", ASCENDING),
                    ("system_info.created_at", DESCENDING),
                ],
                name="project_task_deleted_created_idx",
                partialFilterExpression={"task_id": {"$type": "string"}},
            ),
            IndexModel(
                [
                    ("project_id", ASCENDING),
                    ("category", ASCENDING),
                    ("status", ASCENDING),
                    ("is_deleted", ASCENDING),
                    ("system_info.created_at", ASCENDING),
                ],
                name="project_category_status_deleted_created_idx",
            ),
            IndexModel(
                [
                    ("project_id", ASCENDING),
                    ("labels", ASCENDING),
                    ("is_deleted", ASCENDING),
                    ("status", ASCENDING),
                    ("system_info.created_at", ASCENDING),
                ],
                name="project_labels_deleted_status_created_idx",
            ),
            IndexModel(
                [
                    ("project_id", ASCENDING),
                    ("assignee_username", ASCENDING),
                    ("is_deleted", ASCENDING),
                    ("status", ASCENDING),
                    ("system_info.created_at", ASCENDING),
                ],
                name="project_assignee_deleted_status_created_idx",
            ),
            IndexModel(
                [
                    ("project_id", ASCENDING),
                    ("chip_id", ASCENDING),
                    ("target_type", ASCENDING),
                    ("target_id", ASCENDING),
                    ("is_deleted", ASCENDING),
                    ("status", ASCENDING),
                    ("system_info.created_at", ASCENDING),
                ],
                name="project_target_deleted_status_created_idx",
            ),
            IndexModel(
                [
                    ("project_id", ASCENDING),
                    ("cooldown_id", ASCENDING),
                    ("is_deleted", ASCENDING),
                    ("status", ASCENDING),
                    ("system_info.created_at", ASCENDING),
                ],
                name="project_cooldown_deleted_status_created_idx",
            ),
            IndexModel(
                [("agent_intervention_id", ASCENDING)],
                unique=True,
                name="agent_intervention_unique_idx",
                partialFilterExpression={"agent_intervention_id": {"$type": "string"}},
            ),
            IndexModel(
                [
                    ("project_id", ASCENDING),
                    ("agent_feedback.fingerprint", ASCENDING),
                    ("status", ASCENDING),
                    ("is_deleted", ASCENDING),
                ],
                name="project_agent_feedback_status_deleted_idx",
                partialFilterExpression={"agent_feedback.fingerprint": {"$type": "string"}},
            ),
            IndexModel(
                [("project_id", ASCENDING), ("agent_feedback_key", ASCENDING)],
                unique=True,
                name="project_agent_feedback_key_unique_idx",
                partialFilterExpression={"agent_feedback_key": {"$type": "string"}},
            ),
        ]

    model_config = ConfigDict(from_attributes=True)


class ForumCounterDocument(Document):
    """Project-scoped counter for forum thread numbers."""

    project_id: Annotated[str, Field(description="Owning project identifier")]
    value: Annotated[int, Field(default=0, description="Last allocated forum thread number")]
    system_info: Annotated[
        SystemInfoModel, Field(default_factory=SystemInfoModel, description="System timestamps")
    ]

    class Settings:
        """Settings for the document."""

        name = "forum_counter"
        indexes: ClassVar = [
            IndexModel(
                [("project_id", ASCENDING)],
                unique=True,
                name="project_unique_idx",
            ),
        ]

    model_config = ConfigDict(from_attributes=True)
