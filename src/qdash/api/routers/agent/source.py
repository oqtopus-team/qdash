"""Agent source routes: the source trees the Agent reads, served read-only."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query

from qdash.api.dependencies import get_source_access_service
from qdash.api.lib.auth import CurrentUserDep
from qdash.api.schemas.agent_source import (
    ListSourceRootsResponse,
    SearchSourceResponse,
    SourceFileResponse,
    SourceRootResponse,
    SourceSearchMatch,
    SourceSearchParams,
)
from qdash.api.services.source_access_service import SourceAccessError, SourceAccessService

router = APIRouter()


def _source_error(exc: SourceAccessError) -> HTTPException:
    return HTTPException(status_code=exc.status, detail=str(exc))


@router.get(
    "/source/roots",
    response_model=ListSourceRootsResponse,
    summary="List the source trees the Agent can read",
    operation_id="listAgentSourceRoots",
)
def list_agent_source_roots(
    _user: CurrentUserDep,
    service: Annotated[SourceAccessService, Depends(get_source_access_service)],
) -> ListSourceRootsResponse:
    """QDash and allowlisted dependency source served read-only, with known revisions."""
    return ListSourceRootsResponse(
        roots=[
            SourceRootResponse(
                name=root.name,
                kind=root.kind,
                version=root.version,
                revision=root.revision,
                revision_source=root.revision_source,
                dirty=root.dirty,
            )
            for root in service.roots
        ],
        missing_dependencies=service.missing_dependencies(),
        execution_revision_recorded=False,
    )


@router.get(
    "/source/search",
    response_model=SearchSourceResponse,
    summary="Search the source the Agent can read",
    operation_id="searchAgentSource",
)
def search_agent_source(
    _user: CurrentUserDep,
    service: Annotated[SourceAccessService, Depends(get_source_access_service)],
    params: Annotated[SourceSearchParams, Query()],
) -> SearchSourceResponse:
    """Literal search in file contents or file paths; read-only and size-limited."""
    try:
        matches, truncated = service.search(
            params.query,
            root_name=params.root,
            path_prefix=params.path_prefix,
            mode=params.mode,
            case_sensitive=params.case_sensitive,
            limit=params.limit,
        )
    except SourceAccessError as exc:
        raise _source_error(exc) from exc
    return SearchSourceResponse(
        query=params.query,
        mode=params.mode,
        matches=[
            SourceSearchMatch(root=m.root, path=m.path, line=m.line, text=m.text) for m in matches
        ],
        truncated=truncated,
    )


@router.get(
    "/source/file",
    response_model=SourceFileResponse,
    summary="Read a line range of a source file",
    operation_id="getAgentSourceFile",
)
def get_agent_source_file(
    _user: CurrentUserDep,
    service: Annotated[SourceAccessService, Depends(get_source_access_service)],
    path: Annotated[str, Query(min_length=1, max_length=500)],
    root: Annotated[str | None, Query(max_length=100)] = None,
    start_line: Annotated[int, Query(ge=1)] = 1,
    end_line: Annotated[int | None, Query(ge=1)] = None,
) -> SourceFileResponse:
    """Read up to 400 numbered lines; without ``root`` the path is matched as a traceback prints it."""
    try:
        source = service.read(root, path, start_line=start_line, end_line=end_line)
    except SourceAccessError as exc:
        raise _source_error(exc) from exc
    revision = next((r.revision for r in service.roots if r.name == source.root), None)
    return SourceFileResponse(
        root=source.root,
        path=source.path,
        start_line=source.start_line,
        end_line=source.end_line,
        total_lines=source.total_lines,
        content=source.content,
        truncated=source.truncated,
        revision=revision,
    )
