"""Cancel a scheduled or running flow run through Prefect."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING
from uuid import UUID

from fastapi import HTTPException
from prefect.client.orchestration import get_client
from prefect.states import Cancelling

from qdash.api.schemas.execution import CancelExecutionResponse
from qdash.repository.execution_finalizer import mark_executions_cancelling_by_flow_run_id

if TYPE_CHECKING:
    from prefect.client.schemas.objects import FlowRun

logger = logging.getLogger(__name__)

_CANCELLABLE_STATES = frozenset({"SCHEDULED", "PENDING", "RUNNING", "PAUSED"})


def _cancellable_state(flow_run: FlowRun, project_id: str) -> str:
    """Return the run's state name, or raise 403/409 when the project cannot cancel it."""
    run_project_id = (flow_run.parameters or {}).get("project_id")
    if run_project_id and run_project_id != project_id:
        raise HTTPException(
            status_code=403,
            detail="You do not have permission to cancel this execution.",
        )
    current_state = flow_run.state.type.value.upper() if flow_run.state else "UNKNOWN"
    if current_state not in _CANCELLABLE_STATES:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Execution cannot be cancelled: current state is '{current_state}'. "
                f"Only executions in {', '.join(sorted(_CANCELLABLE_STATES))} state can be cancelled."
            ),
        )
    return current_state


async def cancel_flow_run(flow_run_id: str, project_id: str) -> CancelExecutionResponse:
    """Move a flow run of ``project_id`` to Cancelling and mark its executions cancelling.

    Raises 400 for a malformed ID, 403/409 when the project cannot cancel the run, and 500
    when Prefect cannot be reached.
    """
    try:
        parsed_flow_run_id = UUID(flow_run_id)
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid flow run ID format: {flow_run_id}. Must be a valid UUID.",
        ) from None

    try:
        async with get_client() as client:
            flow_run = await client.read_flow_run(parsed_flow_run_id)
            current_state = _cancellable_state(flow_run, project_id)

            await client.set_flow_run_state(
                flow_run_id=parsed_flow_run_id,
                state=Cancelling(),
                force=True,
            )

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

    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Failed to cancel flow run %s", flow_run_id)
        raise HTTPException(
            status_code=500,
            detail=f"Failed to cancel execution: {e}",
        ) from e
