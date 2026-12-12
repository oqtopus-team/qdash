"""Prefect implementation of ``DeploymentRegistrar``: register saved flows.

The API uses ``prefect-client`` (which sends the CSRF token the Prefect server requires)
but never imports the flow, so it needs neither the flow runtime nor the calibration stack
the flow imports: the flow's name and parameter schema come from :mod:`inspection`.
The flow's source lives in MongoDB. The deployment carries a pull step that writes it into
the flow run's working directory on the worker, and an entrypoint relative to that
directory, so the API and the worker share no filesystem.
"""

from __future__ import annotations

import logging
import uuid
from typing import TYPE_CHECKING, Any

import httpx
from prefect.client.orchestration import get_client
from prefect.client.schemas.actions import DeploymentScheduleCreate, WorkPoolCreate
from prefect.exceptions import ObjectAlreadyExists, ObjectNotFound

from qdash.api.services.flow.inspection import FlowInspectionError, inspect_flow_source
from qdash.api.services.orchestration import DeploymentRegistrationError
from qdash.common.user_flows import (
    is_valid_user_flow_name,
    user_flow_entrypoint,
    user_flow_pull_steps,
)
from qdash.common.work_pools import DEFAULT_WORK_POOL

if TYPE_CHECKING:
    from collections.abc import Callable

    from prefect.client.orchestration import PrefectClient
    from prefect.client.schemas.objects import DeploymentSchedule

logger = logging.getLogger("uvicorn.app")

WORK_POOL_NAME = DEFAULT_WORK_POOL
DEFAULT_REGISTRATION_TIMEOUT_SECONDS = 30.0


class PrefectDeploymentClient:
    """Register saved flows as Prefect deployments on a work pool, ``user-flows-pool`` by default."""

    def __init__(
        self,
        client_factory: Callable[[], Any] | None = None,
        *,
        timeout: float = DEFAULT_REGISTRATION_TIMEOUT_SECONDS,
    ) -> None:
        self._client_factory = client_factory or (
            lambda: get_client(httpx_settings={"timeout": timeout})
        )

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
        """Register one saved flow and return its Prefect deployment ID.

        The source is inspected, and the old deployment ID checked, before anything is sent
        to Prefect, so a flow that cannot be registered never costs the deployment it would
        replace.

        Args:
            project_id: The project the flow belongs to.
            flow_name: The saved flow's name; the worker writes its source to
                ``<flow_name>.py``.
            code: The source being saved, inspected for the flow's name and parameters.
            flow_function_name: The flow function in the source.
            deployment_name: Name of the deployment to create.
            old_deployment_id: A deployment this one replaces. Its schedules and parameters
                are carried over and it is deleted (best effort) before the new one is made.
            work_pool_name: The work pool whose worker runs the flow, created when missing;
                ``None`` means ``user-flows-pool``.

        Raises:
            DeploymentRegistrationError: The flow name is not a safe file name, the source
                cannot be inspected, the old deployment ID is not a UUID, or Prefect
                rejected or did not answer a request. ``outcome_unknown`` is set when the
                deployment may have been created anyway.

        """
        if not is_valid_user_flow_name(flow_name):
            raise DeploymentRegistrationError(f"Invalid flow name: {flow_name!r}")
        try:
            signature = inspect_flow_source(code, flow_function_name)
        except FlowInspectionError as exc:
            raise DeploymentRegistrationError(f"{exc} (flow '{flow_name}')") from exc
        old_uuid = _old_deployment_uuid(old_deployment_id)
        pool = work_pool_name or WORK_POOL_NAME
        entrypoint = user_flow_entrypoint(flow_name, flow_function_name)
        logger.info(
            "Registering deployment '%s' (entrypoint %s, work pool %s)",
            deployment_name,
            entrypoint,
            pool,
        )
        # Set once the creating request is sent; a failure after it may still have created it.
        creation_sent = False
        try:
            async with self._client_factory() as client:
                schedules: list[DeploymentScheduleCreate] = []
                parameters: dict[str, Any] = {}
                if old_uuid is not None:
                    schedules, parameters = await _replace_old_deployment(client, old_uuid)
                await _ensure_work_pool(client, pool)
                flow_id = await client.create_flow_from_name(signature.flow_name)
                creation_sent = True
                deployment_id = await client.create_deployment(
                    flow_id=flow_id,
                    name=deployment_name,
                    work_pool_name=pool,
                    entrypoint=entrypoint,
                    path=None,
                    pull_steps=user_flow_pull_steps(project_id, flow_name),
                    schedules=schedules or None,
                    parameters=parameters,
                    parameter_openapi_schema=signature.parameter_schema,
                    enforce_parameter_schema=False,
                )
        # Not logged here: the caller reports the failure, and its handler logs this cause
        # with the traceback once.
        # A 4xx answer is a definite rejection; a 5xx or a transport failure (timeout, dropped
        # connection) after the creating request leaves its outcome unknown.
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            raise DeploymentRegistrationError(
                f"{status}: {exc.response.text}",
                outcome_unknown=creation_sent and status >= 500,
            ) from exc
        except httpx.HTTPError as exc:
            raise DeploymentRegistrationError(str(exc), outcome_unknown=creation_sent) from exc

        logger.info("Registered deployment '%s': %s", deployment_name, deployment_id)
        return str(deployment_id)


def _old_deployment_uuid(old_deployment_id: str | None) -> uuid.UUID | None:
    if old_deployment_id is None or old_deployment_id == "":
        return None
    try:
        return uuid.UUID(old_deployment_id)
    except ValueError as exc:
        raise DeploymentRegistrationError(
            f"Invalid old deployment ID: {old_deployment_id!r}"
        ) from exc


async def _ensure_work_pool(client: PrefectClient, work_pool_name: str = WORK_POOL_NAME) -> None:
    """Create a process work pool unless it exists; a concurrent creation is fine."""
    try:
        await client.read_work_pool(work_pool_name)
    except ObjectNotFound:
        pass
    else:
        return
    try:
        await client.create_work_pool(
            WorkPoolCreate(
                name=work_pool_name,
                type="process",
                description="Work pool for user-defined flows",
            )
        )
    except ObjectAlreadyExists:
        logger.info("Work pool '%s' was created by another process", work_pool_name)
        return
    logger.info("Created work pool '%s'", work_pool_name)


def preserved_schedule(schedule: DeploymentSchedule) -> DeploymentScheduleCreate:
    """A creation request that recreates an existing deployment schedule as it was."""
    return DeploymentScheduleCreate(
        schedule=schedule.schedule,
        active=schedule.active,
        max_scheduled_runs=schedule.max_scheduled_runs,
        parameters=schedule.parameters,
        slug=schedule.slug,
    )


async def _replace_old_deployment(
    client: PrefectClient, old_deployment_id: uuid.UUID
) -> tuple[list[DeploymentScheduleCreate], dict[str, Any]]:
    """Capture an old deployment's schedules and parameters, then delete it.

    In Prefect 3 schedules and parameters live on the deployment, so recreating it would
    drop any cron schedule the user set (issue #793). Reading or deleting the old
    deployment is best effort: a failure is logged and registration goes on. There is a
    small read-to-delete window in which a concurrent change to the old deployment is lost;
    deployment edits are not expected to race, so it is accepted rather than locked.
    """
    schedules: list[DeploymentScheduleCreate] = []
    parameters: dict[str, Any] = {}
    try:
        deployment = await client.read_deployment(old_deployment_id)
        schedules = [preserved_schedule(item) for item in deployment.schedules or []]
        parameters = dict(deployment.parameters or {})
        if schedules:
            logger.info(
                "Preserving %s schedule(s) and parameters from old deployment %s",
                len(schedules),
                old_deployment_id,
            )
    except Exception as exc:
        logger.warning(
            "Failed to read old deployment %s for schedule preservation: %s: %s",
            old_deployment_id,
            type(exc).__name__,
            exc,
        )

    try:
        await client.delete_deployment(old_deployment_id)
        logger.info("Deleted old deployment: %s", old_deployment_id)
    except Exception as exc:
        logger.warning(
            "Failed to delete old deployment %s: %s: %s",
            old_deployment_id,
            type(exc).__name__,
            exc,
        )
    return schedules, parameters
