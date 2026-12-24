"""Agent API router: configuration, chats (general and about a task result), sessions.

Each module registers its routes on its own router; they are included here in the
order the OpenAPI document lists them.
"""

from fastapi import APIRouter

from qdash.api.routers.agent import chat, context, preferences, sessions, shares, source

router = APIRouter()
router.include_router(chat.router)
router.include_router(sessions.router)
router.include_router(context.router)
router.include_router(shares.router)
router.include_router(source.router)
router.include_router(preferences.router)

public_router = APIRouter()
public_router.include_router(chat.public_router)

__all__ = ["public_router", "router"]
