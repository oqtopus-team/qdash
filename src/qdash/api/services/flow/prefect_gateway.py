"""Thin wrapper around the Prefect client used for flow dispatch."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast
from uuid import UUID

from prefect.client.orchestration import get_client

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

logger = logging.getLogger("uvicorn.app")

# Bounds each Prefect request and, separately, a whole dispatch including the client's own
# retries, so an unresponsive server fails the dispatch (releasing its lock claim) well
# before reconciliation would treat the claim as orphaned (ORPHAN_LOCK_GRACE_SECONDS).
DEFAULT_PREFECT_DISPATCH_TIMEOUT_SECONDS = 30.0


HTTP_NOT_FOUND = 404


class SchedulePauseError(RuntimeError):
    """Raised when Prefect could not confirm that a deployment's schedules are paused."""

    def __init__(self, deployment_id: str) -> None:
        super().__init__(deployment_id)
        self.deployment_id = deployment_id


class SystemDeploymentUnavailable(LookupError):
    """Raised when a system deployment has not been registered yet."""

    def __init__(self, deployment_name: str) -> None:
        super().__init__(deployment_name)
        self.deployment_name = deployment_name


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


class PrefectGateway:
    """Create flow runs, look up deployments and drop them when a flow is deleted."""

    def __init__(
        self,
        client_factory: Callable[[], Any] | None = None,
        *,
        timeout: float = DEFAULT_PREFECT_DISPATCH_TIMEOUT_SECONDS,
    ) -> None:
        self._client_factory = client_factory or (
            lambda: get_client(httpx_settings={"timeout": timeout})
        )
        self._timeout = timeout

    async def create_flow_run(
        self,
        *,
        deployment_id: UUID | str,
        parameters: Mapping[str, Any],
        context: Mapping[str, Any] | None = None,
        idempotency_key: str | None = None,
    ) -> str:
        """Create a flow run from a deployment and return its Prefect run ID.

        The whole dispatch, the client's retries included, is cut off after the gateway's
        timeout with ``TimeoutError``. Prefect may still have accepted the run by then.
        With ``idempotency_key``, Prefect returns the run already created under that key
        instead of creating another, so a retried creation never starts a second run.
        """
        context_kwargs: dict[str, Any] = (
            {"context": dict(context)} if context is not None and len(context) > 0 else {}
        )
        if idempotency_key is not None:
            context_kwargs["idempotency_key"] = idempotency_key

        async def create() -> str:
            async with self._client_factory() as client:
                flow_run = await client.create_flow_run_from_deployment(
                    deployment_id=cast("UUID", deployment_id),
                    parameters=dict(parameters),
                    **context_kwargs,
                )
            return str(flow_run.id)

        return await asyncio.wait_for(create(), timeout=self._timeout)

    async def read_deployment_id(self, deployment_name: str) -> UUID:
        """Return the deployment ID registered under a system deployment name."""
        try:
            async with self._client_factory() as client:
                deployment = await client.read_deployment_by_name(deployment_name)
        except Exception as exc:
            logger.exception("System deployment '%s' not found", deployment_name)
            raise SystemDeploymentUnavailable(deployment_name) from exc
        return cast("UUID", deployment.id)

    async def read_deployment(self, deployment_name: str) -> SystemDeployment:
        """Return a system deployment's ID with its recorded parameter schema, in one read."""
        try:
            async with self._client_factory() as client:
                deployment = await client.read_deployment_by_name(deployment_name)
        except Exception as exc:
            logger.exception("System deployment '%s' not found", deployment_name)
            raise SystemDeploymentUnavailable(deployment_name) from exc
        schema = getattr(deployment, "parameter_openapi_schema", None)
        return SystemDeployment(
            id=cast("UUID", deployment.id),
            parameter_schema=schema if isinstance(schema, dict) else None,
        )

    async def delete_deployment(self, deployment_id: UUID | str) -> None:
        """Delete a deployment, tolerating one that no longer exists."""
        try:
            async with self._client_factory() as client:
                await client.delete_deployment(cast("UUID", deployment_id))
        except Exception as exc:
            logger.warning("Failed to delete Prefect deployment (may not exist): %s", exc)
            return
        logger.info("Deleted Prefect deployment: %s", deployment_id)

    async def pause_deployment_schedules(self, deployment_id: UUID | str) -> int:
        """Deactivate a deployment's active cron schedules and return how many were paused.

        A deployment Prefect does not know (or an ID that is not a UUID) has no schedules to
        pause and returns zero. Any other Prefect failure raises ``SchedulePauseError``, so the
        caller can refuse to archive a flow whose schedules may still be active. A retry
        converges: schedules paused by an earlier attempt are already inactive and skipped.
        """
        try:
            deployment_uuid = _as_uuid(deployment_id)
        except ValueError:
            logger.warning("Not pausing schedules of non-UUID deployment ID %s", deployment_id)
            return 0

        paused = 0
        try:
            async with self._client_factory() as client:
                try:
                    deployment = await client.read_deployment(deployment_uuid)
                except Exception as exc:
                    if not _is_not_found(exc):
                        raise
                    logger.warning(
                        "Prefect deployment %s not found; no schedules to pause", deployment_id
                    )
                    return 0
                for sched in deployment.schedules or []:
                    if not (hasattr(sched.schedule, "cron") and sched.active):
                        continue
                    try:
                        await client.update_deployment_schedule(
                            deployment_uuid, sched.id, active=False
                        )
                    except Exception as exc:
                        if not _is_not_found(exc):
                            raise
                        # Deleted since the read: nothing left to pause.
                        continue
                    paused += 1
        except Exception as exc:
            logger.exception("Failed to pause schedules of Prefect deployment %s", deployment_id)
            raise SchedulePauseError(str(deployment_id)) from exc
        if paused:
            logger.info("Paused %s schedule(s) of Prefect deployment %s", paused, deployment_id)
        return paused


def _is_not_found(exc: Exception) -> bool:
    """Whether a Prefect client error says the object does not exist (ObjectNotFound or 404).

    Matched by name and status rather than by class, so a stubbed ``prefect.exceptions``
    does not break the check.
    """
    if type(exc).__name__ == "ObjectNotFound":
        return True
    response = getattr(exc, "response", None)
    statuses = (getattr(exc, "status_code", None), getattr(response, "status_code", None))
    return HTTP_NOT_FOUND in statuses


def _as_uuid(value: UUID | str) -> UUID:
    """Return a deployment ID as a UUID."""
    return value if isinstance(value, UUID) else UUID(str(value))
