"""Service for flow scheduling operations."""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

import httpx
from croniter import croniter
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

from qdash.api.lib.errors import (
    AppError,
    ConflictError,
    ExternalDependencyError,
    NotFoundError,
    OperationFailedError,
    ValidationError,
)
from qdash.api.schemas.flow import (
    DeleteScheduleResponse,
    FlowScheduleSummary,
    ListFlowSchedulesResponse,
    ScheduleFlowRequest,
    ScheduleFlowResponse,
    UpdateScheduleRequest,
    UpdateScheduleResponse,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from qdash.dbmodel.flow import FlowDocument
    from qdash.repository import MongoFlowRepository

logger = logging.getLogger("uvicorn.app")

# The most rows one Prefect filter request may ask for (PREFECT_API_DEFAULT_LIMIT).
_PREFECT_PAGE_SIZE = 200


def _target_chip_id(parameters: dict[str, Any] | None, flow: FlowDocument) -> str | None:
    """Return the chip a schedule targets: its own chip_id parameter, else the flow's chip."""
    chip_id = (parameters or {}).get("chip_id") or getattr(flow, "chip_id", None)
    return str(chip_id) if chip_id else None


def _iter_cron_schedules(schedules: list[Any]) -> Iterator[Any]:
    """Yield deployment schedules that carry a cron expression.

    In Prefect 3, schedules is a list of DeploymentSchedule objects, each with
    a .schedule attribute (CronSchedule/IntervalSchedule/etc.) and an .active
    attribute. A deployment can hold multiple cron schedules.
    """
    for sched in schedules:
        if hasattr(sched.schedule, "cron"):
            yield sched


def _cron_summaries(deployment: Any, flow: FlowDocument) -> Iterator[FlowScheduleSummary]:
    """Yield a summary for each cron schedule on the flow's deployment."""
    for sched in _iter_cron_schedules(deployment.schedules or []):
        yield FlowScheduleSummary(
            schedule_id=str(sched.id),
            flow_name=flow.name,
            schedule_type="cron",
            cron=sched.schedule.cron,
            next_run=None,
            active=sched.active,
            created_at=sched.created or deployment.created or datetime.now(UTC),
            chip_id=_target_chip_id(getattr(sched, "parameters", None), flow),
        )


def _one_time_summaries(
    flow_runs: list[Any], now: datetime, flow: FlowDocument
) -> Iterator[FlowScheduleSummary]:
    """Yield a summary for each flow run still scheduled to start after ``now``."""
    for flow_run in flow_runs:
        if flow_run.next_scheduled_start_time and flow_run.next_scheduled_start_time > now:
            yield FlowScheduleSummary(
                schedule_id=str(flow_run.id),
                flow_name=flow.name,
                schedule_type="one-time",
                cron=None,
                next_run=flow_run.next_scheduled_start_time,
                active=True,
                created_at=flow_run.created or datetime.now(UTC),
                chip_id=_target_chip_id(flow_run.parameters, flow),
            )


def _flows_by_deployment(flows: list[FlowDocument]) -> dict[uuid.UUID, list[FlowDocument]]:
    """The project's flows grouped by deployment UUID, skipping flows without a valid one."""
    grouped: dict[uuid.UUID, list[FlowDocument]] = {}
    for flow in flows:
        if flow.deployment_id is None or flow.deployment_id == "":
            continue
        try:
            deployment_uuid = uuid.UUID(flow.deployment_id)
        except ValueError:
            logger.warning(
                "Skipping flow '%s' with invalid deployment ID %s", flow.name, flow.deployment_id
            )
            continue
        grouped.setdefault(deployment_uuid, []).append(flow)
    return grouped


def _upcoming_runs_filter(now: datetime) -> FlowRunFilter:
    """Flow runs still in the Scheduled state that start after ``now``."""
    return FlowRunFilter(
        state=FlowRunFilterState(type=FlowRunFilterStateType(any_=[StateType.SCHEDULED])),
        next_scheduled_start_time=FlowRunFilterNextScheduledStartTime.model_validate(
            {"after_": now}
        ),
    )


async def _read_deployments_batched(client: Any, deployment_uuids: list[uuid.UUID]) -> list[Any]:
    """Read the given deployments with one filtered request per page of IDs."""
    deployments: list[Any] = []
    for start in range(0, len(deployment_uuids), _PREFECT_PAGE_SIZE):
        chunk = deployment_uuids[start : start + _PREFECT_PAGE_SIZE]
        deployments.extend(
            await client.read_deployments(
                deployment_filter=DeploymentFilter(id=DeploymentFilterId(any_=chunk)),
                limit=len(chunk),
            )
        )
    return deployments


async def _read_upcoming_runs_batched(
    client: Any, deployment_uuids: list[uuid.UUID], now: datetime, wanted: int
) -> list[Any]:
    """The ``wanted`` soonest upcoming runs across the deployments, paged by Prefect's limit."""
    runs: list[Any] = []
    while len(runs) < wanted:
        page_size = min(wanted - len(runs), _PREFECT_PAGE_SIZE)
        page = await client.read_flow_runs(
            deployment_filter=DeploymentFilter(id=DeploymentFilterId(any_=deployment_uuids)),
            flow_run_filter=_upcoming_runs_filter(now),
            sort=FlowRunSort.NEXT_SCHEDULED_START_TIME_ASC,
            limit=page_size,
            offset=len(runs),
        )
        runs.extend(page)
        if len(page) < page_size:
            break
    return runs


def _deployment_uuid(deployment_id: str) -> uuid.UUID:
    """The flow's deployment ID as a UUID; a stored ID that is not one asks for a re-save."""
    try:
        return uuid.UUID(deployment_id)
    except ValueError as exc:
        raise ValidationError(
            f"Invalid deployment ID '{deployment_id}'. Please re-save the flow."
        ) from exc


def _reject_duplicate_cron(schedules: list[Any], name: str, cron: str, timezone: str) -> None:
    """Refuse with 409 a cron schedule the deployment already has in the same timezone."""
    for schedule in _iter_cron_schedules(schedules):
        if schedule.schedule.cron == cron and schedule.schedule.timezone == timezone:
            raise ConflictError(
                f"A schedule with cron '{cron}' and timezone '{timezone}'"
                f" already exists on flow '{name}'"
            )


def _refuse_activating_archived(flow: FlowDocument, *, active: bool) -> None:
    """Refuse to activate a schedule of an archived flow; pausing one is still allowed."""
    if flow.is_archived and active:
        raise ValidationError(
            f"Flow '{flow.name}' is archived. Restore it before activating its schedules."
        )


def _flow_archived_for_scheduling(name: str) -> ValidationError:
    """The refusal of a new or reactivated schedule for an archived flow."""
    return ValidationError(f"Flow '{name}' is archived. Restore it before scheduling it.")


def _upstream_detail(response: httpx.Response, fallback: str) -> str:
    """Return the ``detail`` string of a Prefect API error body, else ``fallback``."""
    try:
        body = response.json()
    except ValueError:
        return fallback
    detail = body.get("detail") if isinstance(body, dict) else None
    return detail if isinstance(detail, str) and detail else fallback


def _schedule_creation_error(error: httpx.HTTPStatusError, action: str) -> AppError:
    """Map a Prefect API error response to the matching ``AppError``.

    A 4xx answer carries a client-facing ``detail`` that is passed on; a 5xx answer's body is
    kept out of the response and only its traceback is logged by the boundary handler.
    """
    status = error.response.status_code
    if status >= 500 or status < 400:
        return OperationFailedError(code="schedule_create_failed", message=f"Failed to {action}")
    detail = f"Failed to {action}: {_upstream_detail(error.response, f'HTTP {status}')}"
    if status == 409:
        return ConflictError(detail)
    if status == 404:
        return NotFoundError(detail)
    if status == 400:
        return ValidationError(detail)
    return ValidationError(detail, status_code=status)


class FlowScheduleService:
    """Service for flow schedule management (cron and one-time)."""

    def __init__(
        self,
        flow_repository: MongoFlowRepository,
    ) -> None:
        """Initialize the service with a flow repository."""
        self._flow_repo = flow_repository

    async def schedule_flow(
        self,
        name: str,
        request: ScheduleFlowRequest,
        username: str,
        project_id: str,
    ) -> ScheduleFlowResponse:
        """Schedule a Flow execution with cron or one-time schedule.

        Parameters
        ----------
        name : str
            Flow name.
        request : ScheduleFlowRequest
            Schedule request.
        username : str
            The username of the user creating the schedule.
        project_id : str
            The project ID.

        Returns
        -------
        ScheduleFlowResponse
            Schedule response with schedule_id and details.

        """
        if (request.cron is None or request.cron == "") and (
            request.scheduled_time is None or request.scheduled_time == ""
        ):
            raise ValidationError("Either 'cron' or 'scheduled_time' must be provided")
        if (request.cron is not None and request.cron != "") and (
            request.scheduled_time is not None and request.scheduled_time != ""
        ):
            raise ValidationError("Cannot provide both 'cron' and 'scheduled_time'")

        flow = await asyncio.to_thread(self._flow_repo.find_by_project_and_name, project_id, name)
        if flow is None:
            raise NotFoundError(f"Flow '{name}' not found")

        if flow.is_archived:
            raise _flow_archived_for_scheduling(name)

        if flow.deployment_id is None or flow.deployment_id == "":
            raise ValidationError(f"Flow '{name}' has no deployment. Please re-save the flow.")

        # Verify deployment exists in Prefect
        try:
            async with get_client() as prefect_client:
                await prefect_client.read_deployment(flow.deployment_id)
                logger.info("Verified deployment %s exists in Prefect", flow.deployment_id)
        except Exception as e:
            logger.exception("Deployment %s not found in Prefect", flow.deployment_id)
            raise ValidationError(
                f"Flow '{name}' deployment not found in Prefect. Please re-save the flow."
            ) from e

        # Merge parameters
        parameters: dict[str, Any] = {
            "chip_id": flow.chip_id,
            **flow.default_parameters,
            **request.parameters,
            "username": username,
            "flow_name": name,
            "project_id": project_id,
        }
        if "tags" not in parameters and flow.tags:
            parameters["tags"] = flow.tags

        logger.info("Scheduling flow '%s' with parameters: %s", name, parameters)

        if request.cron is not None and request.cron != "":
            response = await self._schedule_cron(name, request, flow.deployment_id, parameters)
        elif request.scheduled_time is not None and request.scheduled_time != "":
            response = await self._schedule_one_time(name, request, flow.deployment_id, parameters)
        else:
            raise OperationFailedError(
                code="schedule_create_failed", message="Unexpected error in schedule creation"
            )

        # An archive records itself before it stops the flow's schedules, so one this re-read
        # misses stops the new schedule itself; one it sees may have stopped them before this
        # write, so remove the new schedule and refuse.
        if await self._archived_meanwhile(project_id, name):
            await self._remove_new_schedule(name, flow.deployment_id, response)
            raise _flow_archived_for_scheduling(name)
        return response

    async def list_all_schedules(
        self,
        username: str,
        project_id: str,
        limit: int = 50,
        offset: int = 0,
    ) -> ListFlowSchedulesResponse:
        """List all Flow schedules for the current project.

        Parameters
        ----------
        username : str
            The username of the requesting user.
        project_id : str
            The project ID.
        limit : int
            Maximum number of schedules (max 100).
        offset : int
            Number to skip.

        Returns
        -------
        ListFlowSchedulesResponse
            List of all flow schedules.

        """
        limit = min(limit, 100)
        # Archived flows keep their (paused) schedules visible so they can be deleted.
        flows = await asyncio.to_thread(
            self._flow_repo.list_by_project, project_id, include_archived=True
        )
        flows_by_deployment = _flows_by_deployment(flows)
        deployment_uuids = list(flows_by_deployment)

        if not deployment_uuids:
            return ListFlowSchedulesResponse(schedules=[])

        all_schedules: list[FlowScheduleSummary] = []

        # One filtered request each for the deployments and their upcoming runs, instead of
        # two requests per flow.
        async with get_client() as client:
            try:
                deployments = {
                    deployment.id: deployment
                    for deployment in await _read_deployments_batched(client, deployment_uuids)
                }
                for deployment_uuid, deployment_flows in flows_by_deployment.items():
                    deployment = deployments.get(deployment_uuid)
                    if deployment is None:
                        logger.warning("Deployment %s not found in Prefect", deployment_uuid)
                        continue
                    for flow in deployment_flows:
                        all_schedules.extend(_cron_summaries(deployment, flow))
            except Exception as e:
                logger.warning("Failed to read deployment schedules: %s", e)

            try:
                now = datetime.now(UTC)
                # Cron summaries sort after every run, so the page needs at most the
                # ``offset + limit`` soonest runs.
                flow_runs = await _read_upcoming_runs_batched(
                    client, deployment_uuids, now, offset + limit
                )
                for flow_run in flow_runs:
                    for flow in flows_by_deployment.get(flow_run.deployment_id, []):
                        all_schedules.extend(_one_time_summaries([flow_run], now, flow))
            except Exception as e:
                logger.warning("Failed to read scheduled flow runs: %s", e)

        all_schedules.sort(
            key=lambda x: (
                x.next_run is None,
                x.next_run or datetime.min.replace(tzinfo=UTC),
            )
        )

        paginated_schedules = all_schedules[offset : offset + limit]
        return ListFlowSchedulesResponse(schedules=paginated_schedules)

    async def list_flow_schedules(
        self,
        name: str,
        username: str,
        project_id: str,
        limit: int = 50,
        offset: int = 0,
    ) -> ListFlowSchedulesResponse:
        """List all schedules for a specific Flow.

        Parameters
        ----------
        name : str
            Flow name.
        username : str
            The username of the requesting user.
        project_id : str
            The project ID.
        limit : int
            Maximum number (max 100).
        offset : int
            Number to skip.

        Returns
        -------
        ListFlowSchedulesResponse
            List of schedules for the flow.

        """
        limit = min(limit, 100)

        flow = await asyncio.to_thread(self._flow_repo.find_by_project_and_name, project_id, name)
        if flow is None:
            raise NotFoundError(f"Flow '{name}' not found")

        if flow.deployment_id is None or flow.deployment_id == "":
            return ListFlowSchedulesResponse(schedules=[])

        schedules: list[FlowScheduleSummary] = []

        async with get_client() as client:
            # Get cron schedules (Prefect 3: deployment.schedules is a list)
            try:
                deployment = await client.read_deployment(flow.deployment_id)
                schedules.extend(_cron_summaries(deployment, flow))
            except Exception as e:
                logger.warning("Failed to read deployment schedule: %s", e)

            try:
                now = datetime.now(UTC)
                flow_runs = await client.read_flow_runs(
                    deployment_filter=DeploymentFilter(
                        id=DeploymentFilterId(any_=[uuid.UUID(flow.deployment_id)])
                    ),
                    flow_run_filter=_upcoming_runs_filter(now),
                    sort=FlowRunSort.NEXT_SCHEDULED_START_TIME_ASC,
                    limit=limit,
                    offset=offset,
                )

                schedules.extend(_one_time_summaries(flow_runs, now, flow))
            except Exception as e:
                logger.warning("Failed to read scheduled flow runs: %s", e)

        return ListFlowSchedulesResponse(schedules=schedules)

    async def update_schedule(
        self,
        schedule_id: str,
        request: UpdateScheduleRequest,
        username: str,
        project_id: str,
    ) -> UpdateScheduleResponse:
        """Update a Flow schedule (cron schedules only).

        In Prefect 3, schedules are managed via dedicated schedule APIs.

        Parameters
        ----------
        schedule_id : str
            Schedule ID (Prefect deployment schedule UUID).
        request : UpdateScheduleRequest
            Update request.
        username : str
            The username of the user updating the schedule.
        project_id : str
            The project ID.

        Returns
        -------
        UpdateScheduleResponse
            Success message.

        """
        async with get_client() as client:
            try:
                flow, deployment_uuid, schedule = await self._require_cron_schedule(
                    client, schedule_id, project_id
                )
                _refuse_activating_archived(flow, active=request.active)

                if request.cron is not None and request.cron != "":
                    self._validate_cron(request.cron)
                    cron_schedule = CronSchedule(cron=request.cron, timezone=request.timezone)
                    await client.update_deployment_schedule(
                        deployment_uuid,
                        schedule.id,
                        active=request.active,
                        schedule=cron_schedule,
                    )
                else:
                    await client.update_deployment_schedule(
                        deployment_uuid,
                        schedule.id,
                        active=request.active,
                    )

                if request.active:
                    await self._pause_if_archived_meanwhile(
                        client, project_id, flow.name, deployment_uuid, schedule.id
                    )

                logger.info("Updated schedule: %s", schedule_id)
                return UpdateScheduleResponse(
                    message="Schedule updated successfully",
                    schedule_id=schedule_id,
                )

            except AppError:
                raise
            except Exception as e:
                raise OperationFailedError(
                    code="schedule_update_failed", message="Failed to update schedule"
                ) from e

    async def delete_schedule(
        self,
        schedule_id: str,
        username: str,
        project_id: str,
    ) -> DeleteScheduleResponse:
        """Delete a Flow schedule (cron or one-time).

        Parameters
        ----------
        schedule_id : str
            Schedule ID (Prefect deployment schedule UUID for cron, flow_run_id
            for one-time). Only the matched cron schedule is deleted; other
            schedules on the same deployment are left untouched.
        username : str
            The username of the user deleting the schedule.
        project_id : str
            The project ID.

        Returns
        -------
        DeleteScheduleResponse
            Response with schedule type information.

        """
        async with get_client() as client:
            resolved = await self._resolve_cron_schedule(client, schedule_id, project_id)
            if resolved:
                _flow, deployment_uuid, schedule = resolved
                await client.delete_deployment_schedule(deployment_uuid, schedule.id)
                logger.info("Deleted cron schedule: %s", schedule_id)
                return DeleteScheduleResponse(
                    message="Cron schedule deleted successfully",
                    schedule_id=schedule_id,
                    schedule_type="cron",
                )

            # Try as flow_run_id (one-time schedule)
            try:
                flow_run_id = uuid.UUID(schedule_id)
                flow_run = await client.read_flow_run(flow_run_id)

                if flow_run.deployment_id:
                    await self._require_project_deployment(str(flow_run.deployment_id), project_id)

                await client.delete_flow_run(flow_run_id)
                logger.info("Deleted one-time schedule: %s", schedule_id)
                return DeleteScheduleResponse(
                    message="One-time schedule deleted successfully",
                    schedule_id=schedule_id,
                    schedule_type="one-time",
                )

            except AppError:
                raise
            except ValueError:
                raise ValidationError("Invalid schedule_id format") from None
            except Exception as e:
                logger.exception("Failed to delete schedule")
                raise NotFoundError("Schedule not found") from e

    # --- Private helpers ---

    async def _archived_meanwhile(self, project_id: str, name: str) -> bool:
        """Whether the flow, read again now, has been archived."""
        current = await asyncio.to_thread(
            self._flow_repo.find_by_project_and_name, project_id, name
        )
        return current is not None and current.is_archived

    async def _pause_if_archived_meanwhile(
        self,
        client: Any,
        project_id: str,
        name: str,
        deployment_uuid: uuid.UUID,
        schedule_id: uuid.UUID,
    ) -> None:
        """Pause a just-activated schedule again, and refuse, if the flow was archived meanwhile.

        An archive records itself before it stops the flow's schedules, so an archive this
        re-read does not see stops this schedule itself, and one it does see may have read the
        schedules before this activation; pausing again covers that case.
        """
        if not await self._archived_meanwhile(project_id, name):
            return
        try:
            await client.update_deployment_schedule(deployment_uuid, schedule_id, active=False)
        except Exception as exc:
            logger.exception("Failed to pause schedule %s of archived flow '%s'", schedule_id, name)
            raise ExternalDependencyError(
                f"Flow '{name}' was archived while its schedule was being activated, and"
                " the schedule could not be paused again; it may still be active."
                " Archive the flow again to stop it."
            ) from exc
        raise _flow_archived_for_scheduling(name)

    @staticmethod
    async def _remove_new_schedule(
        name: str, deployment_id: str, response: ScheduleFlowResponse
    ) -> None:
        """Delete a schedule just created for a flow that was archived meanwhile."""
        try:
            async with get_client() as client:
                if response.schedule_type == "cron":
                    await client.delete_deployment_schedule(
                        uuid.UUID(deployment_id), uuid.UUID(response.schedule_id)
                    )
                else:
                    await client.delete_flow_run(uuid.UUID(response.schedule_id))
        except Exception as exc:
            logger.exception(
                "Failed to remove schedule %s of archived flow '%s'", response.schedule_id, name
            )
            raise ExternalDependencyError(
                f"Flow '{name}' was archived while it was being scheduled, and the new"
                " schedule could not be removed. Archive the flow again to stop it."
            ) from exc
        logger.info(
            "Removed schedule %s of flow '%s', archived while scheduling",
            response.schedule_id,
            name,
        )

    async def _require_cron_schedule(
        self,
        client: Any,
        schedule_id: str,
        project_id: str,
    ) -> tuple[FlowDocument, uuid.UUID, Any]:
        """Resolve a cron schedule like ``_resolve_cron_schedule``, or raise a 404."""
        resolved = await self._resolve_cron_schedule(client, schedule_id, project_id)
        if not resolved:
            raise NotFoundError("Schedule not found")
        return resolved

    async def _require_project_deployment(self, deployment_id: str, project_id: str) -> None:
        """Raise a 404 unless the deployment belongs to a flow of the project."""
        flow = await asyncio.to_thread(
            self._flow_repo.find_one, {"project_id": project_id, "deployment_id": deployment_id}
        )
        if flow is None:
            raise NotFoundError("Schedule not found")

    async def _resolve_cron_schedule(
        self,
        client: Any,
        schedule_id: str,
        project_id: str,
    ) -> tuple[FlowDocument, uuid.UUID, Any] | None:
        """Resolve a schedule UUID to its owning flow, deployment, and schedule.

        Prefect has no lookup by schedule id alone, so this scans the project's
        flows and reads each deployment's schedules; project flow counts are
        expected to stay small.
        """
        try:
            schedule_uuid = uuid.UUID(schedule_id)
        except ValueError:
            return None

        flows = await asyncio.to_thread(
            self._flow_repo.list_by_project, project_id, include_archived=True
        )
        for flow in flows:
            if flow.deployment_id is None or flow.deployment_id == "":
                continue
            try:
                deployment_uuid = uuid.UUID(flow.deployment_id)
                schedules = await client.read_deployment_schedules(deployment_uuid)
            except Exception as e:
                logger.debug("Failed to read schedules for flow '%s': %s", flow.name, e)
                continue

            for schedule in schedules:
                if schedule.id == schedule_uuid:
                    return flow, deployment_uuid, schedule

        return None

    async def _schedule_cron(
        self,
        name: str,
        request: ScheduleFlowRequest,
        deployment_id: str,
        parameters: dict[str, Any],
    ) -> ScheduleFlowResponse:
        """Add a cron schedule to the flow's deployment and store the run parameters on it."""
        self._validate_cron(request.cron)
        cron = request.cron or ""
        deployment_uuid = _deployment_uuid(deployment_id)

        try:
            async with get_client() as client:
                existing = await client.read_deployment_schedules(deployment_uuid)
                _reject_duplicate_cron(existing, name, cron, request.timezone)
                created = await client.create_deployment_schedules(
                    deployment_uuid,
                    [(CronSchedule(cron=cron, timezone=request.timezone), request.active)],
                )
                if parameters:
                    await client.update_deployment(
                        deployment_uuid, DeploymentUpdate(parameters=parameters)
                    )
        except AppError:
            raise
        except httpx.HTTPStatusError as e:
            raise _schedule_creation_error(e, "set cron schedule") from e
        except Exception as e:
            raise OperationFailedError(
                code="schedule_create_failed", message="Failed to set cron schedule"
            ) from e

        schedule_id = str(created[0].id) if created else deployment_id
        logger.info("Set cron schedule for flow '%s': %s (%s)", name, cron, schedule_id)

        next_run: datetime | None = None
        try:
            next_run = croniter(cron, datetime.now(UTC)).get_next(datetime)
        except Exception as e:
            logger.warning("Failed to calculate next run time: %s", e)

        return ScheduleFlowResponse(
            schedule_id=schedule_id,
            flow_name=name,
            schedule_type="cron",
            cron=request.cron,
            next_run=next_run,
            active=request.active,
            message=f"Cron schedule set successfully for flow '{name}'",
        )

    async def _schedule_one_time(
        self,
        name: str,
        request: ScheduleFlowRequest,
        deployment_id: str,
        parameters: dict[str, Any],
    ) -> ScheduleFlowResponse:
        """Create a flow run of the deployment in the Scheduled state for the given time."""
        scheduled_dt = self._parse_scheduled_time(request.scheduled_time)
        # Report the time back timezone-aware, as it was interpreted.
        request.scheduled_time = scheduled_dt.isoformat()
        deployment_uuid = _deployment_uuid(deployment_id)

        try:
            async with get_client() as client:
                flow_run = await client.create_flow_run_from_deployment(
                    deployment_id=deployment_uuid,
                    state=Scheduled(scheduled_time=scheduled_dt),
                    parameters=parameters,
                )
        except httpx.HTTPStatusError as e:
            raise _schedule_creation_error(e, "create one-time schedule") from e
        except Exception as e:
            raise OperationFailedError(
                code="schedule_create_failed", message="Failed to create one-time schedule"
            ) from e

        logger.info("Created one-time schedule for flow '%s': %s", name, request.scheduled_time)
        return ScheduleFlowResponse(
            schedule_id=str(flow_run.id),
            flow_name=name,
            schedule_type="one-time",
            cron=None,
            next_run=scheduled_dt,
            active=True,
            message=f"One-time schedule created successfully for flow '{name}'",
        )

    @staticmethod
    def _validate_cron(cron: str | None) -> None:
        """Validate a cron expression."""
        if cron is None or cron == "":
            return
        try:
            croniter(cron)
        except ValueError as e:
            raise ValidationError(f"Invalid cron expression '{cron}': {e!s}") from e

    @staticmethod
    def _parse_scheduled_time(scheduled_time_str: str | None) -> datetime:
        """Parse and validate a scheduled time string.

        Returns a timezone-aware datetime in the future.
        """
        if scheduled_time_str is None or scheduled_time_str == "":
            raise ValidationError("scheduled_time is required")

        try:
            jst = ZoneInfo("Asia/Tokyo")

            has_timezone = "Z" in scheduled_time_str or (
                "+" in scheduled_time_str[10:]
                or (scheduled_time_str.count("-") > 2 and "-" in scheduled_time_str[19:])
            )

            if not has_timezone:
                naive_dt = datetime.fromisoformat(scheduled_time_str)
                scheduled_dt = naive_dt.replace(tzinfo=jst)
            else:
                scheduled_dt = datetime.fromisoformat(scheduled_time_str)

            now = datetime.now(UTC)
            if scheduled_dt <= now:
                raise ValidationError(
                    f"Scheduled time must be in the future. Provided: {scheduled_time_str} "
                    f"(interpreted as {scheduled_dt.isoformat()}), Current UTC: {now.isoformat()}"
                )
        except ValueError as e:
            raise ValidationError(f"Invalid scheduled_time format: {e!s}") from e
        return scheduled_dt
