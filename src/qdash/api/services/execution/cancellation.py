"""Cancel a scheduled or running flow run through the workflow orchestrator."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING
from uuid import UUID

from qdash.api.lib.errors import (
    AppError,
    ConflictError,
    OperationFailedError,
    PermissionDeniedError,
    ValidationError,
)
from qdash.api.schemas.execution import CancelExecutionResponse
from qdash.repository.execution_finalizer import mark_executions_cancelling_by_flow_run_id

if TYPE_CHECKING:
    from qdash.api.services.orchestration import FlowRunController, FlowRunSnapshot

logger = logging.getLogger(__name__)

_CANCELLABLE_STATES = frozenset({"SCHEDULED", "PENDING", "RUNNING", "PAUSED"})


def _cancellable_state(flow_run: FlowRunSnapshot, project_id: str) -> str:
    """Return the run's state name, or raise 403/409 when the project cannot cancel it."""
    run_project_id = flow_run.parameters.get("project_id")
    if run_project_id and run_project_id != project_id:
        raise PermissionDeniedError("You do not have permission to cancel this execution.")
    current_state = flow_run.state or "UNKNOWN"
    if current_state not in _CANCELLABLE_STATES:
        raise ConflictError(
            f"Execution cannot be cancelled: current state is '{current_state}'. "
            f"Only executions in {', '.join(sorted(_CANCELLABLE_STATES))} state can be cancelled."
        )
    return current_state


async def cancel_flow_run(
    flow_run_id: str,
    project_id: str,
    flow_runs: FlowRunController | None = None,
) -> CancelExecutionResponse:
    """Move a flow run of ``project_id`` to Cancelling and mark its executions cancelling.

    Raises 400 for a malformed ID, 403/409 when the project cannot cancel the run, and 500
    (``execution_cancel_failed``) when the orchestrator cannot be reached.
    """
    from qdash.api.adapters.prefect.defaults import default_flow_run_controller

    controller = flow_runs or default_flow_run_controller()
    try:
        parsed_flow_run_id = UUID(flow_run_id)
    except ValueError:
        raise ValidationError(
            f"Invalid flow run ID format: {flow_run_id}. Must be a valid UUID."
        ) from None

    try:
        flow_run = await controller.read_flow_run(parsed_flow_run_id)
        current_state = _cancellable_state(flow_run, project_id)

        await controller.request_cancellation(parsed_flow_run_id)

        logger.info(
            "Cancellation requested for flow run %s (was in state: %s)",
            flow_run_id,
            current_state,
        )

        try:
            mark_executions_cancelling_by_flow_run_id(
                project_id=project_id,
                flow_run_id=flow_run_id,
            )
        except Exception:
            logger.warning(
                "Failed to mark execution cancelling for flow run %s",
                flow_run_id,
                exc_info=True,
            )

        return CancelExecutionResponse(
            execution_id=flow_run_id,
            status="cancelling",
            message=f"Cancellation requested for flow run {flow_run_id}",
        )

    except AppError:
        raise
    except Exception as e:
        raise OperationFailedError(
            code="execution_cancel_failed", message="Failed to cancel execution"
        ) from e
