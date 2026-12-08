"""Register saved flow files as Prefect deployments with the Prefect client.

The API uses ``prefect-client`` (which sends the CSRF token the Prefect server requires)
but never imports the flow, so it needs neither the flow runtime nor the calibration stack
the flow imports: the flow's name and parameter schema come from :mod:`flow_inspection`.
The deployment points the worker at the flow file by an entrypoint relative to the worker's
workflow directory, so the worker (in a container, with the source mounted under
``/app/qdash/workflow``) loads the same file the API saved, whether the API itself runs in
a container or on the host.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
from prefect.client.orchestration import get_client
from prefect.client.schemas.actions import DeploymentScheduleCreate, WorkPoolCreate
from prefect.exceptions import ObjectAlreadyExists, ObjectNotFound

from qdash.api.services.flow.flow_inspection import (
    FlowInspectionError,
    FlowSignature,
    inspect_flow_source,
)
from qdash.common.config.paths import WORKFLOW_DIR

if TYPE_CHECKING:
    from collections.abc import Callable

    from prefect.client.orchestration import PrefectClient
    from prefect.client.schemas.objects import DeploymentSchedule

logger = logging.getLogger("uvicorn.app")

WORK_POOL_NAME = "user-flows-pool"
DEFAULT_REGISTRATION_TIMEOUT_SECONDS = 30.0


class DeploymentRegistrationError(RuntimeError):
    """Raised when a flow could not be registered as a Prefect deployment."""


class PrefectDeploymentClient:
    """Register flow files as Prefect deployments on the user flow work pool."""

    def __init__(
        self,
        client_factory: Callable[[], Any] | None = None,
        *,
        timeout: float = DEFAULT_REGISTRATION_TIMEOUT_SECONDS,
        workflow_dir: Path = WORKFLOW_DIR,
    ) -> None:
        self._client_factory = client_factory or (
            lambda: get_client(httpx_settings={"timeout": timeout})
        )
        self._workflow_dir = workflow_dir

    async def register(
        self,
        *,
        source_path: Path,
        file_path: str,
        flow_function_name: str,
        deployment_name: str,
        old_deployment_id: str | None = None,
    ) -> str:
        """Register one flow file and return its Prefect deployment ID.

        The source is read and inspected, and the old deployment ID checked, before
        anything is sent to Prefect, so a flow that cannot be registered never costs the
        deployment it would replace.

        Args:
            source_path: Where this process reads the flow source.
            file_path: Where the worker finds the same file; the entrypoint is relative to
                the worker's workflow directory when it lies under it.
            flow_function_name: The flow function in the file.
            deployment_name: Name of the deployment to create.
            old_deployment_id: A deployment this one replaces. Its schedules and parameters
                are carried over and it is deleted (best effort) before the new one is made.

        Raises:
            DeploymentRegistrationError: The source cannot be read or inspected, the old
                deployment ID is not a UUID, or Prefect rejected or did not answer a request.

        """
        signature = await self._inspect(source_path, flow_function_name)
        old_uuid = _old_deployment_uuid(old_deployment_id)
        entrypoint = f"{self._relative_to_workflow_dir(file_path)}:{flow_function_name}"
        logger.info("Registering deployment '%s' (entrypoint %s)", deployment_name, entrypoint)
        try:
            async with self._client_factory() as client:
                schedules: list[DeploymentScheduleCreate] = []
                parameters: dict[str, Any] = {}
                if old_uuid is not None:
                    schedules, parameters = await _replace_old_deployment(client, old_uuid)
                await _ensure_work_pool(client)
                flow_id = await client.create_flow_from_name(signature.flow_name)
                deployment_id = await client.create_deployment(
                    flow_id=flow_id,
                    name=deployment_name,
                    work_pool_name=WORK_POOL_NAME,
                    entrypoint=entrypoint,
                    path=str(self._workflow_dir),
                    schedules=schedules or None,
                    parameters=parameters,
                    parameter_openapi_schema=signature.parameter_schema,
                    enforce_parameter_schema=False,
                )
        # Not logged here: the caller reports the failure, and its handler logs this cause
        # with the traceback once.
        except httpx.HTTPStatusError as exc:
            raise DeploymentRegistrationError(
                f"{exc.response.status_code}: {exc.response.text}"
            ) from exc
        except httpx.HTTPError as exc:
            raise DeploymentRegistrationError(str(exc)) from exc

        logger.info("Registered deployment '%s': %s", deployment_name, deployment_id)
        return str(deployment_id)

    @staticmethod
    async def _inspect(source_path: Path, flow_function_name: str) -> FlowSignature:
        try:
            source = await asyncio.to_thread(source_path.read_text, encoding="utf-8")
        except OSError as exc:
            raise DeploymentRegistrationError(f"Flow file not found: {source_path}") from exc
        try:
            return inspect_flow_source(source, flow_function_name)
        except FlowInspectionError as exc:
            raise DeploymentRegistrationError(f"{exc} ({source_path})") from exc

    def _relative_to_workflow_dir(self, file_path: str) -> str:
        path = Path(file_path)
        try:
            return str(path.relative_to(self._workflow_dir))
        except ValueError:
            return str(path)


def _old_deployment_uuid(old_deployment_id: str | None) -> uuid.UUID | None:
    if old_deployment_id is None or old_deployment_id == "":
        return None
    try:
        return uuid.UUID(old_deployment_id)
    except ValueError as exc:
        raise DeploymentRegistrationError(
            f"Invalid old deployment ID: {old_deployment_id!r}"
        ) from exc


async def _ensure_work_pool(client: PrefectClient) -> None:
    """Create the user flow work pool unless it exists; a concurrent creation is fine."""
    try:
        await client.read_work_pool(WORK_POOL_NAME)
    except ObjectNotFound:
        pass
    else:
        return
    try:
        await client.create_work_pool(
            WorkPoolCreate(
                name=WORK_POOL_NAME,
                type="process",
                description="Work pool for user-defined flows",
            )
        )
    except ObjectAlreadyExists:
        logger.info("Work pool '%s' was created by another process", WORK_POOL_NAME)
        return
    logger.info("Created work pool '%s'", WORK_POOL_NAME)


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
