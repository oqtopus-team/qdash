"""Concurrency limits for CPU- and memory-heavy API routes.

A ``Depends(..., max_concurrency=n)`` object owns one limit, so every route that should share
a limit reuses the same ``Annotated`` alias below. The dependencies yield, which keeps the slot
held until the route function returns (``scope="function"``) rather than only while the
dependency itself runs, and releases it before a response body streams. Each
worker process and event loop has its own limit.
"""

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends

# Report and figure rendering (matplotlib, reportlab, plotly/kaleido) holds a worker thread
# and tens of MB for seconds; more parallel renders only queue on the thread pool and memory.
HEAVY_RENDER_MAX_CONCURRENCY = 4


async def _heavy_render_slot() -> AsyncIterator[None]:
    """Hold one heavy-render slot for the duration of the route function."""
    yield


HeavyRenderSlot = Annotated[
    None,
    Depends(
        _heavy_render_slot,
        scope="function",
        max_concurrency=HEAVY_RENDER_MAX_CONCURRENCY,
    ),
]
