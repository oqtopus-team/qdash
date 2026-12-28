"""FastAPI exception handling of :class:`AppError` failures and of invalid requests."""

from __future__ import annotations

import logging
import math
from typing import TYPE_CHECKING, Any

from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from qdash.api.lib.errors import AppError, OperationFailedError

if TYPE_CHECKING:
    from fastapi import FastAPI, Request

logger = logging.getLogger(__name__)


def _json_safe(value: Any) -> Any:
    """*value*, made of JSON types, with each NaN and infinity as text, which JSON has no number for."""
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, dict):
        return {key: _json_safe(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_json_safe(item) for item in value]
    return value


def register_error_handlers(app: FastAPI) -> None:
    """Install the FastAPI exception handlers for :class:`AppError` and invalid requests."""

    @app.exception_handler(RequestValidationError)
    async def handle_invalid_request(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        # FastAPI's own handler fails on a NaN or infinity, which an error quotes as its input:
        # the body's 1e9999 is valid JSON and parses to infinity.
        return JSONResponse(
            status_code=422, content={"detail": _json_safe(jsonable_encoder(exc.errors()))}
        )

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
