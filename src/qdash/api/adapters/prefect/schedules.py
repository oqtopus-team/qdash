"""Prefect implementation of ``ScheduleOrchestrator``: cron schedules and one-time runs."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any, cast

from prefect.client.orchestration import get_client
from prefect.client.schemas import StateType
from prefect.client.schemas.actions import DeploymentUpdate
from prefect.client.schemas.filters import (
    DeploymentFilter,
    DeploymentFilterId,
    FlowRunFilter,
    FlowRunFilterNextScheduledStartTime,
    FlowRunFilterState,
    FlowRunFilterStateType,
)
from prefect.client.schemas.schedules import CronSchedule
from prefect.client.schemas.sorting import FlowRunSort
from prefect.states import Scheduled

from qdash.api.adapters.prefect.flow_runs import flow_run_snapshot
from qdash.api.services.orchestration import (
    DeploymentSchedule,
    DeploymentSnapshot,
    FlowRunSnapshot,
    ScheduledRun,
)

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Callable, Sequence
    from datetime import datetime
    from uuid import UUID

# The most rows one Prefect filter request may ask for (PREFECT_API_DEFAULT_LIMIT).
PREFECT_PAGE_SIZE = 200


def _schedule(sched: Any) -> DeploymentSchedule:
    """A Prefect deployment schedule as the orchestrator-neutral value.

    Prefect 3 keeps a deployment's schedules as DeploymentSchedule objects whose ``.schedule``
    is a CronSchedule, IntervalSchedule or RRuleSchedule; only a CronSchedule has ``.cron``.
    """
    is_cron = hasattr(sched.schedule, "cron")
    return DeploymentSchedule(
        id=sched.id,
        cron=sched.schedule.cron if is_cron else None,
        timezone=getattr(sched.schedule, "timezone", None),
        active=sched.active,
        created=sched.created,
        parameters=getattr(sched, "parameters", None),
    )


def _deployment(deployment: Any) -> DeploymentSnapshot:
    return DeploymentSnapshot(
        id=deployment.id,
        created=deployment.created,
        schedules=tuple(_schedule(sched) for sched in deployment.schedules or []),
    )


def _scheduled_run(flow_run: Any) -> ScheduledRun:
    return ScheduledRun(
        id=flow_run.id,
        deployment_id=flow_run.deployment_id,
        next_scheduled_start_time=flow_run.next_scheduled_start_time,
        created=flow_run.created,
        parameters=dict(flow_run.parameters or {}),
    )


def _upcoming_runs_filter(after: datetime) -> FlowRunFilter:
    """Flow runs still in the Scheduled state that start after ``after``."""
    return FlowRunFilter(
        state=FlowRunFilterState(type=FlowRunFilterStateType(any_=[StateType.SCHEDULED])),
        next_scheduled_start_time=FlowRunFilterNextScheduledStartTime.model_validate(
            {"after_": after}
        ),
    )


class PrefectScheduleSession:
    """Schedule operations on one open Prefect client."""

    def __init__(self, client: Any) -> None:
        self._client = client

    async def read_deployment(self, deployment_id: UUID | str) -> DeploymentSnapshot:
        """Return one deployment with its schedules."""
        return _deployment(await self._client.read_deployment(deployment_id))

    async def read_deployments(self, deployment_ids: Sequence[UUID]) -> list[DeploymentSnapshot]:
        """Read the given deployments with one filtered request per page of IDs."""
        deployments: list[DeploymentSnapshot] = []
        for start in range(0, len(deployment_ids), PREFECT_PAGE_SIZE):
            chunk = list(deployment_ids[start : start + PREFECT_PAGE_SIZE])
            page = await self._client.read_deployments(
                deployment_filter=DeploymentFilter(id=DeploymentFilterId(any_=chunk)),
                limit=len(chunk),
            )
            deployments.extend(_deployment(deployment) for deployment in page)
        return deployments

    async def read_upcoming_runs(
        self, deployment_ids: Sequence[UUID], *, after: datetime, limit: int, offset: int = 0
    ) -> list[ScheduledRun]:
        """The ``limit`` soonest upcoming runs from ``offset``, paged by Prefect's limit."""
        runs: list[ScheduledRun] = []
        while len(runs) < limit:
            page_size = min(limit - len(runs), PREFECT_PAGE_SIZE)
            page = await self._client.read_flow_runs(
                deployment_filter=DeploymentFilter(
                    id=DeploymentFilterId(any_=list(deployment_ids))
                ),
                flow_run_filter=_upcoming_runs_filter(after),
                sort=FlowRunSort.NEXT_SCHEDULED_START_TIME_ASC,
                limit=page_size,
                offset=offset + len(runs),
            )
            runs.extend(_scheduled_run(flow_run) for flow_run in page)
            if len(page) < page_size:
                break
        return runs

    async def read_deployment_schedules(self, deployment_id: UUID) -> list[DeploymentSchedule]:
        """Return every schedule of a deployment."""
        schedules = await self._client.read_deployment_schedules(deployment_id)
        return [_schedule(sched) for sched in schedules]

    async def create_cron_schedule(
        self, deployment_id: UUID, *, cron: str, timezone: str, active: bool
    ) -> UUID | None:
        """Add a cron schedule and return its ID, or None when Prefect reported none."""
        created = await self._client.create_deployment_schedules(
            deployment_id, [(CronSchedule(cron=cron, timezone=timezone), active)]
        )
        return cast("UUID", created[0].id) if created else None

    async def update_deployment_parameters(
        self, deployment_id: UUID, parameters: dict[str, Any]
    ) -> None:
        """Replace the run parameters stored on a deployment."""
        await self._client.update_deployment(deployment_id, DeploymentUpdate(parameters=parameters))

    async def update_schedule(
        self,
        deployment_id: UUID,
        schedule_id: UUID,
        *,
        active: bool,
        cron: str | None = None,
        timezone: str | None = None,
    ) -> None:
        """Activate or pause a schedule, replacing its cron expression when one is given."""
        if cron is None:
            await self._client.update_deployment_schedule(deployment_id, schedule_id, active=active)
            return
        await self._client.update_deployment_schedule(
            deployment_id,
            schedule_id,
            active=active,
            schedule=CronSchedule(cron=cron, timezone=timezone),
        )

    async def delete_schedule(self, deployment_id: UUID, schedule_id: UUID) -> None:
        """Delete one schedule of a deployment."""
        await self._client.delete_deployment_schedule(deployment_id, schedule_id)

    async def read_flow_run(self, flow_run_id: UUID) -> FlowRunSnapshot:
        """Return one flow run."""
        return flow_run_snapshot(await self._client.read_flow_run(flow_run_id))

    async def delete_flow_run(self, flow_run_id: UUID) -> None:
        """Delete a flow run."""
        await self._client.delete_flow_run(flow_run_id)

    async def create_scheduled_run(
        self, deployment_id: UUID, *, scheduled_time: datetime, parameters: dict[str, Any]
    ) -> UUID:
        """Create a flow run in the Scheduled state for ``scheduled_time``."""
        flow_run = await self._client.create_flow_run_from_deployment(
            deployment_id=deployment_id,
            state=Scheduled(scheduled_time=scheduled_time),
            parameters=parameters,
        )
        return cast("UUID", flow_run.id)


class PrefectScheduleClient:
    """Open schedule sessions on a Prefect client.

    Without ``client_factory`` each session opens a client through the module's
    ``get_client``, looked up when the session opens so tests can patch it.
    """

    def __init__(self, client_factory: Callable[[], Any] | None = None) -> None:
        self._client_factory = client_factory

    @asynccontextmanager
    async def session(self) -> AsyncGenerator[PrefectScheduleSession, None]:
        """Open one Prefect client for the operations of a request."""
        factory = self._client_factory or get_client
        async with factory() as client:
            yield PrefectScheduleSession(client)
