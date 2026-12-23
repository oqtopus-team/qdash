"""Admin schemas for user and project management."""

from datetime import datetime

from pydantic import BaseModel, Field

from qdash.datamodel.project import ProjectRole
from qdash.datamodel.user import SystemRole, Username


class UserListItem(BaseModel):
    """User summary for admin list view."""

    user_id: str
    username: str
    display_name: str | None = None
    organization: str | None = None
    avatar_key: str | None = None
    disabled: bool = False
    system_role: SystemRole = SystemRole.USER
    can_create_projects: bool = False
    default_project_id: str | None = None
    must_change_password: bool = False


class ProjectListItem(BaseModel):
    """Project summary for admin list view."""

    project_id: str
    name: str
    owner_user_id: str
    owner_username: str
    description: str | None = None
    member_count: int = 0
    created_at: datetime | None = None


class ProjectListResponse(BaseModel):
    """Response containing list of all projects."""

    projects: list[ProjectListItem]
    total: int


class UserListResponse(BaseModel):
    """Response containing list of users."""

    users: list[UserListItem]
    total: int


class UpdateUserRequest(BaseModel):
    """Request to update user settings (admin only)."""

    display_name: str | None = None
    organization: str | None = None
    avatar_key: str | None = None
    disabled: bool | None = None
    system_role: SystemRole | None = None
    can_create_projects: bool | None = Field(
        default=None, description="Allow or deny the user creating projects they own"
    )


class UserDetailResponse(BaseModel):
    """Detailed user response for admin view."""

    user_id: str
    username: str
    display_name: str | None = None
    organization: str | None = None
    avatar_key: str | None = None
    disabled: bool = False
    system_role: SystemRole = SystemRole.USER
    can_create_projects: bool = False
    default_project_id: str | None = None
    must_change_password: bool = False
    created_at: datetime | None = None
    updated_at: datetime | None = None


class ConfigReloadResponse(BaseModel):
    """Response model for config cache reload."""

    cleared: list[str] = Field(
        default_factory=list,
        description="Configuration files whose cached contents the API reads again",
    )
    restart_required: list[str] = Field(
        default_factory=list,
        description=(
            "Configuration files a reload does not apply; restart the API and the workflow "
            "workers after changing them"
        ),
    )
    message: str = Field(default="", description="What the reload applied and what it did not")


# --- Member Management ---


class MemberItem(BaseModel):
    """Member info for admin view."""

    user_id: str
    username: str
    display_name: str | None = None
    organization: str | None = None
    avatar_key: str | None = None
    role: ProjectRole
    status: str = "active"


class MemberListResponse(BaseModel):
    """Response containing list of project members."""

    members: list[MemberItem]
    total: int


class AddMemberRequest(BaseModel):
    """Request to add a member to a project."""

    username: Username
    role: ProjectRole = ProjectRole.VIEWER


# --- Bulk User Import ---


class BulkUserImportResult(BaseModel):
    """Result for a single row in a bulk user import."""

    row_number: int
    username: str
    display_name: str | None = None
    organization: str | None = None
    system_role: SystemRole = SystemRole.USER
    initial_password: str | None = None
    status: str
    message: str | None = None


class BulkUserImportResponse(BaseModel):
    """Response for bulk user import."""

    results: list[BulkUserImportResult]
    created: int
    skipped: int
    failed: int
    total: int


# --- Execution Locks ---


class AdminExecutionLockClaim(BaseModel):
    """One hardware-resource claim held on a project's execution lock."""

    execution_id: str | None = None
    chip_id: str = ""
    resources: list[str] = Field(default_factory=list)
    exclusive: bool = False
    claimed_at: datetime | None = None


class AdminOpenExecution(BaseModel):
    """An execution of a locked project that is still open."""

    execution_id: str
    name: str
    chip_id: str
    status: str
    start_at: datetime | None = None
    flow_run_id: str | None = None


class AdminExecutionLockItem(BaseModel):
    """A project's execution lock, with its claims and open executions."""

    project_id: str
    project_name: str | None = None
    locked: bool
    execution_id: str | None = Field(
        default=None, description="Top-level lock owner, set by legacy project-wide locks"
    )
    updated_at: datetime | None = None
    claims: list[AdminExecutionLockClaim] = Field(default_factory=list)
    open_executions: list[AdminOpenExecution] = Field(default_factory=list)


class AdminExecutionLockListResponse(BaseModel):
    """Execution locks that are held or still carry claims."""

    locks: list[AdminExecutionLockItem]
    total: int


class ReconcileExecutionLockResponse(BaseModel):
    """A project's execution lock state after reconciliation against Prefect."""

    project_id: str
    locked: bool
    remaining_claim_count: int


class ForceReleaseExecutionLockRequest(BaseModel):
    """Release one claim owner, or the whole project lock when omitted."""

    execution_id: str | None = Field(
        default=None,
        description="Claim owner to release; omit to release every claim on the project",
    )


class ForceReleaseExecutionLockResponse(BaseModel):
    """Outcome of a force release of an execution lock."""

    project_id: str
    released: bool
    cancelled_flow_run_ids: list[str] = Field(default_factory=list)
    closed_execution_ids: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
