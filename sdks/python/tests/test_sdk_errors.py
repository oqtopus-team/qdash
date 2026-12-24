"""Error translation keeps the server's message and error ID for every body shape."""

from __future__ import annotations

from qdash.sdk import QDashApiError, QDashNotFoundError
from qdash.sdk._generated.core.api_error import ApiError
from qdash.sdk._generated.errors.internal_server_error import InternalServerError
from qdash.sdk._generated.types.detail import Detail
from qdash.sdk._generated.types.operation_error_detail import OperationErrorDetail
from qdash.sdk._http import translate

ERROR_ID = "0123456789abcdef0123456789abcdef"


def test_typed_body_with_detail_only_keeps_the_message() -> None:
    error = translate(ApiError(status_code=404, headers={}, body=Detail(detail="Chip not found")))

    assert isinstance(error, QDashNotFoundError)
    assert str(error) == "404: Chip not found"


def test_typed_operation_error_body_keeps_the_message_and_error_id() -> None:
    body = OperationErrorDetail(
        detail="Failed to cancel execution", code="execution_cancel_failed", error_id=ERROR_ID
    )

    error = translate(InternalServerError(body=body))

    assert type(error) is QDashApiError
    assert error.status_code == 500
    assert str(error) == f"500: Failed to cancel execution (error_id: {ERROR_ID})"
    assert error.body is body


def test_dict_body_with_error_id_keeps_the_message_and_error_id() -> None:
    body = {"detail": "Failed to create chip", "code": "chip_create_failed", "error_id": ERROR_ID}

    error = translate(ApiError(status_code=500, headers={}, body=body))

    assert str(error) == f"500: Failed to create chip (error_id: {ERROR_ID})"


def test_empty_error_id_is_left_out_of_the_message() -> None:
    body = {"detail": "Failed to create chip", "error_id": ""}

    error = translate(ApiError(status_code=500, headers={}, body=body))

    assert str(error) == "500: Failed to create chip"
