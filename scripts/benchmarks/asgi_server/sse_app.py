"""The QDash API with one synthetic event stream, for the SSE check only.

The real streams need an Agent Runtime and a model. This one answers as they do (the same media
type and ``Cache-Control``) through the same middleware, but outside production code. Each event
carries the time it was sent, and the end of each stream is recorded in ``QDASH_BENCH_EVENTS``.
"""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path
from typing import TYPE_CHECKING

from fastapi import FastAPI, Query
from fastapi.responses import StreamingResponse

import qdash.api.app as api

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from starlette.types import ASGIApp

STREAM_PATH = "/bench/stream"
EVENTS_ENV = "QDASH_BENCH_EVENTS"

_create_api = api.create_app


def _record(outcome: str) -> None:
    with Path(os.environ[EVENTS_ENV]).open("a", encoding="utf-8") as events:
        events.write(f"{outcome}\n")


async def _events(count: int, interval: float) -> AsyncGenerator[str, None]:
    outcome = "cancelled"
    try:
        for index in range(count):
            yield f"data: {index} {time.time()}\n\n"
            await asyncio.sleep(interval)
        outcome = "completed"
    finally:
        _record(outcome)


def create_app() -> FastAPI:
    app = _create_api()

    @app.get(STREAM_PATH, tags=["benchmark"])
    async def stream(count: int = Query(ge=1), interval: float = Query(gt=0)) -> StreamingResponse:
        return StreamingResponse(
            _events(count, interval),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
        )

    return app


def create_granian_app() -> ASGIApp:
    """The factory of ``qdash server start --server granian`` around :func:`create_app`."""
    from qdash.runtime.granian_app import create_granian_app as wrap

    api.create_app = create_app
    return wrap()


def __getattr__(name: str) -> FastAPI:
    # Built only for uvicorn and gunicorn, which load ``sse_app:app``.
    if name == "app":
        return create_app()
    raise AttributeError(name)
