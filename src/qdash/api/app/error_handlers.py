"""FastAPI exception handling for framework-independent :class:`AppError` failures."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from fastapi.responses import JSONResponse

from qdash.api.lib.errors import AppError, OperationFailedError

if TYPE_CHECKING:
    from fastapi import FastAPI, Request

logger = logging.getLogger(__name__)


def register_error_handlers(app: FastAPI) -> None:
    """Install the FastAPI exception handler for :class:`AppError`."""

    @app.exception_handler(AppError)
    async def handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        # Expected errors carry their public detail only; unexpected operation failures
        # also log the traceback once under the error ID returned to the client.
        if isinstance(exc, OperationFailedError):
            logger.error(
                "Operation failed: %s %s code=%s error_id=%s",
                request.method,
                request.url.path,
                exc.code,
                exc.error_id,
                exc_info=exc,
                extra={"error_id": exc.error_id, "error_code": exc.code},
            )
        return JSONResponse(
            status_code=exc.status_code,
            content=exc.to_response_body(),
            headers=exc.headers,
        )
