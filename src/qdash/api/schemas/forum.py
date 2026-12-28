"""Schema definitions for forum discussions."""

from datetime import datetime
from typing import Annotated, Any, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StringConstraints,
    model_validator,
)

from qdash.datamodel.agent_feedback import (
    AgentFeedbackCategory,
    AgentFeedbackMode,
    AgentToolCallErrorCode,
    AgentToolCallOutcome,
    AgentToolCallSource,
)

FORUM_CATEGORY_PATTERN = r"^[a-z0-9][a-z0-9_-]{0,63}$"
FORUM_CATEGORY_COLOR_PATTERN = (
    r"^(neutral|primary|secondary|accent|info|success|warning|error|ghost)$"
)
FORUM_CATEGORY_ICON_PATTERN = r"^[a-z0-9][a-z0-9-]{0,63}$"
FORUM_TARGET_TYPE_PATTERN = r"^(qubit|coupling)$"
FORUM_THREAD_STATUS_PATTERN = r"^(open|investigating|identified|resolved)$"
FORUM_LABEL_COLOR_PATTERN = r"^#[0-9a-fA-F]{6}$"
ForumThreadStatus = Literal["open", "investigating", "identified", "resolved"]
ForumLabelName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)
]


class ForumImageUploadResponse(BaseModel):
    """Response returned after uploading a forum image."""

    url: str = Field(..., description="API URL for the uploaded forum image")


class ForumCategoryCreate(BaseModel):
    """Request schema for creating a forum category."""

    key: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        pattern=FORUM_CATEGORY_PATTERN,
        description="Stable category key. Generated from name when omitted.",
    )
    name: str = Field(..., min_length=1, max_length=80, description="Display name")
    description: str = Field(default="", max_length=200, description="Short description")
    color: str = Field(
        default="neutral",
        pattern=FORUM_CATEGORY_COLOR_PATTERN,
        description="Display color token",
    )
    icon: str = Field(
        default="message-square",
        max_length=64,
        pattern=FORUM_CATEGORY_ICON_PATTERN,
        description="Display icon token",
    )
    sort_order: int | None = Field(default=None, ge=0, le=10000, description="Display order")


class ForumCategoryUpdate(BaseModel):
    """Request schema for updating a forum category."""

    name: str | None = Field(default=None, min_length=1, max_length=80, description="Display name")
    description: str | None = Field(default=None, max_length=200, description="Short description")
    color: str | None = Field(
        default=None,
        pattern=FORUM_CATEGORY_COLOR_PATTERN,
        description="Display color token",
    )
    icon: str | None = Field(
        default=None,
        max_length=64,
        pattern=FORUM_CATEGORY_ICON_PATTERN,
        description="Display icon token",
    )
    sort_order: int | None = Field(default=None, ge=0, le=10000, description="Display order")
    is_archived: bool | None = Field(default=None, description="Whether this category is hidden")


class ForumCategoryResponse(BaseModel):
    """Response schema for a forum category."""

    id: str = Field(..., description="Forum category document ID")
    project_id: str = Field(..., description="Owning project identifier")
    key: str = Field(..., description="Stable category key")
    name: str = Field(..., description="Display name")
    description: str = Field(default="", description="Short category description")
    color: str = Field(default="neutral", description="Display color token")
    icon: str = Field(default="message-square", description="Display icon token")
    sort_order: int = Field(default=100, description="Display order")
    is_archived: bool = Field(default=False, description="Whether this category is hidden")


class ListForumCategoriesResponse(BaseModel):
    """List of forum categories."""

    categories: list[ForumCategoryResponse]


class ForumLabelCreate(BaseModel):
    """Request schema for creating a forum label."""

    name: ForumLabelName = Field(..., description="Display name")
    description: str = Field(default="", max_length=200, description="Short description")
    color: str = Field(..., pattern=FORUM_LABEL_COLOR_PATTERN, description="Display hex color")


class ForumLabelUpdate(BaseModel):
    """Request schema for updating a forum label."""

    name: ForumLabelName | None = Field(default=None, description="Display name")
    description: str | None = Field(default=None, max_length=200, description="Short description")
    color: str | None = Field(
        default=None, pattern=FORUM_LABEL_COLOR_PATTERN, description="Display hex color"
    )


class ForumLabelResponse(BaseModel):
    """Response schema for a forum label."""

    key: str = Field(..., description="Stable label key")
    name: str = Field(..., description="Display name")
    description: str = Field(default="", description="Short label description")
    color: str = Field(..., description="Display hex color")


class ListForumLabelsResponse(BaseModel):
    """List of forum labels."""

    labels: list[ForumLabelResponse]


class ForumPostCreate(BaseModel):
    """Request schema for creating a forum thread or reply."""

    category: str = Field(
        ...,
        min_length=1,
        max_length=64,
        pattern=FORUM_CATEGORY_PATTERN,
        description="Forum category key",
    )
    title: str | None = Field(
        default=None,
        max_length=200,
        description="Thread title. Required for root threads, None for replies.",
    )
    content: str = Field(..., min_length=1, max_length=8000, description="Markdown content")
    content_blocks: list[dict[str, Any]] = Field(
        default_factory=list,
        description="BlockNote document JSON. Source of truth for rich content; content is derived.",
    )
    parent_id: str | None = Field(
        default=None, description="Parent forum post ID for replies. None for root threads."
    )
    labels: list[str] = Field(
        default_factory=list,
        description="Operator labels for root threads",
    )
    assignee_username: str | None = Field(
        default=None, max_length=64, description="Assigned project member username"
    )
    status: ForumThreadStatus = Field(default="open", description="Thread workflow status")
    chip_id: str | None = Field(default=None, max_length=128, description="Linked chip ID")
    target_type: str | None = Field(
        default=None,
        pattern=FORUM_TARGET_TYPE_PATTERN,
        description="Linked target type",
    )
    target_id: str | None = Field(default=None, max_length=128, description="Linked target ID")
    cooldown_id: str | None = Field(default=None, max_length=128, description="Linked cool-down ID")
    task_id: str | None = Field(
        default=None,
        max_length=128,
        description=(
            "Task result this thread is about. Chip and target are filled from it when not given."
        ),
    )


class ForumPostUpdate(BaseModel):
    """Request schema for updating a forum post."""

    category: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        pattern=FORUM_CATEGORY_PATTERN,
        description="Updated forum category key for root threads",
    )
    title: str | None = Field(
        default=None, max_length=200, description="Updated title for root threads"
    )
    content: str = Field(..., min_length=1, max_length=8000, description="Updated content")
    content_blocks: list[dict[str, Any]] = Field(
        default_factory=list,
        description="BlockNote document JSON. Source of truth for rich content; content is derived.",
    )
    labels: list[str] | None = Field(
        default=None,
        description="Updated operator labels for root threads",
    )
    assignee_username: str | None = Field(
        default=None, max_length=64, description="Updated assigned project member username"
    )
    status: ForumThreadStatus | None = Field(
        default=None, description="Updated thread workflow status"
    )
    chip_id: str | None = Field(default=None, max_length=128, description="Updated linked chip ID")
    target_type: str | None = Field(
        default=None,
        pattern=FORUM_TARGET_TYPE_PATTERN,
        description="Updated linked target type",
    )
    target_id: str | None = Field(
        default=None, max_length=128, description="Updated linked target ID"
    )
    cooldown_id: str | None = Field(
        default=None, max_length=128, description="Updated linked cool-down ID"
    )


class ForumAiReplyRequest(BaseModel):
    """Request schema for AI reply in a forum thread."""

    user_message: str = Field(..., min_length=1, max_length=8000, description="User message to AI")


class ForumTaskResultSummary(BaseModel):
    """The task result a thread is about, as the forum shows it without another request."""

    task_id: str
    task_name: str
    qid: str
    chip_id: str | None = None
    status: str
    end_at: datetime | None = None
    figure_path: list[str] = Field(default_factory=list)
    json_figure_path: list[str] = Field(default_factory=list)


AgentFeedbackToolName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)
]


AGENT_TOOL_NAME_PATTERN = r"^(?:qdash_[a-z][a-z0-9_]{0,57}|\(refused\))$"
MAX_SESSION_TOOL_CALLS = 12
AgentToolCallCount = Annotated[StrictInt, Field(ge=0, le=2_147_483_647)]


class AgentFeedbackToolCall(BaseModel):
    """One earlier tool call of the reporting session: never its arguments, result, or error text."""

    model_config = ConfigDict(extra="forbid")

    tool: str = Field(
        ...,
        pattern=AGENT_TOOL_NAME_PATTERN,
        description="Name of the QDash tool, or (refused) for a name the server does not offer",
    )
    source: AgentToolCallSource = Field(
        ..., description="mcp for a call of the client, code_mode for one of a qdash_execute script"
    )
    outcome: AgentToolCallOutcome = Field(..., description="Whether the call succeeded")
    error_code: AgentToolCallErrorCode | None = Field(
        default=None,
        description="Category of the failure: required for error, None for ok",
    )
    duration_ms: AgentToolCallCount = Field(
        ..., description="How long the call took, in milliseconds"
    )
    response_bytes: AgentToolCallCount = Field(
        ..., description="UTF-8 size of the serialized result"
    )
    truncated: StrictBool | None = Field(
        default=None, description="Whether the result left data out; None when unknown"
    )
    retry_count: AgentToolCallCount = Field(
        default=0, description="Failed calls of the same tool in a row right before this one"
    )

    @model_validator(mode="after")
    def _error_code_matches_outcome(self) -> Self:
        if (self.outcome == "error") != (self.error_code is not None):
            raise ValueError("error_code must be given for the outcome error, and only for it")
        return self


class AgentFeedbackSessionContext(BaseModel):
    """What the MCP server knows about the session a report comes from."""

    model_config = ConfigDict(extra="forbid")

    recent_calls: list[AgentFeedbackToolCall] = Field(
        ...,
        min_length=1,
        max_length=MAX_SESSION_TOOL_CALLS,
        description="The session's latest tool calls before the report, oldest first",
    )


class AgentFeedbackCreate(BaseModel):
    """Product feedback about QDash, or its agent tools, that an agent reports."""

    category: AgentFeedbackCategory = Field(..., description="Kind of feedback")
    objective: Annotated[str, StringConstraints(strip_whitespace=True)] = Field(
        ..., min_length=5, max_length=300, description="What the agent was trying to do"
    )
    problem: Annotated[str, StringConstraints(strip_whitespace=True)] = Field(
        ..., min_length=10, max_length=2000, description="What went wrong or is missing in QDash"
    )
    suggestion: str | None = Field(
        default=None, max_length=1000, description="How QDash could improve"
    )
    related_tools: list[AgentFeedbackToolName] = Field(
        default_factory=list, max_length=10, description="Names of the tools involved"
    )
    client_name: str | None = Field(
        default=None, max_length=128, description="Agent client, as name or name/version"
    )
    mcp_version: str | None = Field(
        default=None, max_length=64, description="Version of the QDash MCP server"
    )
    environment: str | None = Field(
        default=None, max_length=128, description="Host that ran the tool, such as qdash-mcp or pi"
    )
    session_context: AgentFeedbackSessionContext | None = Field(
        default=None,
        description="Recent tool calls of the reporting session; None when there is no session",
    )
    approved_by_user: bool = Field(
        default=False,
        description=(
            "Whether the user explicitly approved this specific report "
            "(required when their mode is 'ask')"
        ),
    )


class AgentFeedbackPolicyUpdate(BaseModel):
    """Request schema for the user's own agent feedback mode in the project."""

    mode: AgentFeedbackMode = Field(
        ...,
        description=(
            "off refuses reports of the user's agents, ask needs the user's approval of each, "
            "and auto takes them without one"
        ),
    )


class AgentFeedbackPolicyResponse(BaseModel):
    """Whether the user's agents may post feedback in the project."""

    mode: AgentFeedbackMode = Field(
        ..., description="Mode in effect: user_mode, or off when the deployment disables feedback"
    )
    user_mode: AgentFeedbackMode = Field(
        ..., description="Mode the user chose for this project; ask until they choose one"
    )
    deployment_enabled: bool = Field(
        ..., description="Whether the deployment takes agent feedback (QDASH_MCP_FEEDBACK)"
    )


class AgentFeedbackSummary(BaseModel):
    """The agent feedback a forum thread was opened for."""

    category: AgentFeedbackCategory = Field(..., description="Kind of feedback")
    fingerprint: str = Field(..., description="Hash that equal reports share")
    occurrence_count: int = Field(default=1, description="Reports this thread stands for")
    first_reported_at: datetime = Field(..., description="When it was first reported")
    last_reported_at: datetime = Field(..., description="When it was last reported")
    related_tools: list[str] = Field(
        default_factory=list, description="Names of the tools involved"
    )
    mcp_versions: list[str] = Field(
        default_factory=list, description="Versions of the QDash MCP server that reported it"
    )
    client_names: list[str] = Field(
        default_factory=list, description="Agent clients that reported it"
    )
    linked_issue_url: str | None = Field(default=None, description="Issue that tracks it")
    resolved_in_version: str | None = Field(
        default=None, description="QDash version that resolved it"
    )


class AgentFeedbackResponse(BaseModel):
    """The forum thread that records an agent's feedback, new or already open."""

    post_id: str = Field(..., description="Forum post document ID of the thread")
    category: AgentFeedbackCategory = Field(..., description="Kind of feedback")
    fingerprint: str = Field(..., description="Hash that equal reports share")
    occurrence_count: int = Field(..., description="Reports the thread stands for")
    status: ForumThreadStatus = Field(..., description="Thread workflow status")
    created_at: datetime = Field(..., description="When the thread was created")
    deduplicated: bool = Field(
        default=False,
        description="Whether the report was added to a thread already open for the same problem",
    )


class ForumPostResponse(BaseModel):
    """Response schema for a forum post."""

    id: str = Field(..., description="Forum post document ID")
    project_id: str = Field(..., description="Owning project identifier")
    number: int | None = Field(
        default=None,
        ge=1,
        description="Project-scoped forum thread number. Replies share the root thread number.",
    )
    category: str = Field(..., description="Forum category key")
    user_id: str | None = Field(
        default=None,
        description=(
            "Post author user ID. On an agent feedback thread, which QDash authors, it identifies "
            "the reporter, for rate limiting and withdrawal."
        ),
    )
    username: str = Field(..., description="Post author username")
    avatar_key: str | None = Field(default=None, description="Post author avatar preset key")
    title: str | None = Field(default=None, description="Thread title")
    content: str = Field(..., description="Markdown content")
    content_blocks: list[dict[str, Any]] = Field(
        default_factory=list,
        description="BlockNote document JSON. Source of truth for rich content; content is derived.",
    )
    parent_id: str | None = Field(default=None, description="Parent forum post ID")
    labels: list[str] = Field(
        default_factory=list,
        description="Operator labels for root threads",
    )
    assignee_username: str | None = Field(
        default=None, description="Assigned project member username"
    )
    status: ForumThreadStatus = Field(default="open", description="Thread workflow status")
    chip_id: str | None = Field(default=None, description="Linked chip ID")
    target_type: str | None = Field(default=None, description="Linked target type")
    target_id: str | None = Field(default=None, description="Linked target ID")
    cooldown_id: str | None = Field(default=None, description="Linked cool-down ID")
    task_id: str | None = Field(default=None, description="Task result this thread is about")
    task_result: ForumTaskResultSummary | None = Field(
        default=None, description="Summary of that task result, on threads and listings"
    )
    reply_count: int = Field(default=0, description="Number of replies to this thread")
    is_deleted: bool = Field(default=False, description="Whether this post is archived/deleted")
    is_ai_reply: bool = Field(default=False, description="Whether this reply was generated by AI")
    agent_feedback: AgentFeedbackSummary | None = Field(
        default=None, description="Agent feedback QDash opened this thread for"
    )
    created_at: datetime = Field(..., description="When the post was created")
    updated_at: datetime = Field(..., description="When the post was last updated")


class ListForumPostsResponse(BaseModel):
    """Paginated list of forum posts."""

    posts: list[ForumPostResponse]
    total: int
    skip: int
    limit: int


class ForumPostPaginationParams(BaseModel):
    """Page of the forum thread list."""

    skip: int = Field(default=0, ge=0, description="Number of items to skip")
    limit: int = Field(default=50, ge=1, le=200, description="Max items to return")


class ForumPostFilterParams(BaseModel):
    """Query filters of the forum thread list."""

    category: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$",
        description="Filter by category key",
    )
    label: str | None = Field(
        default=None,
        min_length=1,
        max_length=32,
        pattern=r"^[a-z0-9][a-z0-9_-]{0,31}$",
        description="Filter by thread label",
    )
    chip_id: str | None = Field(
        default=None, max_length=128, description="Filter by linked chip ID"
    )
    target_type: str | None = Field(
        default=None, pattern=r"^(qubit|coupling)$", description="Filter by linked target type"
    )
    target_id: str | None = Field(
        default=None, max_length=128, description="Filter by linked target ID"
    )
    cooldown_id: str | None = Field(
        default=None, max_length=128, description="Filter by linked cool-down ID"
    )
    task_id: str | None = Field(
        default=None, max_length=128, description="Only threads about this task result"
    )
    number: int | None = Field(
        default=None, ge=1, description="Filter by project-scoped forum thread number"
    )
    status: str | None = Field(
        default="open",
        pattern=r"^(open|investigating|identified|resolved|all)$",
        description="Filter by workflow status. Default open; 'all' lists every status.",
    )
    source: Literal["agent_feedback"] | None = Field(
        default=None,
        description="Only threads opened by this source: agent_feedback for agents' reports",
    )
    q: str | None = Field(
        default=None,
        max_length=128,
        description="Search title, content, number, target, assignee, or status",
    )
