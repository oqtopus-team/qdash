"""Liveness probe for container healthchecks."""

from __future__ import annotations

from fastapi import APIRouter

from qdash.api.schemas.health import HealthResponse

router = APIRouter()


@router.get("/health", include_in_schema=False)
def health() -> HealthResponse:
    """Answer without authentication or database access, so a probe sees only the server."""
    return HealthResponse(status="ok")
