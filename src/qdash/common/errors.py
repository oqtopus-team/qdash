"""Framework-independent application errors.

Services raise an :class:`AppError` subclass instead of ``fastapi.HTTPException``, so they do
not depend on the web framework. Each subclass names an expected failure and carries the HTTP
status and the body that an HTTP boundary, :mod:`qdash.api.app.error_handlers`, returns.
:mod:`qdash.api.lib.errors` re-exports these classes for API code.

A service raises :class:`OperationFailedError` from the underlying exception when an
operation fails for a reason the client cannot fix. The exception handler logs the
traceback once, under an opaque error ID, and returns only the operation's public message,
its code and that ID, so the response never carries raw exception text.

This module does not import FastAPI or Starlette; keep web-framework code out of it.
"""

from __future__ import annotations

import uuid
from typing import ClassVar

from typing_extensions import override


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

    def to_response_body(self) -> dict[str, str]:
        """Return the public JSON body of the error response."""
        return {"detail": self.detail}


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


class RateLimitedError(AppError):
    """The caller exceeded a request quota."""

    default_status_code = 429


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

    @override
    def to_response_body(self) -> dict[str, str]:
        """Return the public message, the operation code, and the logged error ID."""
        return {"detail": self.message, "code": self.code, "error_id": self.error_id}
