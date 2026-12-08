"""Framework-independent application errors and the handlers that turn them into responses.

Services raise an :class:`AppError` subclass instead of ``fastapi.HTTPException``, so they do
not depend on the web framework. Each subclass names an expected failure and carries the HTTP
status the handler returns with ``{"detail": ...}``.

A service raises :class:`OperationFailedError` from the underlying exception when an
operation fails for a reason the client cannot fix. The exception handler logs the
traceback once, under an opaque error ID, and returns only the operation's public message,
its code and that ID, so the response never carries raw exception text.
"""

from __future__ import annotations

import logging
import uuid
from typing import TYPE_CHECKING, ClassVar

from fastapi.responses import JSONResponse

if TYPE_CHECKING:
    from fastapi import FastAPI, Request

logger = logging.getLogger(__name__)


class AppError(Exception):
    """An expected failure with the HTTP status and public ``detail`` of its response.

    Subclasses set ``default_status_code``. ``detail`` is returned to the client as is, so
    it must not carry credentials, internal paths, or raw exception text.
    """

    default_status_code: ClassVar[int] = 500

    def __init__(
        self,
        detail: str,
        *,
        status_code: int | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        """Create the error.

        Parameters
        ----------
        detail : str
            Public message returned in the response ``detail`` field.
        status_code : int | None
            HTTP status of the response; defaults to the class's ``default_status_code``.
        headers : dict[str, str] | None
            Extra response headers, such as ``Retry-After``.

        """
        super().__init__(detail)
        self.detail = detail
        self.status_code = self.default_status_code if status_code is None else status_code
        self.headers = headers


class ValidationError(AppError):
    """The request breaks a domain rule or names an invalid field combination."""

    default_status_code = 400


class AuthenticationError(AppError):
    """Credentials are missing or invalid."""

    default_status_code = 401


class PermissionDeniedError(AppError):
    """The caller lacks permission for the operation."""

    default_status_code = 403


class NotFoundError(AppError):
    """The resource does not exist in the caller's scope."""

    default_status_code = 404


class ConflictError(AppError):
    """The resource or reservation state conflicts with the request."""

    default_status_code = 409


class PayloadTooLargeError(AppError):
    """The requested or submitted content exceeds a size limit."""

    default_status_code = 413


class ExternalDependencyError(AppError):
    """A required service is unavailable (503) or answered invalidly (502)."""

    default_status_code = 503


class OperationFailedError(AppError):
    """An operation failed unexpectedly; the cause stays in the server log.

    ``detail`` holds only the public message.
    """

    def __init__(self, *, code: str, message: str, status_code: int = 500) -> None:
        """Create the error with a new opaque ID.

        Parameters
        ----------
        code : str
            Stable machine-readable code of the failed operation, e.g. ``file_read_failed``.
        message : str
            Public message naming the operation; never include exception text or paths.
        status_code : int
            HTTP status of the response, a 5xx status.

        """
        super().__init__(message, status_code=status_code)
        self.code = code
        self.message = message
        self.error_id = uuid.uuid4().hex


async def _handle_operation_failed(request: Request, exc: Exception) -> JSONResponse:
    """Log the failure with its traceback and return the public error body."""
    if not isinstance(exc, OperationFailedError):  # pragma: no cover - registered for the type
        raise exc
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
        content={"detail": exc.message, "code": exc.code, "error_id": exc.error_id},
    )


async def _handle_app_error(_request: Request, exc: Exception) -> JSONResponse:
    """Return the public ``detail`` of an expected error without logging a traceback."""
    if not isinstance(exc, AppError):  # pragma: no cover - registered for the type
        raise exc
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.detail},
        headers=exc.headers,
    )


def register_error_handlers(app: FastAPI) -> None:
    """Install the handlers that report :class:`AppError` responses."""
    app.add_exception_handler(OperationFailedError, _handle_operation_failed)
    app.add_exception_handler(AppError, _handle_app_error)
