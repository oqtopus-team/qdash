"""Cryostat router."""

from __future__ import annotations

import logging

from fastapi import APIRouter

from qdash.api.dependencies.aliases import CryostatServiceDep
from qdash.api.lib.project import EditorProjectContextDep, ProjectContextDep
from qdash.api.schemas.cryostat import (
    CryostatCreateRequest,
    CryostatResponse,
    CryostatUpdateRequest,
    ListCryostatsResponse,
)
from qdash.api.schemas.success import SuccessResponse

router = APIRouter()
logger = logging.getLogger(__name__)


@router.get(
    "/cryostats",
    summary="List all cryostats",
    operation_id="listCryostats",
    response_model=ListCryostatsResponse,
)
def list_cryostats(
    ctx: ProjectContextDep,
    service: CryostatServiceDep,
) -> ListCryostatsResponse:
    return service.list_all(project_id=ctx.project_id)


@router.get(
    "/cryostats/{cryo_id}",
    summary="Get a cryostat by id",
    operation_id="getCryostat",
    response_model=CryostatResponse,
)
def get_cryostat(
    cryo_id: str,
    ctx: ProjectContextDep,
    service: CryostatServiceDep,
) -> CryostatResponse:
    return service.get(project_id=ctx.project_id, cryo_id=cryo_id)


@router.post(
    "/cryostats",
    summary="Create a cryostat",
    operation_id="createCryostat",
    response_model=CryostatResponse,
    status_code=201,
)
def create_cryostat(
    body: CryostatCreateRequest,
    ctx: EditorProjectContextDep,
    service: CryostatServiceDep,
) -> CryostatResponse:
    return service.create(project_id=ctx.project_id, body=body)


@router.patch(
    "/cryostats/{cryo_id}",
    summary="Update a cryostat",
    operation_id="updateCryostat",
    response_model=CryostatResponse,
)
def update_cryostat(
    cryo_id: str,
    body: CryostatUpdateRequest,
    ctx: EditorProjectContextDep,
    service: CryostatServiceDep,
) -> CryostatResponse:
    return service.update(project_id=ctx.project_id, cryo_id=cryo_id, body=body)


@router.delete(
    "/cryostats/{cryo_id}",
    summary="Delete a cryostat",
    operation_id="deleteCryostat",
    response_model=SuccessResponse,
)
def delete_cryostat(
    cryo_id: str,
    ctx: EditorProjectContextDep,
    service: CryostatServiceDep,
) -> SuccessResponse:
    return service.delete(project_id=ctx.project_id, cryo_id=cryo_id)
