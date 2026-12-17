"""The workflow orchestrator the API services drive, as protocols and value types.

Services depend on these contracts only. ``qdash.api.adapters.prefect`` implements them with
the Prefect client, which is the one place the API imports Prefect; tests substitute fakes.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from contextlib import AbstractAsyncContextManager
    from datetime import datetime
    from uuid import UUID


class SchedulePauseError(RuntimeError):
    """Raised when the orchestrator could not confirm that a deployment's schedules are stopped.

    Covers both an active cron schedule that could not be paused and a scheduled run that
    could not be deleted.
    """

    def __init__(self, deployment_id: str) -> None:
        super().__init__(deployment_id)
        self.deployment_id = deployment_id


class SystemDeploymentUnavailable(LookupError):
    """Raised when a system deployment has not been registered yet."""

    def __init__(self, deployment_name: str) -> None:
        super().__init__(deployment_name)
        self.deployment_name = deployment_name


class DeploymentRegistrationError(RuntimeError):
    """Raised when a flow could not be registered as a deployment.

    ``outcome_unknown`` is set when the request that creates the deployment was sent but its
    outcome is not known (a timeout, a dropped connection or a server error): the deployment
    may exist. When it is not set, no deployment was created.
    """

    def __init__(self, message: str, *, outcome_unknown: bool = False) -> None:
        super().__init__(message)
        self.outcome_unknown = outcome_unknown


@dataclass(frozen=True, slots=True)
class SystemDeployment:
    """A registered system deployment and the parameter schema recorded with it.

    ``parameter_schema`` is the OpenAPI schema of the flow's parameters as registered, or
    ``None`` when the deployment recorded none (one registered before schemas were recorded).
    It describes the signature that was registered; it does not attest which code a worker
    runs.
    """

    id: UUID
    parameter_schema: dict[str, Any] | None

    def declares(self, parameter: str) -> bool:
        """Whether the recorded schema declares ``parameter``; False when none was recorded."""
        if self.parameter_schema is None:
            return False
        properties = self.parameter_schema.get("properties")
        return isinstance(properties, dict) and parameter in properties


@dataclass(frozen=True, slots=True)
class FlowRunSnapshot:
    """A flow run as the orchestrator reports it.

    ``state`` is the upper-case state type, such as ``"RUNNING"``, or ``None`` when the run
    reports no state.
    """

    id: UUID
    deployment_id: UUID | None
    parameters: dict[str, Any]
    state: str | None


@dataclass(frozen=True, slots=True)
class DeploymentSchedule:
    """One schedule of a deployment; ``cron`` is ``None`` for a non-cron schedule."""

    id: UUID
    cron: str | None
    timezone: str | None
    active: bool
    created: datetime | None
    parameters: dict[str, Any] | None


@dataclass(frozen=True, slots=True)
class DeploymentSnapshot:
    """A deployment with every schedule attached to it."""

    id: UUID
    created: datetime | None
    schedules: tuple[DeploymentSchedule, ...]

    def cron_schedules(self) -> tuple[DeploymentSchedule, ...]:
        """The schedules that carry a cron expression."""
        return tuple(schedule for schedule in self.schedules if schedule.cron is not None)


@dataclass(frozen=True, slots=True)
class ScheduledRun:
    """A flow run waiting in the Scheduled state."""

    id: UUID
    deployment_id: UUID | None
    next_scheduled_start_time: datetime | None
    created: datetime | None
    parameters: dict[str, Any]


class FlowDispatcher(Protocol):
    """Start flow runs from deployments and manage the deployments of saved flows."""

    async def create_flow_run(
        self,
        *,
        deployment_id: UUID | str,
        parameters: Mapping[str, Any],
        context: Mapping[str, Any] | None = None,
        idempotency_key: str | None = None,
    ) -> str:
        """Create a flow run from a deployment and return its run ID."""
        ...

    async def read_deployment_id(self, deployment_name: str) -> UUID:
        """Return the ID of a system deployment; raise ``SystemDeploymentUnavailable``."""
        ...

    async def read_deployment(self, deployment_name: str) -> SystemDeployment:
        """Return a system deployment; raise ``SystemDeploymentUnavailable``."""
        ...

    async def delete_deployment(self, deployment_id: UUID | str) -> None:
        """Delete a deployment, tolerating one that no longer exists."""
        ...

    async def pause_deployment_schedules(self, deployment_id: UUID | str) -> int:
        """Stop a deployment's future runs; raise ``SchedulePauseError`` when unconfirmed."""
        ...


class DeploymentRegistrar(Protocol):
    """Register saved flows as deployments that pull their source from storage."""

    async def register(
        self,
        *,
        project_id: str,
        flow_name: str,
        code: str,
        flow_function_name: str,
        deployment_name: str,
        old_deployment_id: str | None = None,
        work_pool_name: str | None = None,
    ) -> str:
        """Register one saved flow and return its deployment ID.

        ``code`` is the source being saved; it is inspected, not stored by the registrar.
        ``work_pool_name`` is the pool whose worker runs it; ``None`` means the default pool.
        Raises ``DeploymentRegistrationError`` when the flow cannot be registered.
        """
        ...


class FlowRunController(Protocol):
    """Read flow run states and request cancellation."""

    async def read_flow_run(self, flow_run_id: UUID) -> FlowRunSnapshot:
        """Return one flow run; raises when it cannot be read."""
        ...

    async def request_cancellation(self, flow_run_id: UUID) -> None:
        """Move a flow run to Cancelling, whatever state it is in."""
        ...

    def read_flow_run_states(
        self, flow_run_ids: Sequence[str], *, timeout: float
    ) -> dict[str, str | None]:
        """The state of each flow run, in one blocking request.

        Every ID must be a UUID. A run the orchestrator does not report is absent; one it
        reports without a state maps to ``None``. Raises when the orchestrator cannot be read.
        """
        ...

    def request_cancellation_blocking(self, flow_run_id: UUID, *, timeout: float) -> None:
        """Move a flow run to Cancelling with a blocking request."""
        ...

    def read_flow_run_error_logs(
        self, flow_run_id: str, *, timeout: float, limit: int = 10
    ) -> list[str]:
        """The messages of a flow run's ERROR (or worse) logs, newest first, in one request.

        Empty messages are dropped. Raises when the orchestrator cannot be read.
        """
        ...


class ScheduleSession(Protocol):
    """Schedule operations that share one orchestrator connection."""

    async def read_deployment(self, deployment_id: UUID | str) -> DeploymentSnapshot:
        """Return one deployment; raises when it does not exist or cannot be read."""
        ...

    async def read_deployments(self, deployment_ids: Sequence[UUID]) -> list[DeploymentSnapshot]:
        """Return the given deployments that exist, in as few requests as possible."""
        ...

    async def read_upcoming_runs(
        self, deployment_ids: Sequence[UUID], *, after: datetime, limit: int, offset: int = 0
    ) -> list[ScheduledRun]:
        """The soonest Scheduled runs of the deployments that start after ``after``."""
        ...

    async def read_deployment_schedules(self, deployment_id: UUID) -> list[DeploymentSchedule]:
        """Return every schedule of a deployment."""
        ...

    async def create_cron_schedule(
        self, deployment_id: UUID, *, cron: str, timezone: str, active: bool
    ) -> UUID | None:
        """Add a cron schedule and return its ID, or ``None`` when none was reported."""
        ...

    async def update_deployment_parameters(
        self, deployment_id: UUID, parameters: dict[str, Any]
    ) -> None:
        """Replace the default run parameters stored on a deployment."""
        ...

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
        ...

    async def delete_schedule(self, deployment_id: UUID, schedule_id: UUID) -> None:
        """Delete one schedule of a deployment."""
        ...

    async def read_flow_run(self, flow_run_id: UUID) -> FlowRunSnapshot:
        """Return one flow run; raises when it does not exist or cannot be read."""
        ...

    async def delete_flow_run(self, flow_run_id: UUID) -> None:
        """Delete a flow run."""
        ...

    async def create_scheduled_run(
        self, deployment_id: UUID, *, scheduled_time: datetime, parameters: dict[str, Any]
    ) -> UUID:
        """Create a flow run in the Scheduled state for ``scheduled_time``; return its ID."""
        ...


class ScheduleOrchestrator(Protocol):
    """Open schedule sessions against the orchestrator."""

    def session(self) -> AbstractAsyncContextManager[ScheduleSession]:
        """Open a session; its operations share one connection until it closes."""
        ...


# Default wiring. Each factory imports its Prefect adapter on first use, so importing a
# service never loads Prefect and the adapters may import service modules without a cycle.


def default_flow_dispatcher() -> FlowDispatcher:
    """The Prefect implementation of ``FlowDispatcher``."""
    from qdash.api.adapters.prefect.gateway import PrefectGateway

    return PrefectGateway()


def default_deployment_registrar() -> DeploymentRegistrar:
    """The Prefect implementation of ``DeploymentRegistrar``."""
    from qdash.api.adapters.prefect.deployment import PrefectDeploymentClient

    return PrefectDeploymentClient()


def default_flow_run_controller() -> FlowRunController:
    """The Prefect implementation of ``FlowRunController``."""
    from qdash.api.adapters.prefect.flow_runs import PrefectFlowRunClient

    return PrefectFlowRunClient()


def default_schedule_orchestrator() -> ScheduleOrchestrator:
    """The Prefect implementation of ``ScheduleOrchestrator``."""
    from qdash.api.adapters.prefect.schedules import PrefectScheduleClient

    return PrefectScheduleClient()
