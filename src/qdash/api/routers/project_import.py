"""Selective cross-project import and calibration archive API router.

Imports pull chip metadata and calibration parameters one way into the destination project in
the path, which the caller must be able to edit. The source is a project of this deployment
the caller can view, or an uploaded archive exported from any deployment. A source is never
written.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, Query, Response, UploadFile, status
from pydantic import ValidationError as PydanticValidationError

from qdash.api.dependencies.aliases import ProjectImportServiceDep
from qdash.api.lib.errors import ValidationError
from qdash.api.lib.project import (
    ProjectContext,
    get_project_context_editor_from_path,
    get_project_context_from_path,
    require_viewable_source_project,
)
from qdash.api.lib.request_limits import MULTIPART_OVERHEAD_BYTES
from qdash.api.schemas.project_import import (
    ProjectArchiveImportApplyRequest,
    ProjectArchiveImportOptions,
    ProjectArchiveImportPreviewResponse,
    ProjectExportRequest,
    ProjectImportApplyRequest,
    ProjectImportListResponse,
    ProjectImportPreviewResponse,
    ProjectImportRecordResponse,
    ProjectImportRequest,
)
from qdash.api.services.project_import.archive import MAX_ARCHIVE_BYTES

router = APIRouter(
    prefix="/projects",
    responses={404: {"description": "Not found"}},
)


def _require_source_access(ctx: ProjectContext, request: ProjectImportRequest) -> None:
    require_viewable_source_project(request.source_project_id, ctx.user)


def _archive_options(
    options: Annotated[
        str | None,
        Form(description="JSON-encoded ProjectArchiveImportOptions; defaults when omitted"),
    ] = None,
) -> ProjectArchiveImportOptions:
    """Parse the options part of a multipart upload."""
    if options is None or not options.strip():
        return ProjectArchiveImportOptions()
    try:
        return ProjectArchiveImportOptions.model_validate_json(options)
    except PydanticValidationError as exc:
        error = exc.errors(include_url=False, include_input=False, include_context=False)[0]
        location = ".".join(["options", *(str(part) for part in error["loc"])])
        raise ValidationError(f"{location}: {error['msg']}", status_code=422) from exc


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


@router.post(
    "/{project_id}/exports/calibration",
    summary="Export a chip's calibration data as an archive",
    operation_id="exportProjectCalibration",
    response_class=Response,
    responses={
        200: {
            "description": "The calibration archive",
            "content": {"application/zip": {"schema": {"type": "string", "format": "binary"}}},
        }
    },
)
def export_project_calibration(
    request: ProjectExportRequest,
    ctx: Annotated[ProjectContext, Depends(get_project_context_from_path)],
    service: ProjectImportServiceDep,
) -> Response:
    """Download a ZIP file another QDash deployment can import.

    Holds one chip's size, topology, and selected current calibration parameters, and no
    users, roles, configuration, or history. The project is only read.
    """
    filename, content = service.export_calibration_archive(
        project_id=ctx.project_id, request=request
    )
    return Response(
        content=content,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post(
    "/{project_id}/imports/archive/preview",
    summary="Upload a calibration archive and preview its import",
    operation_id="previewProjectArchiveImport",
    # An archive slightly over the limit still gets the service's explanation; a far larger
    # body is refused before it is buffered.
    max_body_size=MAX_ARCHIVE_BYTES + MULTIPART_OVERHEAD_BYTES,
)
def preview_project_archive_import(
    file: Annotated[UploadFile, File(description="Archive written by a calibration export")],
    options: Annotated[ProjectArchiveImportOptions, Depends(_archive_options)],
    ctx: Annotated[ProjectContext, Depends(get_project_context_editor_from_path)],
    service: ProjectImportServiceDep,
) -> ProjectArchiveImportPreviewResponse:
    """Validate and stage an archive, and classify each selected item; no data is imported.

    The returned ``archive_id`` lets the same user preview the archive again or import it for
    30 minutes. Requires editor access to the destination project.
    """
    return service.preview_archive(
        destination_project_id=ctx.project_id,
        stream=file.file,
        filename=file.filename or "",
        options=options,
        actor=ctx.user.username,
        actor_user_id=ctx.user.user_id,
    )


@router.post(
    "/{project_id}/imports/archive/preview/{archive_id}",
    summary="Preview a staged calibration archive with other options",
    operation_id="repreviewProjectArchiveImport",
)
def repreview_project_archive_import(
    archive_id: str,
    options: ProjectArchiveImportOptions,
    ctx: Annotated[ProjectContext, Depends(get_project_context_editor_from_path)],
    service: ProjectImportServiceDep,
) -> ProjectArchiveImportPreviewResponse:
    """Preview an archive the caller uploaded earlier without uploading it again."""
    return service.repreview_archive(
        destination_project_id=ctx.project_id,
        archive_id=archive_id,
        options=options,
        actor=ctx.user.username,
        actor_user_id=ctx.user.user_id,
    )


@router.post(
    "/{project_id}/imports/archive/apply",
    status_code=status.HTTP_201_CREATED,
    summary="Import from a staged calibration archive",
    operation_id="applyProjectArchiveImport",
)
def apply_project_archive_import(
    request: ProjectArchiveImportApplyRequest,
    ctx: Annotated[ProjectContext, Depends(get_project_context_editor_from_path)],
    service: ProjectImportServiceDep,
) -> ProjectImportRecordResponse:
    """Import the selected items of an archive the caller uploaded, then discard the archive.

    Conflicts, the ``preview_token``, and concurrent imports are handled as for an import from
    a local project.
    """
    return service.apply_archive(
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
