"""Schemas for project management API."""

from datetime import datetime

from pydantic import BaseModel, Field

from qdash.datamodel.project import ProjectRole
from qdash.datamodel.user import USERNAME_PATTERN_DESCRIPTION, Username


class ProjectCreate(BaseModel):
    """Request schema for creating a new project."""

    name: str = Field(
        ...,
        min_length=1,
        max_length=100,
        pattern=r"\S",
        description="Project display name",
    )
    description: str | None = Field(None, max_length=500, description="Project description")
    tags: list[str] = Field(default_factory=list, description="Project tags")


class ProjectUpdate(BaseModel):
    """Request schema for updating a project."""

    name: str | None = Field(
        None, min_length=1, max_length=100, pattern=r"\S", description="Project display name"
    )
    description: str | None = Field(None, max_length=500, description="Project description")
    tags: list[str] | None = Field(None, description="Project tags")
    default_role: ProjectRole | None = Field(None, description="Default role for new members")


class ProjectResponse(BaseModel):
    """Response schema for project information."""

    project_id: str
    owner_user_id: str
    owner_username: str
    name: str
    description: str | None
    tags: list[str]
    default_role: ProjectRole
    role: ProjectRole | None = Field(
        default=None,
        description="The requesting user's role in the project, when the response is for them",
    )
    created_at: datetime
    updated_at: datetime


class ProjectListResponse(BaseModel):
    """Response schema for listing projects."""

    projects: list[ProjectResponse]
    total: int


class MemberInvite(BaseModel):
    """Request schema for inviting a member."""

    username: Username = Field(..., description=USERNAME_PATTERN_DESCRIPTION)
    role: ProjectRole = Field(default=ProjectRole.VIEWER, description="Role to assign")


class MemberUpdate(BaseModel):
    """Request schema for updating a member's role."""

    role: ProjectRole = Field(..., description="New role for the member")


class MemberResponse(BaseModel):
    """Response schema for project membership."""

    project_id: str
    user_id: str
    username: str
    display_name: str | None = None
    organization: str | None = None
    avatar_key: str | None = None
    role: ProjectRole
    status: str
    invited_by_user_id: str | None = None
    invited_by: str | None
    last_accessed_at: datetime | None


class MemberListResponse(BaseModel):
    """Response schema for listing project members."""

    members: list[MemberResponse]
    total: int
