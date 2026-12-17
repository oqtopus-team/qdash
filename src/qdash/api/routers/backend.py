"""Backend router for QDash API."""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends

from qdash.api.dependencies import get_backend_service
from qdash.api.lib.project import ProjectContextDep
from qdash.api.schemas.backend import ListBackendsResponse
from qdash.api.services.backend_service import BackendService

router = APIRouter()
logger = logging.getLogger(__name__)


@router.get(
    "/backends",
    summary="List all backends",
    description=(
        "List the backends the deployment configures or its enabled plugins provide, then "
        "the backend records stored only for the current project"
    ),
    operation_id="listBackends",
)
def list_backends(
    ctx: ProjectContextDep,
    backend_service: Annotated[BackendService, Depends(get_backend_service)],
) -> ListBackendsResponse:
    """List the backends available to the current project, deduplicated by name."""
    logger.info("User %s is listing backends for project %s.", ctx.user.username, ctx.project_id)
    return backend_service.list_backends(ctx.project_id)
