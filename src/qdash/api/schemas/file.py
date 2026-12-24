"""Schema definitions for file router."""

from pydantic import BaseModel


class FileTreeNode(BaseModel):
    """File tree node model."""

    name: str
    path: str
    type: str  # "file" or "directory"
    children: list["FileTreeNode"] | None = None


class SaveFileRequest(BaseModel):
    """Request model for saving file content."""

    path: str  # Relative path from CONFIG_BASE_PATH (e.g., "64Qv2/config/chip.yaml")
    content: str


class ValidateFileRequest(BaseModel):
    """Request model for validating file content."""

    content: str
    file_type: str  # "yaml" or "json"


class GitPushRequest(BaseModel):
    """Request model for Git push operation."""

    commit_message: str = "Update files from UI"


class FileContentResponse(BaseModel):
    """A workspace text file and what its content was at the last commit."""

    content: str
    base_content: str
    is_saved_change: bool
    path: str
    name: str
    size: int
    modified: str


class SaveFileResponse(BaseModel):
    """Result of saving a workspace file."""

    message: str
    path: str


class ValidateFileResponse(BaseModel):
    """Whether YAML or JSON content parses; ``error`` is present only when it does not."""

    valid: bool
    message: str
    error: str | None = None


class GitStatusResponse(BaseModel):
    """Git status of a workspace.

    Outside a Git repository only ``is_git_repo`` and ``message`` are present; inside one,
    every field but ``message``.
    """

    is_git_repo: bool
    message: str | None = None
    branch: str | None = None
    commit: str | None = None
    commit_message: str | None = None
    is_dirty: bool | None = None
    changed_files: list[str] | None = None
    untracked_files: list[str] | None = None
    has_remote_updates: bool | None = None


class GitPullResponse(BaseModel):
    """Result of pulling a workspace from its Git repository."""

    success: bool
    commit: str
    commit_message: str
    message: str


class GitPushResponse(BaseModel):
    """Result of opening a pull request with the workspace changes.

    With nothing to commit, ``commit`` is null and the pull request fields are absent.
    """

    success: bool
    message: str
    commit: str | None
    commit_message: str | None = None
    pr_url: str | None = None
    pr_number: int | None = None
    branch: str | None = None
