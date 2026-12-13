"""Prefect implementation of ``FlowRunController``: read run states and request cancellation."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from uuid import UUID

from prefect.client.orchestration import get_client
from prefect.client.schemas.filters import (
    FlowRunFilter,
    FlowRunFilterId,
    LogFilter,
    LogFilterFlowRunId,
    LogFilterLevel,
)
from prefect.client.schemas.sorting import LogSort
from prefect.states import Cancelling

from qdash.api.services.orchestration import FlowRunSnapshot

if TYPE_CHECKING:
    from collections.abc import Sequence

# The numeric level of Python's (and Prefect's) ERROR logs.
ERROR_LOG_LEVEL = 40


def flow_run_state(flow_run: Any) -> str | None:
    """The upper-case state type of a Prefect flow run, or None when it has no state."""
    return str(flow_run.state.type.value).upper() if flow_run.state is not None else None


def flow_run_snapshot(flow_run: Any) -> FlowRunSnapshot:
    """A Prefect flow run as the orchestrator-neutral snapshot."""
    return FlowRunSnapshot(
        id=flow_run.id,
        deployment_id=flow_run.deployment_id,
        parameters=dict(flow_run.parameters or {}),
        state=flow_run_state(flow_run),
    )


class PrefectFlowRunClient:
    """Read and cancel Prefect flow runs.

    Each call opens its own client through the module's ``get_client``, so tests replace
    Prefect by patching that one name.
    """

    async def read_flow_run(self, flow_run_id: UUID) -> FlowRunSnapshot:
        """Return one flow run; raises when Prefect cannot read it."""
        async with get_client() as client:
            flow_run = await client.read_flow_run(flow_run_id)
        return flow_run_snapshot(flow_run)

    async def request_cancellation(self, flow_run_id: UUID) -> None:
        """Force a flow run into Cancelling; the worker then stops it."""
        async with get_client() as client:
            await client.set_flow_run_state(
                flow_run_id=flow_run_id,
                state=Cancelling(),
                force=True,
            )

    def read_flow_run_states(
        self, flow_run_ids: Sequence[str], *, timeout: float
    ) -> dict[str, str | None]:
        """The Prefect state type of each flow run, in one request.

        A run Prefect does not report is absent; one it reports without a state maps to None.
        Raises when Prefect cannot be read.
        """
        uuids = [UUID(flow_run_id) for flow_run_id in flow_run_ids]
        with get_client(sync_client=True, httpx_settings={"timeout": timeout}) as client:
            runs = client.read_flow_runs(
                flow_run_filter=FlowRunFilter(id=FlowRunFilterId(any_=uuids)),
                limit=len(uuids),
            )
        return {str(run.id): flow_run_state(run) for run in runs}

    def request_cancellation_blocking(self, flow_run_id: UUID, *, timeout: float) -> None:
        """Force a flow run into Cancelling with the synchronous client."""
        with get_client(sync_client=True, httpx_settings={"timeout": timeout}) as client:
            client.set_flow_run_state(flow_run_id=flow_run_id, state=Cancelling(), force=True)

    def read_flow_run_error_logs(
        self, flow_run_id: str, *, timeout: float, limit: int = 10
    ) -> list[str]:
        """The messages of a flow run's ERROR (or worse) logs, newest first, in one request."""
        log_filter = LogFilter(
            flow_run_id=LogFilterFlowRunId(any_=[UUID(flow_run_id)]),
            level=LogFilterLevel(ge_=ERROR_LOG_LEVEL),
        )
        with get_client(sync_client=True, httpx_settings={"timeout": timeout}) as client:
            logs = client.read_logs(log_filter=log_filter, limit=limit, sort=LogSort.TIMESTAMP_DESC)
        return [log.message for log in logs if log.message]
