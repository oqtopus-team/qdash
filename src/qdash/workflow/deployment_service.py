"""Minimal HTTP service for registering Prefect deployments from user flows.

This service runs in the Workflow container and provides a single endpoint
to register user flows as Prefect deployments.

Compatible with Prefect 3.x.
"""

import asyncio
import importlib.util
import os
import sys
import uuid as uuid_module
from collections.abc import Generator
from contextlib import contextmanager
from logging import getLogger
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from prefect.client.orchestration import get_client
from prefect.client.schemas.actions import DeploymentScheduleCreate, WorkPoolCreate
from pydantic import BaseModel

from qdash.common.errors import (
    AppError,
    ConflictError,
    NotFoundError,
    OperationFailedError,
    ValidationError,
)
from qdash.workflow.logging_config import setup_logging
from qdash.workflow.paths import get_path_resolver

setup_logging(service_name="deployment")

app = FastAPI(title="QDash Deployment Service")
logger = getLogger(__name__)


@app.exception_handler(AppError)
async def handle_app_error(request: Request, exc: AppError) -> JSONResponse:
    """Return an ``AppError`` as its public JSON body, as the API's handler does.

    An unexpected operation failure also logs its traceback once under the error ID returned
    to the caller.
    """
    if isinstance(exc, OperationFailedError):
        logger.error(
            "Operation failed: %s %s code=%s error_id=%s",
            request.method,
            request.url.path,
            exc.code,
            exc.error_id,
            exc_info=exc,
            extra={"error_id": exc.error_id, "error_code": exc.code},
        )
    return JSONResponse(
        status_code=exc.status_code,
        content=exc.to_response_body(),
        headers=exc.headers,
    )


# Work pool name for user flows
WORK_POOL_NAME = "user-flows-pool"

# Log Prefect API URL on startup
PREFECT_API_URL = os.getenv("PREFECT_API_URL", "not set")
logger.info("Deployment Service starting with PREFECT_API_URL: %s", PREFECT_API_URL)


class RegisterDeploymentRequest(BaseModel):
    """Request to register a deployment."""

    file_path: str
    flow_function_name: str
    deployment_name: str | None = None
    old_deployment_id: str | None = None


class RegisterDeploymentResponse(BaseModel):
    """Response from deployment registration."""

    deployment_id: str
    deployment_name: str


def _is_prefect_status_error(exc: Exception, *, names: set[str], status_codes: set[int]) -> bool:
    """Return true when a Prefect client exception matches name or HTTP status."""
    if type(exc).__name__ in names:
        return True
    status_code = getattr(exc, "status_code", None)
    if status_code in status_codes:
        return True
    response = getattr(exc, "response", None)
    return getattr(response, "status_code", None) in status_codes


async def _ensure_work_pool(client: Any) -> None:
    """Create the user flow work pool if it does not exist."""
    try:
        await client.read_work_pool(WORK_POOL_NAME)
    except Exception as e:
        if not _is_prefect_status_error(e, names={"ObjectNotFound"}, status_codes={404}):
            raise
    else:
        return

    try:
        work_pool = await client.create_work_pool(
            WorkPoolCreate(
                name=WORK_POOL_NAME,
                type="process",
                description="Work pool for user-defined flows",
            )
        )
        logger.info("Work pool '%s' created successfully: %s", WORK_POOL_NAME, work_pool.id)
    except Exception as e:
        if _is_prefect_status_error(e, names={"ObjectAlreadyExists"}, status_codes={409}):
            logger.info("Work pool '%s' was created by another process", WORK_POOL_NAME)
        else:
            raise


async def _capture_deployment_state(
    deployment_id: uuid_module.UUID,
) -> tuple[list[DeploymentScheduleCreate], dict[str, Any] | None]:
    """Read an existing deployment's schedules and parameters for re-use.

    In Prefect 3, schedules and parameters live on the deployment object, so a
    deploy that deletes + recreates the deployment would otherwise drop them
    (see issue #793). This captures them so the replacement deployment can carry
    them over.

    Returns
    -------
    A list of ``DeploymentScheduleCreate`` (cron/interval schedule + active flag)
    and the deployment parameters (``None`` when empty).
    """
    async with get_client() as client:
        deployment = await client.read_deployment(deployment_id)
    parameters = deployment.parameters or None
    schedules = [
        DeploymentScheduleCreate(schedule=sched.schedule, active=sched.active)
        for sched in (deployment.schedules or [])
    ]
    return schedules, parameters


def _parameter_openapi_schema(flow_obj: Any, deployment_name: str) -> dict[str, Any] | None:
    """The OpenAPI schema of a flow's parameters, as Prefect builds it; ``None`` if it cannot."""
    try:
        from prefect.utilities.callables import parameter_schema

        schema = parameter_schema(getattr(flow_obj, "fn", flow_obj)).model_dump_for_openapi()
    except Exception as e:
        logger.warning(
            "Could not build the parameter schema of '%s': %s: %s",
            deployment_name,
            type(e).__name__,
            e,
        )
        return None
    return schema


async def _require_flow_file(file_path: Path) -> None:
    if not await asyncio.to_thread(file_path.exists):
        raise NotFoundError(f"Flow file not found: {file_path}")


@contextmanager
def _load_flow_function(file_path: Path, flow_function_name: str) -> Generator[Any]:
    """Import a flow file and yield its flow function while the module is in ``sys.modules``.

    The module stays registered for the whole ``with`` block, not only during import:
    ``dataclasses`` looks the defining module up in ``sys.modules`` while processing a class
    under postponed annotations, and pydantic does the same to resolve forward references
    when Prefect builds the parameter schema (without it the schema silently loses the
    referenced models). Each load uses a unique module name so concurrent registrations
    do not see each other's module.
    """
    module_name = f"qdash_deployment_flow_{uuid_module.uuid4().hex}"
    spec = importlib.util.spec_from_file_location(module_name, file_path)
    if spec is None or spec.loader is None:
        raise ValidationError(f"Could not load module from {file_path}")

    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
        if not hasattr(module, flow_function_name):
            raise ValidationError(f"Flow function '{flow_function_name}' not found in {file_path}")
        yield getattr(module, flow_function_name)
    finally:
        sys.modules.pop(module_name, None)


@app.post("/register-deployment")
async def register_deployment(request: RegisterDeploymentRequest) -> RegisterDeploymentResponse:
    """Register a user flow as a Prefect deployment.

    Args:
    ----
        request: Registration request with file path and flow name

    Returns:
    -------
        Deployment ID and name

    """
    try:
        file_path = Path(request.file_path)
        await _require_flow_file(file_path)

        # Create deployment name
        deployment_name = request.deployment_name or request.flow_function_name

        logger.info("Creating deployment '%s' from %s", deployment_name, file_path)

        # Create entrypoint string: relative_path:function_name
        # Working directory is configured via QDASH_WORKFLOW_DIR
        working_dir = get_path_resolver().workflow_dir
        try:
            relative_path = file_path.relative_to(working_dir)
        except ValueError:
            # If file is not under working_dir, use absolute path
            relative_path = file_path

        entrypoint = f"{relative_path}:{request.flow_function_name}"

        logger.info("Using entrypoint: %s", entrypoint)

        # Record the flow's parameter schema on the deployment, so the API can see which
        # parameters this registered code accepts (a stored pipeline plan is only dispatched to
        # a deployment that advertises the approved-plan contract). It is recorded, not
        # enforced: Prefect does not validate run parameters against it, as before.
        with _load_flow_function(file_path, request.flow_function_name) as flow_obj:
            openapi_schema = _parameter_openapi_schema(flow_obj, deployment_name)

        # Preserve existing cron schedules and parameters before replacing the deployment.
        # In Prefect 3, schedules and parameters live on the deployment object, so
        # deleting + recreating it would silently drop any cron schedule the user set
        # (see issue #793). We capture them here and re-apply them to the new deployment.
        # Note: there is a small read->delete window where a concurrent change to the
        # old deployment could be lost; deployment edits are not expected to race in
        # practice, so this is accepted rather than locked.
        preserved_schedules: list[DeploymentScheduleCreate] = []
        preserved_parameters: dict[str, Any] | None = None
        if request.old_deployment_id is not None and request.old_deployment_id != "":
            # Parse to UUID up front so a malformed id fails fast and validated,
            # rather than being passed downstream as an unchecked string.
            old_deployment_id = uuid_module.UUID(request.old_deployment_id)

            try:
                preserved_schedules, preserved_parameters = await _capture_deployment_state(
                    old_deployment_id
                )
                if preserved_schedules:
                    logger.info(
                        "Preserving %s schedule(s) and parameters from old deployment %s",
                        len(preserved_schedules),
                        request.old_deployment_id,
                    )
            except Exception as e:
                logger.warning(
                    "Failed to read old deployment %s for schedule preservation: %s: %s",
                    request.old_deployment_id,
                    type(e).__name__,
                    e,
                )

            # Delete old deployment now that its schedules/parameters are captured.
            try:
                logger.info("Attempting to delete old deployment: %s", request.old_deployment_id)
                async with get_client() as client:
                    await client.delete_deployment(old_deployment_id)
                    logger.info("Deleted old deployment: %s", request.old_deployment_id)
            except Exception as e:
                logger.warning(
                    "Failed to delete old deployment %s: %s: %s",
                    request.old_deployment_id,
                    type(e).__name__,
                    e,
                )

        # Register flow and create deployment using Prefect 3 client API
        logger.info("Creating deployment with work pool: %s", WORK_POOL_NAME)
        async with get_client() as client:
            await _ensure_work_pool(client)

            # Register the flow (returns existing if same name)
            flow_id = await client.create_flow(flow_obj)
            logger.info("Flow registered with ID: %s", flow_id)

            # Create deployment via client API, carrying over any preserved
            # schedules and parameters from the previous deployment (issue #793).
            deployment_id = await client.create_deployment(
                flow_id=flow_id,
                name=deployment_name,
                work_pool_name=WORK_POOL_NAME,
                entrypoint=entrypoint,
                path=str(working_dir),
                schedules=preserved_schedules or None,
                parameters=preserved_parameters,
                parameter_openapi_schema=openapi_schema,
                enforce_parameter_schema=False,
            )

        logger.info("Deployment created successfully: %s", deployment_id)

        return RegisterDeploymentResponse(
            deployment_id=str(deployment_id),
            deployment_name=deployment_name,
        )

    except FileNotFoundError as e:
        logger.exception("File not found")
        raise NotFoundError(f"Flow file not found: {request.file_path}") from e
    except AppError:
        raise
    except Exception as e:
        raise OperationFailedError(
            code="deployment_register_failed", message="Failed to register deployment"
        ) from e


@app.get("/health")
async def health() -> dict[str, Any]:
    """Health check endpoint."""
    return {"status": "healthy"}


# ============================================================================
# Schedule Management Endpoints
# ============================================================================


class SetScheduleRequest(BaseModel):
    """Request to set a schedule on a deployment."""

    deployment_id: str
    cron: str
    timezone: str = "Asia/Tokyo"
    active: bool = True
    parameters: dict[str, Any] | None = None


class SetScheduleResponse(BaseModel):
    """Response from setting a schedule."""

    deployment_id: str
    cron: str
    active: bool
    message: str
    schedule_id: str | None = None


class CreateScheduledRunRequest(BaseModel):
    """Request to create a scheduled flow run."""

    deployment_id: str
    scheduled_time: str  # ISO format
    parameters: dict[str, Any] | None = None


class CreateScheduledRunResponse(BaseModel):
    """Response from creating a scheduled run."""

    flow_run_id: str
    scheduled_time: str
    message: str


def _reject_duplicate_schedule(
    existing_schedules: list[Any], request: SetScheduleRequest, deployment_name: str
) -> None:
    for existing in existing_schedules:
        existing_cron = getattr(existing.schedule, "cron", None)
        existing_timezone = getattr(existing.schedule, "timezone", None)
        if existing_cron == request.cron and existing_timezone == request.timezone:
            raise ConflictError(
                f"A schedule with cron '{request.cron}' and timezone "
                f"'{request.timezone}' already exists on deployment "
                f"{deployment_name}"
            )


@app.post("/set-schedule")
async def set_schedule(request: SetScheduleRequest) -> SetScheduleResponse:
    """Set or update a cron schedule on a deployment.

    In Prefect 3, schedules are managed via dedicated schedule APIs
    rather than the deployment update API.

    Args:
    ----
        request: Schedule configuration request

    Returns:
    -------
        Schedule configuration response

    """
    from prefect.client.schemas.schedules import CronSchedule

    try:
        logger.info("Setting schedule for deployment %s", request.deployment_id)
        logger.info(
            "Cron: %s, Timezone: %s, Active: %s", request.cron, request.timezone, request.active
        )

        cron_schedule = CronSchedule(cron=request.cron, timezone=request.timezone)
        deployment_id = uuid_module.UUID(request.deployment_id)

        async with get_client() as client:
            # Read existing deployment to verify it exists
            try:
                target_deployment = await client.read_deployment(deployment_id)
                logger.info("Found deployment: %s", target_deployment.name)
            except Exception as e:
                logger.exception("Failed to read deployment %s", request.deployment_id)
                raise NotFoundError(f"Deployment not found: {request.deployment_id}") from e

            try:
                existing_schedules = await client.read_deployment_schedules(deployment_id)
                _reject_duplicate_schedule(existing_schedules, request, target_deployment.name)

                schedules: list[tuple[Any, bool]] = [(cron_schedule, request.active)]
                created = await client.create_deployment_schedules(
                    deployment_id,
                    schedules,
                )
                schedule_id = str(created[0].id) if created else None
                logger.info("Successfully created deployment schedule: %s", schedule_id)

                # Update parameters via direct API call if provided
                if request.parameters is not None and len(request.parameters) > 0:
                    logger.info("Updating deployment parameters: %s", request.parameters)
                    response = await client._client.patch(
                        f"/deployments/{request.deployment_id}",
                        json={"parameters": request.parameters},
                    )
                    response.raise_for_status()
                    logger.info("Successfully updated deployment parameters")
            except AppError:
                raise
            except Exception as e:
                raise OperationFailedError(
                    code="deployment_schedule_update_failed",
                    message="Failed to update deployment schedule",
                ) from e

            logger.info(
                "Set schedule on deployment %s: cron=%s, active=%s",
                request.deployment_id,
                request.cron,
                request.active,
            )

            return SetScheduleResponse(
                deployment_id=request.deployment_id,
                cron=request.cron,
                active=request.active,
                schedule_id=schedule_id,
                message=f"Schedule set successfully on deployment {target_deployment.name}",
            )

    except AppError:
        raise
    except Exception as e:
        raise OperationFailedError(
            code="deployment_schedule_set_failed", message="Failed to set deployment schedule"
        ) from e


@app.post("/create-scheduled-run")
async def create_scheduled_run(request: CreateScheduledRunRequest) -> CreateScheduledRunResponse:
    """Create a one-time scheduled flow run.

    Args:
    ----
        request: Scheduled run request

    Returns:
    -------
        Scheduled run response with flow_run_id

    """
    from datetime import datetime

    from prefect.states import Scheduled

    try:
        logger.info("Creating scheduled run for deployment %s", request.deployment_id)
        logger.info("Scheduled time: %s", request.scheduled_time)

        try:
            scheduled_time = datetime.fromisoformat(request.scheduled_time)
            logger.info("Parsed scheduled time: %s", scheduled_time)
        except (TypeError, ValueError) as e:
            raise ValidationError(f"Invalid scheduled_time format: {e!s}") from e

        async with get_client() as client:
            try:
                deployment_id = uuid_module.UUID(request.deployment_id)
                flow_run = await client.create_flow_run_from_deployment(
                    deployment_id=deployment_id,
                    state=Scheduled(scheduled_time=scheduled_time),
                    parameters=request.parameters or {},
                )
                logger.info("Successfully created scheduled run %s", flow_run.id)
            except Exception as e:
                raise OperationFailedError(
                    code="scheduled_run_create_failed", message="Failed to create flow run"
                ) from e

            logger.info("Created scheduled run %s for %s", flow_run.id, scheduled_time)

            return CreateScheduledRunResponse(
                flow_run_id=str(flow_run.id),
                scheduled_time=request.scheduled_time,
                message=f"Flow run scheduled successfully for {scheduled_time}",
            )

    except AppError:
        raise
    except Exception as e:
        raise OperationFailedError(
            code="scheduled_run_create_failed", message="Failed to create scheduled run"
        ) from e
