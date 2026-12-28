"""Framework-independent application errors for API code.

The classes live in :mod:`qdash.common.errors`, so workflow services can raise them without
depending on :mod:`qdash.api`; this module re-exports them for API services and routers.
:mod:`qdash.api.app.error_handlers` turns them into HTTP responses.

This module does not import FastAPI or Starlette; keep web-framework code out of it.
"""

from __future__ import annotations

from qdash.common.errors import (
    AppError,
    AuthenticationError,
    ConflictError,
    ExternalDependencyError,
    NotFoundError,
    OperationFailedError,
    PayloadTooLargeError,
    PermissionDeniedError,
    RateLimitedError,
    ValidationError,
)

__all__ = [
    "AppError",
    "AuthenticationError",
    "ConflictError",
    "ExternalDependencyError",
    "NotFoundError",
    "OperationFailedError",
    "PayloadTooLargeError",
    "PermissionDeniedError",
    "RateLimitedError",
    "ValidationError",
]
