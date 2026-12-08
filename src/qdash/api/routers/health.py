"""Liveness probe for container healthchecks."""

from __future__ import annotations

from fastapi import APIRouter

router = APIRouter()


@router.get("/health", include_in_schema=False)
def health() -> dict[str, str]:
    """Answer without authentication or database access, so a probe sees only the server."""
    return {"status": "ok"}
