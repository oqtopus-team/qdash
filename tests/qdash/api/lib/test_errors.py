"""Application errors become HTTP responses only through the registered handlers."""

from __future__ import annotations

import importlib.util
import logging
import sys

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from qdash.api.app.error_handlers import register_error_handlers
from qdash.api.lib import errors
from qdash.api.lib.errors import (
    AppError,
    AuthenticationError,
    ConflictError,
    ExternalDependencyError,
    NotFoundError,
    OperationFailedError,
    PayloadTooLargeError,
    PermissionDeniedError,
    ValidationError,
)
from tests.qdash.api._operation_errors import ERRORS_LOGGER, assert_operation_failure


def _client(error: Exception, cause: Exception | None = None) -> TestClient:
    app = FastAPI()
    register_error_handlers(app)

    def disk_full() -> None:
        if cause is not None:
            raise cause

    @app.get("/fail")
    def fail() -> None:
        try:
            disk_full()
        except OSError as exc:
            raise error from exc
        raise error

    return TestClient(app, raise_server_exceptions=False)


@pytest.mark.parametrize(
    ("error_type", "status"),
    [
        (ValidationError, 400),
        (AuthenticationError, 401),
        (PermissionDeniedError, 403),
        (NotFoundError, 404),
        (ConflictError, 409),
        (PayloadTooLargeError, 413),
        (ExternalDependencyError, 503),
    ],
)
def test_expected_errors_return_their_status_and_detail_without_logging(
    error_type: type[AppError], status: int, caplog: pytest.LogCaptureFixture
) -> None:
    error = error_type("Something specific went wrong")
    assert error.status_code == status

    with caplog.at_level(logging.DEBUG, logger=ERRORS_LOGGER):
        response = _client(error).get("/fail")

    assert response.status_code == status
    assert response.json() == {"detail": "Something specific went wrong"}
    assert [record for record in caplog.records if record.name == ERRORS_LOGGER] == []


def test_status_override_and_headers_reach_the_response() -> None:
    error = ExternalDependencyError(
        "The upstream answered invalidly", status_code=502, headers={"Retry-After": "5"}
    )

    response = _client(error).get("/fail")

    assert response.status_code == 502
    assert response.headers["Retry-After"] == "5"
    assert response.json() == {"detail": "The upstream answered invalidly"}


def test_operation_failure_returns_code_and_logged_error_id(
    caplog: pytest.LogCaptureFixture,
) -> None:
    error = OperationFailedError(code="thing_failed", message="Failed to do the thing")
    cause = OSError("disk /srv/secret is full")

    with caplog.at_level(logging.ERROR, logger=ERRORS_LOGGER):
        response = _client(error, cause).get("/fail")

    assert_operation_failure(
        response,
        caplog,
        code="thing_failed",
        message="Failed to do the thing",
        cause=OSError,
        hidden=("/srv/secret", "disk"),
    )


def test_operation_failure_is_an_app_error_not_an_http_exception() -> None:
    from starlette.exceptions import HTTPException

    error = OperationFailedError(code="thing_failed", message="Failed to do the thing")

    assert isinstance(error, AppError)
    assert not isinstance(error, HTTPException)
    assert error.detail == error.message == "Failed to do the thing"
    assert error.status_code == 500


def test_response_bodies_carry_only_public_fields() -> None:
    expected = NotFoundError("Missing thing")
    failure = OperationFailedError(code="thing_failed", message="Failed to do the thing")

    assert expected.to_response_body() == {"detail": "Missing thing"}
    assert failure.to_response_body() == {
        "detail": "Failed to do the thing",
        "code": "thing_failed",
        "error_id": failure.error_id,
    }
    assert failure.headers is None


def test_errors_module_does_not_import_the_web_framework(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A None entry in sys.modules makes any import of that module raise ImportError.
    for name in list(sys.modules):
        if name.split(".")[0] in {"fastapi", "starlette"}:
            monkeypatch.setitem(sys.modules, name, None)
    for name in ("fastapi", "starlette"):
        monkeypatch.setitem(sys.modules, name, None)
    # Execute the source under a private name so the shared qdash.api.lib.errors stays intact.
    spec = importlib.util.spec_from_file_location("_isolated_app_errors", errors.__file__)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)

    spec.loader.exec_module(module)

    assert module.OperationFailedError(code="c", message="m").to_response_body()["code"] == "c"
