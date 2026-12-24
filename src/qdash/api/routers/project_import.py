"""Selective cross-project import API router.

Imports pull chip metadata and calibration parameters one way, from a source project the
caller can view into the destination project in the path, which the caller must be able to
edit. The source project is never written.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Query, status

from qdash.api.dependencies.aliases import ProjectImportServiceDep
from qdash.api.lib.project import (
    ProjectContext,
    get_project_context_editor_from_path,
    get_project_context_from_path,
    require_viewable_source_project,
)
from qdash.api.schemas.project_import import (
    ProjectImportApplyRequest,
    ProjectImportListResponse,
    ProjectImportPreviewResponse,
    ProjectImportRecordResponse,
    ProjectImportRequest,
)

router = APIRouter(
    prefix="/projects",
    responses={404: {"description": "Not found"}},
)


def _require_source_access(ctx: ProjectContext, request: ProjectImportRequest) -> None:
    require_viewable_source_project(request.source_project_id, ctx.user)


@router.post(
    "/{project_id}/imports/preview",
    summary="Preview an import from another project",
    operation_id="previewProjectImport",
)
def preview_project_import(
    request: ProjectImportRequest,
    ctx: Annotated[ProjectContext, Depends(get_project_context_editor_from_path)],
    service: ProjectImportServiceDep,
) -> ProjectImportPreviewResponse:
    """Classify each selected item as import, unchanged, conflict, or missing; writes nothing.

    Requires editor access to the destination project and viewer access to the source.
    """
    _require_source_access(ctx, request)
    return service.preview(destination_project_id=ctx.project_id, request=request)


@router.post(
    "/{project_id}/imports/apply",
    status_code=status.HTTP_201_CREATED,
    summary="Import from another project",
    operation_id="applyProjectImport",
)
def apply_project_import(
    request: ProjectImportApplyRequest,
    ctx: Annotated[ProjectContext, Depends(get_project_context_editor_from_path)],
    service: ProjectImportServiceDep,
) -> ProjectImportRecordResponse:
    """Import the selected items and return the recorded audit entry.

    Conflicting destination values are replaced only with the ``overwrite`` policy. With a
    ``preview_token``, an import whose source or destination changed since that preview is
    refused with 409, as is an import into a chip another import is writing. Writes go to the
    destination calibration database only, never to backend files or hardware.
    """
    _require_source_access(ctx, request)
    return service.apply(
        destination_project_id=ctx.project_id,
        request=request,
        actor=ctx.user.username,
        actor_user_id=ctx.user.user_id,
    )


@router.get(
    "/{project_id}/imports",
    summary="List recent imports into a project",
    operation_id="listProjectImports",
)
def list_project_imports(
    ctx: Annotated[ProjectContext, Depends(get_project_context_from_path)],
    service: ProjectImportServiceDep,
    limit: Annotated[int, Query(ge=1, le=200, description="Maximum records to return")] = 50,
) -> ProjectImportListResponse:
    """List the project's import audit records, newest first."""
    return service.list_imports(project_id=ctx.project_id, limit=limit)


@router.get(
    "/{project_id}/imports/{import_id}",
    summary="Get an import record",
    operation_id="getProjectImport",
)
def get_project_import(
    import_id: str,
    ctx: Annotated[ProjectContext, Depends(get_project_context_from_path)],
    service: ProjectImportServiceDep,
) -> ProjectImportRecordResponse:
    """Get one import audit record with its applied and skipped items."""
    return service.get_import(project_id=ctx.project_id, import_id=import_id)
