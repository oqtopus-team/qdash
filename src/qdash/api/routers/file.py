"""File routers: raw downloads plus the config git workspace.

The workspace operations live under ``/config/files``, served by a
:class:`FileService` over the backend configuration directory and its GitHub
repository.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Annotated

from fastapi import APIRouter, Depends
from fastapi.responses import FileResponse

from qdash.api.dependencies import get_config_file_service, get_file_service
from qdash.api.lib.auth import get_current_active_user
from qdash.api.schemas.auth import User
from qdash.api.schemas.error import Detail, OperationErrorDetail
from qdash.api.schemas.file import (
    FileContentResponse,
    FileTreeNode,
    GitPullResponse,
    GitPushRequest,
    GitPushResponse,
    GitStatusResponse,
    SaveFileRequest,
    SaveFileResponse,
    ValidateFileRequest,
    ValidateFileResponse,
)
from qdash.api.services.file_service import FileService

if TYPE_CHECKING:
    from collections.abc import Callable

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get(
    "/files/raw-data",
    summary="Download file",
    operation_id="downloadFile",
    response_class=FileResponse,
)
def download_file(
    path: str,
    service: Annotated[FileService, Depends(get_file_service)],
) -> FileResponse:
    """Download a raw data file from the server.

    Parameters
    ----------
    path : str
        Path of the file as the task result lists it, relative to the calibration data root
        or absolute in older results

    Returns
    -------
    FileResponse
        The file as a downloadable response

    """
    return service.download_file(path)


@router.get(
    "/files/zip",
    summary="Download file or directory as zip",
    operation_id="downloadZipFile",
    response_class=FileResponse,
    responses={
        400: {"model": Detail, "description": "The path is outside the config directory"},
        404: {"model": Detail, "description": "The path is not found"},
        500: {"model": OperationErrorDetail, "description": "The ZIP archive could not be created"},
    },
)
def download_zip_file(
    path: str,
    service: Annotated[FileService, Depends(get_file_service)],
) -> FileResponse:
    """Download a file or directory as a ZIP archive.

    Parameters
    ----------
    path : str
        Absolute path to the file or directory to archive

    Returns
    -------
    FileResponse
        ZIP archive as a downloadable response

    """
    return service.download_zip_file(path)


def _workspace_router(
    *,
    prefix: str,
    label: str,
    operation_prefix: str,
    get_service: Callable[..., FileService],
) -> APIRouter:
    """Build the browse/edit/git routes of one workspace."""
    # Dependencies go in defaults, not ``Annotated`` aliases: annotations are
    # strings here and FastAPI cannot resolve a closure-local alias.
    workspace = APIRouter()
    service_dep = Depends(get_service)
    user_dep = Depends(get_current_active_user)
    title = label.capitalize()

    @workspace.get(
        f"{prefix}/tree",
        summary=f"Get file tree of the {label} directory",
        operation_id=f"get{operation_prefix}FileTree",
        response_model=list[FileTreeNode],
    )
    def get_file_tree(service: FileService = service_dep) -> list[FileTreeNode]:
        return service.get_file_tree()

    @workspace.get(
        f"{prefix}/content",
        summary=f"Get {label} file content for editing",
        operation_id=f"get{operation_prefix}FileContent",
        responses={
            400: {"model": Detail, "description": "The path is invalid or not a text file"},
            404: {"model": Detail, "description": "The file is not found"},
            500: {"model": OperationErrorDetail, "description": "The file could not be read"},
        },
    )
    def get_file_content(path: str, service: FileService = service_dep) -> FileContentResponse:
        return service.get_file_content(path)

    @workspace.get(
        f"{prefix}/image",
        summary=f"Get an image from the {label} directory",
        operation_id=f"get{operation_prefix}FileImage",
        response_class=FileResponse,
        responses={
            200: {"content": {"image/*": {"schema": {"type": "string", "format": "binary"}}}}
        },
    )
    def get_file_image(path: str, service: FileService = service_dep) -> FileResponse:
        # Images referenced from Markdown, for the preview.
        return service.get_image(path)

    @workspace.put(
        f"{prefix}/content",
        summary=f"Save {label} file content",
        operation_id=f"save{operation_prefix}FileContent",
        responses={
            400: {"model": Detail, "description": "The path is outside the workspace"},
            409: {
                "model": Detail,
                "description": "A calibration run or another writer is using the files; retry",
            },
            500: {
                "model": OperationErrorDetail,
                "description": "The file could not be saved or applying the save failed",
            },
        },
    )
    def save_file_content(
        request: SaveFileRequest, _current_user: User = user_dep, service: FileService = service_dep
    ) -> SaveFileResponse:
        return service.save_file_content(request.path, request.content)

    @workspace.post(
        f"{prefix}/validate",
        summary="Validate file content (YAML/JSON)",
        operation_id=f"validate{operation_prefix}FileContent",
        response_model_exclude_unset=True,
        responses={
            400: {"model": Detail, "description": "The file type is not supported"},
            500: {"model": OperationErrorDetail, "description": "The content could not be checked"},
        },
    )
    def validate_file_content(
        request: ValidateFileRequest, service: FileService = service_dep
    ) -> ValidateFileResponse:
        return service.validate_file_content(request.content, request.file_type)

    @workspace.get(
        f"{prefix}/git/status",
        summary=f"Get Git status of the {label} directory",
        operation_id=f"get{operation_prefix}GitStatus",
        response_model_exclude_unset=True,
        responses={
            404: {"model": Detail, "description": "The workspace directory is not found"},
            500: {"model": OperationErrorDetail, "description": "The Git status could not be read"},
        },
    )
    def get_git_status(service: FileService = service_dep) -> GitStatusResponse:
        return service.get_git_status()

    @workspace.post(
        f"{prefix}/git/pull",
        summary=f"Pull the latest {label} from its Git repository",
        operation_id=f"gitPull{title}",
        responses={
            409: {
                "model": Detail,
                "description": "A calibration run or another writer is using the files; retry",
            },
            500: {
                "model": OperationErrorDetail,
                "description": "The repository is not configured or could not be pulled",
            },
        },
    )
    def git_pull(
        _current_user: User = user_dep, service: FileService = service_dep
    ) -> GitPullResponse:
        return service.git_pull_config()

    @workspace.post(
        f"{prefix}/git/push",
        summary=f"Open a pull request with the {label} changes",
        operation_id=f"gitPush{title}",
        response_model_exclude_unset=True,
        responses={
            500: {
                "model": OperationErrorDetail,
                "description": (
                    "The repository is not configured, or the changes could not be pushed or "
                    "opened as a pull request"
                ),
            },
        },
    )
    def git_push(
        request: GitPushRequest, _current_user: User = user_dep, service: FileService = service_dep
    ) -> GitPushResponse:
        return service.git_push_config(request.commit_message)

    return workspace


# Backend configuration directory: operation ids unchanged from when it was the only
# workspace. The optional ``backend`` query parameter selects another backend's tree.
router.include_router(
    _workspace_router(
        prefix="/config/files",
        label="config",
        operation_prefix="",
        get_service=get_config_file_service,
    )
)
