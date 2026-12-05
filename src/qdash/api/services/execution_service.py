"""Execution service for QDash API.

This module provides business logic for execution operations,
abstracting away the repository layer from the routers.
"""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime, time, timedelta
from time import monotonic
from typing import TYPE_CHECKING, Any, cast
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException
from prefect.client.orchestration import get_client
from prefect.client.schemas.filters import FlowRunFilter, FlowRunFilterId
from prefect.states import Cancelling

from qdash.api.schemas.execution import (
    CancelExecutionResponse,
    ExecutionActivityDay,
    ExecutionActivityGranularity,
    ExecutionActivityResponse,
    ExecutionAgentSessionLink,
    ExecutionLockStatusResponse,
    ExecutionResponseDetail,
    ExecutionResponseSummary,
    PipelineProgress,
    PipelineStepProgress,
    Task,
)
from qdash.api.services.agent_execution_links import (
    link_for_execution,
    resolve_chip_links,
    summary_link,
)
from qdash.api.services.calibration_session_links import (
    NO_RELATIONS,
    ExecutionRelations,
    resolve_execution_relations,
)
from qdash.api.services.execution_reconciliation import (
    MISSING_FLOW_RUN_GRACE_SECONDS,
    OPEN_EXECUTION_STATUSES,
    ORPHAN_LOCK_GRACE_SECONDS,
    PREFECT_TERMINAL_STATES,
    ReconcileOutcome,
    close_reconciled_docs,
    is_uuid,
    older_than,
    reconcile_outcome,
)
from qdash.common.utils.datetime import now, parse_elapsed_time
from qdash.datamodel.execution import ExecutionStatusModel
from qdash.datamodel.step_record import (
    PLAN_RECORDS_TRANSFORMS,
    read_transform_record,
    step_keys,
)
from qdash.dbmodel.odm import SortDirection
from qdash.dbmodel.task_result_history import TaskResultHistoryDocument
from qdash.repository.execution_finalizer import mark_executions_cancelling_by_flow_run_id

if TYPE_CHECKING:
    from prefect.client.schemas.objects import FlowRun

    from qdash.dbmodel.execution_history import ExecutionHistoryDocument
    from qdash.repository.execution_history import MongoExecutionHistoryRepository
    from qdash.repository.execution_lock import LockClaimInfo, MongoExecutionLockRepository

logger = logging.getLogger(__name__)

# Execution statuses folded into the activity chart's buckets; anything else counts as "other".
_ACTIVITY_BUCKET_BY_STATUS: dict[str, str] = {
    "completed": "completed",
    "failed": "failed",
    "running": "running",
    "cancelling": "running",
    "scheduled": "scheduled",
    "pending": "scheduled",
    "cancelled": "cancelled",
}


# Hours per activity bucket. Both divide a day evenly, so buckets start on local wall-clock
# hours that are multiples of the length (00:00, 06:00, 12:00, 18:00 for 6-hour buckets).
_ACTIVITY_BUCKET_HOURS: dict[str, int] = {"day": 24, "6h": 6}
# Longest window 6-hour buckets are served for: 31 days, 124 buckets.
MAX_SIX_HOUR_ACTIVITY_DAYS = 31


def _activity_now(zone: ZoneInfo) -> datetime:
    """Current time in ``zone``; a seam so tests can pin the activity window."""
    return datetime.now(tz=zone)


class _ActivitySlots:
    """Numbering of the activity buckets of one length in one zone.

    Bucket ``n`` starts on day ``n // per_day`` (a proleptic Gregorian ordinal) at local
    hour ``(n % per_day) * hours``, so consecutive numbers are consecutive buckets.
    """

    def __init__(self, zone: ZoneInfo, hours: int) -> None:
        self.zone = zone
        self.hours = hours
        self.per_day = 24 // hours

    def index_of(self, moment: datetime) -> int:
        """Number of the bucket whose local wall-clock span contains ``moment``."""
        local = moment.astimezone(self.zone)
        return local.date().toordinal() * self.per_day + local.hour // self.hours

    def day_of(self, index: int) -> date:
        return date.fromordinal(index // self.per_day)

    def start_of(self, index: int) -> datetime:
        """Start of bucket ``index`` as an aware local datetime.

        A boundary that falls in a DST gap resolves to the instant the clocks jump, and
        the round trip through UTC renders it with the offset in force at that instant.
        """
        naive = datetime.combine(self.day_of(index), time(hour=(index % self.per_day) * self.hours))
        return naive.replace(tzinfo=self.zone).astimezone(UTC).astimezone(self.zone)


def _resolve_zone(timezone: str) -> ZoneInfo:
    """Return the IANA zone, or a 400 the client can act on."""
    try:
        return ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=f"Unknown time zone: {timezone}") from exc


def _day_window(date: str, zone: ZoneInfo) -> tuple[datetime, datetime]:
    """UTC bounds ``[start, end)`` of the calendar day ``date`` (YYYYMMDD) in ``zone``."""
    try:
        day = datetime.strptime(date, "%Y%m%d").date()  # noqa: DTZ007 - date only
    except ValueError as exc:
        raise HTTPException(
            status_code=400, detail=f"Invalid date: {date}; expected YYYYMMDD"
        ) from exc
    start = datetime.combine(day, time.min, tzinfo=zone)
    return start.astimezone(UTC), (start + timedelta(days=1)).astimezone(UTC)


_RECONCILE_TIMEOUT_SECONDS = 5.0
# How often a lock-status poll checks Prefect for running owners and pipeline reservations.
# The UI polls every few seconds per client; scheduled and cancelling owners are checked on
# every poll, and conflicts and the lifecycle sweep reconcile everything unthrottled.
RUNNING_LOCK_RECONCILE_INTERVAL_SECONDS = 30.0
_RECONCILED_ON_EVERY_POLL = (ExecutionStatusModel.SCHEDULED, ExecutionStatusModel.CANCELLING)


def _read_flow_run_states(flow_run_ids: list[str]) -> dict[str, str | None]:
    """The Prefect state type of each flow run, in one request.

    A run Prefect does not report is absent; one it reports without a state maps to None.
    Raises when Prefect cannot be read.
    """
    uuids = [UUID(flow_run_id) for flow_run_id in flow_run_ids]
    with get_client(
        sync_client=True,
        httpx_settings={"timeout": _RECONCILE_TIMEOUT_SECONDS},
    ) as client:
        runs = client.read_flow_runs(
            flow_run_filter=FlowRunFilter(id=FlowRunFilterId(any_=uuids)),
            limit=len(uuids),
        )
    return {str(run.id): (run.state.type.value.upper() if run.state else None) for run in runs}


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


def by_index_ids(by_index: dict[int, ExecutionHistoryDocument]) -> set[str]:
    """Execution ids of a pipeline's started steps."""
    return {doc.execution_id for doc in by_index.values()}


def execution_summary(
    execution: ExecutionHistoryDocument,
    agent_session: ExecutionAgentSessionLink | None = None,
    relations: ExecutionRelations = NO_RELATIONS,
) -> ExecutionResponseSummary:
    """The list row of one execution, with its verified agent session link if any, and its
    calibration session and reported origin as ``resolve_execution_relations`` found them."""
    return ExecutionResponseSummary(
        name=f"{execution.name}-{execution.execution_id}",
        execution_id=execution.execution_id,
        status=execution.status,
        message=execution.message,
        user_id=execution.user_id,
        username=execution.username,
        start_at=execution.start_at,
        end_at=execution.end_at,
        elapsed_time=parse_elapsed_time(execution.elapsed_time),
        tags=execution.tags,
        note=execution.note,
        agent_session=agent_session,
        calibration_session=relations.calibration_session,
        reported_origin=relations.reported_origin,
    )


def day_window(date: str, timezone: str) -> tuple[datetime, datetime]:
    """UTC bounds of the calendar day ``date`` (YYYYMMDD) in ``timezone``, or a 400."""
    return _day_window(date, _resolve_zone(timezone))


class ExecutionService:
    """Service for execution-related operations.

    This class encapsulates the business logic for execution operations,
    using repository abstractions for data access.

    Parameters
    ----------
    execution_history_repository : MongoExecutionHistoryRepository
        Repository for execution history access
    execution_lock_repository : MongoExecutionLockRepository
        Repository for execution lock operations

    """

    def __init__(
        self,
        execution_history_repository: MongoExecutionHistoryRepository,
        execution_lock_repository: MongoExecutionLockRepository,
    ) -> None:
        """Initialize the service with repositories."""
        self._history_repo = execution_history_repository
        self._lock_repo = execution_lock_repository
        # Per project, when a lock-status poll last checked running owners against Prefect.
        self._last_running_reconcile: dict[str, float] = {}

    def get_execution_activity(
        self,
        project_id: str,
        chip_id: str | None,
        days: int = 30,
        timezone: str = "UTC",
        granularity: ExecutionActivityGranularity = "day",
    ) -> ExecutionActivityResponse:
        """Count executions per bucket over the trailing ``days`` days.

        Counts one chip's executions, or every chip's in the project when ``chip_id`` is
        ``None``. Buckets follow wall-clock time in ``timezone`` so the chart matches the
        dates the user sees, and every bucket of the window is present, empty ones with zero
        counts. Only executions with a start time are counted, since the bucket is taken
        from it.

        ``granularity="day"`` returns one bucket per calendar day, today included.
        ``granularity="6h"`` returns ``days * 4`` six-hour buckets ending with the one that
        contains the current time, and accepts at most ``MAX_SIX_HOUR_ACTIVITY_DAYS`` days.
        """
        hours = _ACTIVITY_BUCKET_HOURS.get(granularity)
        if hours is None:
            raise HTTPException(status_code=400, detail=f"Unknown granularity: {granularity}")
        if days < 1:
            raise HTTPException(status_code=400, detail="days must be at least 1")
        if granularity == "6h" and days > MAX_SIX_HOUR_ACTIVITY_DAYS:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"6-hour buckets cover at most {MAX_SIX_HOUR_ACTIVITY_DAYS} days; got {days}"
                ),
            )
        zone = _resolve_zone(timezone)
        slots = _ActivitySlots(zone, hours)
        last = slots.index_of(_activity_now(zone))
        first = last - days * slots.per_day + 1

        buckets: dict[int, ExecutionActivityDay] = {}
        for index in range(first, last + 1):
            buckets[index] = ExecutionActivityDay(
                date=slots.day_of(index).isoformat(),
                start=slots.start_of(index).astimezone(UTC),
                end=slots.start_of(index + 1).astimezone(UTC),
            )
        executions = self._history_repo.list_started_since(
            project_id=project_id,
            chip_id=chip_id,
            since=slots.start_of(first).astimezone(UTC),
        )
        for execution in executions:
            if execution.start_at is None:
                continue
            started = execution.start_at
            if started.tzinfo is None:
                started = started.replace(tzinfo=UTC)
            bucket = buckets.get(slots.index_of(started))
            if bucket is None:
                continue
            field = _ACTIVITY_BUCKET_BY_STATUS.get(execution.status, "other")
            setattr(bucket, field, getattr(bucket, field) + 1)
            bucket.total += 1

        return ExecutionActivityResponse(
            chip_id=chip_id,
            days=days,
            timezone=timezone,
            granularity=granularity,
            since=slots.day_of(first).isoformat(),
            until=slots.day_of(last).isoformat(),
            buckets=list(buckets.values()),
        )

    def list_executions(
        self,
        project_id: str,
        chip_id: str,
        skip: int = 0,
        limit: int = 20,
        date: str | None = None,
        timezone: str = "UTC",
    ) -> list[ExecutionResponseSummary]:
        """List a chip's executions, newest first, with pagination.

        With ``date`` (YYYYMMDD) only executions started on that calendar day in
        ``timezone`` are returned, using the same day rule as the activity chart.
        """
        executions = self._history_repo.list_by_chip(
            project_id=project_id,
            chip_id=chip_id,
            skip=skip,
            limit=limit,
            started_between=_day_window(date, _resolve_zone(timezone))
            if date is not None and date != ""
            else None,
        )
        if not executions:
            return []
        # One chip-wide resolution, shared with the grouped list, instead of a lookup per row.
        links = resolve_chip_links(project_id, chip_id)
        agent_links = {e.execution_id: summary_link(links, e.execution_id) for e in executions}
        # Calibration sessions and reported origins of the whole page, in batched reads.
        relations = resolve_execution_relations(project_id, executions, agent_links)
        return [
            execution_summary(
                execution,
                agent_links[execution.execution_id],
                relations.get(execution.execution_id, NO_RELATIONS),
            )
            for execution in executions
        ]

    def count_executions(
        self,
        project_id: str,
        chip_id: str,
        date: str | None = None,
        timezone: str = "UTC",
    ) -> int:
        """Count a chip's executions, with the same optional day filter as ``list_executions``."""
        return self._history_repo.count_by_chip(
            project_id=project_id,
            chip_id=chip_id,
            started_between=_day_window(date, _resolve_zone(timezone))
            if date is not None and date != ""
            else None,
        )

    def get_execution(
        self,
        project_id: str,
        execution_id: str,
    ) -> ExecutionResponseDetail | None:
        """Get execution detail by ID.

        Parameters
        ----------
        project_id : str
            The project identifier
        execution_id : str
            The execution identifier

        Returns
        -------
        ExecutionResponseDetail | None
            The execution detail or None if not found

        """
        execution = self._history_repo.find_by_id(project_id, execution_id)
        if execution is None:
            # Flow dispatch endpoints return a Prefect flow-run ID before the
            # worker has created its QDash execution. Accept that ID as an
            # alias once the worker stores it in execution.note.flow_run_id.
            execution = self._history_repo.find_by_flow_run_id(project_id, execution_id)
        if execution is None:
            return None

        self._reconcile_with_prefect([execution])

        # Fetch tasks directly from task_result_history collection
        tasks = self._fetch_tasks_for_execution(project_id, execution.execution_id)

        agent_session = link_for_execution(project_id, execution)
        relations = resolve_execution_relations(
            project_id, [execution], {execution.execution_id: agent_session}
        ).get(execution.execution_id, NO_RELATIONS)
        return ExecutionResponseDetail(
            name=f"{execution.name}-{execution.execution_id}",
            status=execution.status,
            message=execution.message,
            flow_name=execution.name,
            user_id=execution.user_id,
            username=execution.username,
            start_at=execution.start_at,
            end_at=execution.end_at,
            elapsed_time=parse_elapsed_time(execution.elapsed_time),
            task=tasks,
            note=execution.note,
            tags=execution.tags,
            chip_id=execution.chip_id,
            pipeline=self._pipeline_progress(project_id, execution),
            agent_session=agent_session,
            calibration_session=relations.calibration_session,
            reported_origin=relations.reported_origin,
        )

    def pipeline_progress_of(
        self, project_id: str, executions: list[ExecutionHistoryDocument]
    ) -> PipelineProgress | None:
        """The pipeline run these executions of one flow run are steps of, or None.

        The first execution that carries the plan (``note.pipeline``) is read; the scheduled
        row QDash pre-creates carries none until the flow adopts it.
        """
        for execution in executions:
            progress = self._pipeline_progress(project_id, execution)
            if progress is not None:
                return progress
        return None

    def _pipeline_progress(
        self, project_id: str, execution: ExecutionHistoryDocument
    ) -> PipelineProgress | None:
        """The whole pipeline run this execution is a step of, or None.

        Steps are the executions sharing ``note.flow_run_id``; the plan comes
        from ``note.pipeline`` written by the calibration-pipeline flow.
        """
        note = execution.note or {}
        plan = note.get("pipeline")
        flow_run_id = note.get("flow_run_id")
        if not isinstance(plan, dict) or not isinstance(flow_run_id, str) or not flow_run_id:
            return None
        planned = plan.get("steps")
        if not isinstance(planned, list) or not planned:
            return None

        siblings = self._history_repo.list_by_flow_run_id(project_id, flow_run_id)
        self._reconcile_with_prefect(siblings)
        by_index: dict[int, ExecutionHistoryDocument] = {}
        for doc in siblings:
            index = (doc.note or {}).get("step_index")
            if isinstance(index, int) and index not in by_index:
                by_index[index] = doc

        entries = [entry for entry in planned if isinstance(entry, dict)]
        keys = step_keys(
            [
                (
                    str(entry.get("name") or ""),
                    entry.get("step_id") if isinstance(entry.get("step_id"), str) else None,
                )
                for entry in entries
            ]
        )
        # Runs recorded before transform steps had executions mark none in their plan.
        records_transforms = plan.get(PLAN_RECORDS_TRANSFORMS) is True

        steps: list[PipelineStepProgress] = []
        open_statuses = {
            ExecutionStatusModel.RUNNING.value,
            ExecutionStatusModel.SCHEDULED.value,
            ExecutionStatusModel.CANCELLING.value,
        }
        any_open = False
        last_terminal: str | None = None
        for entry, key in zip(entries, keys, strict=True):
            index = int(entry.get("index", 0))
            kind = str(entry.get("kind") or "calibration")
            started = by_index.get(index)
            base = PipelineStepProgress(
                index=index,
                name=str(entry.get("name") or ""),
                step_id=entry.get("step_id") if isinstance(entry.get("step_id"), str) else None,
                key=key,
                type=str(entry.get("type") or ""),
                kind=kind,
                status="pending",
            )
            if started is None:
                if kind == "transform" and not records_transforms:
                    base.status = "not_recorded"
                steps.append(base)
                continue
            if started.status in open_statuses:
                any_open = True
            else:
                last_terminal = started.status
            if kind == "transform":
                # No tasks: the execution's status and recorded outcome are the step's result.
                steps.append(
                    base.model_copy(
                        update={
                            "execution_id": started.execution_id,
                            "status": started.status,
                            "transform": read_transform_record(started.note),
                        }
                    )
                )
                continue
            tasks = self._fetch_tasks_for_execution(project_id, started.execution_id)
            finished = [t for t in tasks if t.status in ("completed", "failed")]
            figures = [path for t in finished for path in (t.figure_path or [])]
            steps.append(
                base.model_copy(
                    update={
                        "execution_id": started.execution_id,
                        "status": started.status,
                        "task_total": len(tasks),
                        "task_finished": len(finished),
                        "task_failed": sum(1 for t in finished if t.status == "failed"),
                        "figure_paths": figures,
                    }
                )
            )

        root = min(by_index.items(), key=lambda item: item[0])[1] if by_index else execution
        pending_left = any(s.status == "pending" for s in steps)
        if any_open:
            status = ExecutionStatusModel.RUNNING.value
        elif last_terminal in (
            ExecutionStatusModel.FAILED.value,
            ExecutionStatusModel.CANCELLED.value,
        ):
            status = last_terminal
        elif pending_left:
            # Between steps the flow still holds the project lock as the root
            # execution; without it the run died before finishing the plan.
            lock = self._lock_repo.get_lock_status(project_id)
            latest = self._history_repo.find_latest_by_project(project_id)
            held_by_run = (
                bool(lock) and latest is not None and latest.execution_id in by_index_ids(by_index)
            )
            status = (
                ExecutionStatusModel.RUNNING.value
                if held_by_run
                else ExecutionStatusModel.FAILED.value
            )
        else:
            status = last_terminal or ExecutionStatusModel.COMPLETED.value
        if status != ExecutionStatusModel.RUNNING.value:
            # The run ended: a step it never reached was skipped, and has no execution.
            for step in steps:
                if step.status == "pending":
                    step.status = "skipped"

        return PipelineProgress(
            name=str(plan.get("name") or execution.name),
            flow_run_id=flow_run_id,
            root_execution_id=root.execution_id,
            status=status,
            steps=steps,
        )

    def get_execution_metadata(
        self,
        project_id: str,
        execution_id: str,
    ) -> dict[str, Any] | None:
        """Get raw execution metadata fields for re-execution.

        Parameters
        ----------
        project_id : str
            The project identifier
        execution_id : str
            The execution identifier

        Returns
        -------
        dict[str, Any] | None
            Dictionary with chip_id, name, tags, username, or None if not found

        """
        execution = self._history_repo.find_by_id(project_id, execution_id)
        if execution is None:
            return None
        return {
            "chip_id": execution.chip_id,
            "name": execution.name,
            "tags": execution.tags,
            "username": execution.username,
        }

    def get_lock_status(self, project_id: str) -> ExecutionLockStatusResponse:
        """Get the execution lock status after reconciling stale reservations.

        See ``reconcile_project_locks`` for what is reconciled first. Running owners and
        pipeline reservations are checked against Prefect at most once per
        ``RUNNING_LOCK_RECONCILE_INTERVAL_SECONDS`` per project.

        Parameters
        ----------
        project_id : str
            The project identifier

        Returns
        -------
        ExecutionLockStatusResponse
            The lock status response

        """
        checked = self._last_running_reconcile.get(project_id)
        include_running = (
            checked is None or monotonic() - checked >= RUNNING_LOCK_RECONCILE_INTERVAL_SECONDS
        )
        latest = self._reconcile_locks(project_id, include_running=include_running)
        if include_running:
            self._last_running_reconcile[project_id] = monotonic()
        status = self._lock_repo.get_lock_status(project_id)
        if latest is None:
            return ExecutionLockStatusResponse(lock=bool(status))
        return ExecutionLockStatusResponse(
            lock=bool(status),
            execution_id=latest.execution_id,
            chip_id=latest.chip_id,
            name=latest.name,
            status=latest.status,
        )

    def reconcile_project_locks(self, project_id: str) -> None:
        """Release a project's lock claims whose runs have already ended or never started.

        Every open (``scheduled``, ``running`` or ``cancelling``) execution that owns a claim,
        and the project's latest execution (for legacy reservations with no owner ID), is
        reconciled against Prefect; closing one releases its claims. A worker killed without
        running its hooks (for example OOM-killed, then marked crashed by Prefect) is
        recovered this way. Non-terminal Prefect states keep their claims.

        A claim with no recorded execution is released once it is older than
        ``ORPHAN_LOCK_GRACE_SECONDS``: the API stopped between claiming and recording the
        run. A ``flow:<flow_run_id>`` claim with no recorded step is released once Prefect
        reports the flow run ended, or does not report it and the claim is older than
        ``MISSING_FLOW_RUN_GRACE_SECONDS``.
        """
        self._reconcile_locks(project_id)

    def _reconcile_locks(
        self, project_id: str, *, include_running: bool = True
    ) -> ExecutionHistoryDocument | None:
        """Reconcile a project's lock claims; return its latest execution, as reconciled.

        Without ``include_running`` only scheduled and cancelling owners and unrecorded
        claims are reconciled, which skips the Prefect reads of long-running work.
        """
        latest = self._history_repo.find_latest_by_project(project_id)
        candidates = {latest.execution_id: latest} if latest is not None else {}
        unrecorded: list[LockClaimInfo] = []
        unrecorded_flows: dict[str, LockClaimInfo] = {}
        for claim in self._lock_repo.list_claims(project_id):
            owner_id = claim.execution_id
            if owner_id in candidates:
                continue
            if owner_id.startswith("flow:"):
                owners = self._history_repo.list_by_flow_run_id(project_id, owner_id[5:])
                if not owners:
                    unrecorded_flows[owner_id[5:]] = claim
            else:
                owner = self._history_repo.find_by_id(project_id, owner_id)
                owners = [owner] if owner is not None else []
                if not owners:
                    unrecorded.append(claim)
            candidates.update({owner.execution_id: owner for owner in owners})
        reconciled = OPEN_EXECUTION_STATUSES if include_running else _RECONCILED_ON_EVERY_POLL
        targets = [doc for doc in candidates.values() if doc.status in reconciled]
        if targets:
            self._reconcile_with_prefect(targets)

        current = now()
        for claim in unrecorded:
            if not older_than(claim.claimed_at, ORPHAN_LOCK_GRACE_SECONDS, current):
                continue
            # Re-read: a run recorded since the scan above owns its claim again.
            if self._history_repo.find_by_id(project_id, claim.execution_id) is not None:
                continue
            logger.warning(
                "Releasing the execution lock claim of %s in project %s: no execution was "
                "recorded for it within %.0f seconds",
                claim.execution_id,
                project_id,
                ORPHAN_LOCK_GRACE_SECONDS,
            )
            self._lock_repo.unlock(project_id, claim.execution_id)
        if unrecorded_flows and include_running:
            self._release_ended_flow_claims(project_id, unrecorded_flows, current)
        return latest

    def _release_ended_flow_claims(
        self, project_id: str, claims: dict[str, LockClaimInfo], current: datetime
    ) -> None:
        """Release ``flow:<flow_run_id>`` claims whose flow run ended before recording a step.

        Prefect being unreadable keeps every claim.
        """
        flow_run_ids = [flow_run_id for flow_run_id in claims if is_uuid(flow_run_id)]
        if not flow_run_ids:
            return
        try:
            states = _read_flow_run_states(flow_run_ids)
        except Exception:
            logger.warning("Prefect reconciliation of flow lock claims failed", exc_info=True)
            return
        for flow_run_id in flow_run_ids:
            claim = claims[flow_run_id]
            if flow_run_id in states:
                state = states[flow_run_id]
                if state not in PREFECT_TERMINAL_STATES:
                    continue
                reason = f"its flow run is {str(state).lower()}"
            elif older_than(claim.claimed_at, MISSING_FLOW_RUN_GRACE_SECONDS, current):
                reason = "Prefect does not report its flow run"
            else:
                continue
            if self._history_repo.list_by_flow_run_id(project_id, flow_run_id):
                continue
            logger.warning(
                "Releasing the execution lock claim %s in project %s: %s",
                claim.execution_id,
                project_id,
                reason,
            )
            self._lock_repo.unlock(project_id, claim.execution_id)

    async def cancel_execution(
        self,
        flow_run_id: str,
        project_id: str,
    ) -> CancelExecutionResponse:
        """Cancel a running or scheduled flow run via Prefect.

        Parameters
        ----------
        flow_run_id : str
            The Prefect flow run UUID
        project_id : str
            The project identifier (used to verify ownership)

        Returns
        -------
        CancelExecutionResponse
            The cancellation result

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

    def _reconcile_with_prefect(self, executions: list[ExecutionHistoryDocument]) -> None:
        """Close executions whose Prefect flow run has already finished.

        When the Prefect runner dies before an execution's own closing hooks
        run, the execution can be left ``running`` or ``scheduled`` in Mongo
        forever (issue #1111). This cross-checks any still-open execution
        against Prefect and finalizes it if the underlying flow run has
        already reached a terminal state, patching the passed-in documents
        in place so callers see the reconciled state without a second
        database round trip.

        Parameters
        ----------
        executions : list[ExecutionHistoryDocument]
            Execution documents to reconcile. Only documents whose status is
            "running" or "scheduled" and whose note contains a valid
            ``flow_run_id`` are considered; others are left untouched.

        """
        try:
            targets: dict[str, list[ExecutionHistoryDocument]] = {}
            for doc in executions:
                if doc.status not in OPEN_EXECUTION_STATUSES:
                    continue
                flow_run_id = (doc.note or {}).get("flow_run_id")
                if not flow_run_id or not isinstance(flow_run_id, str):
                    continue
                try:
                    UUID(flow_run_id)
                except ValueError:
                    continue
                targets.setdefault(flow_run_id, []).append(doc)

            if not targets:
                return

            run_states = _read_flow_run_states(list(targets))
            current = now()

            for flow_run_id, docs in targets.items():
                project_id = docs[0].project_id
                if project_id is None or project_id == "":
                    continue

                state = run_states.get(flow_run_id)
                reported = flow_run_id in run_states

                by_outcome: dict[ReconcileOutcome, list[ExecutionHistoryDocument]] = {}
                for doc in docs:
                    outcome = reconcile_outcome(
                        state,
                        doc.status,
                        flow_run_missing=not reported
                        and older_than(doc.start_at, MISSING_FLOW_RUN_GRACE_SECONDS, current),
                    )
                    if outcome is not None:
                        by_outcome.setdefault(outcome, []).append(doc)

                for outcome, outcome_docs in by_outcome.items():
                    close_reconciled_docs(
                        project_id=project_id,
                        flow_run_id=flow_run_id,
                        docs=outcome_docs,
                        outcome=outcome,
                    )
        except Exception:
            logger.warning("Prefect reconciliation failed", exc_info=True)

    def _fetch_tasks_for_execution(
        self,
        project_id: str,
        execution_id: str,
    ) -> list[Task]:
        """Fetch tasks for an execution from task_result_history collection.

        Parameters
        ----------
        project_id : str
            The project identifier
        execution_id : str
            The execution identifier

        Returns
        -------
        list[Task]
            List of tasks, sorted by start_at

        """
        # Query task_result_history collection directly
        task_docs = cast(
            "list[TaskResultHistoryDocument]",
            TaskResultHistoryDocument.find(
                {
                    "project_id": project_id,
                    "execution_id": execution_id,
                }
            )
            .sort([("start_at", SortDirection.ASCENDING)])
            .run(),
        )

        # Convert documents to Task schema objects
        tasks = []
        for doc in task_docs:
            # Convert elapsed_time from seconds (float) to timedelta with validation
            elapsed = None
            if doc.elapsed_time is not None:
                try:
                    if doc.elapsed_time >= 0:
                        elapsed = timedelta(seconds=doc.elapsed_time)
                except (ValueError, OverflowError):
                    pass  # Keep elapsed as None for invalid values
            tasks.append(
                Task(
                    user_id=doc.user_id,
                    username=doc.username,
                    task_id=doc.task_id,
                    qid=doc.qid,
                    name=doc.name,
                    upstream_id=doc.upstream_id,
                    status=doc.status,
                    message=doc.message,
                    input_parameters=doc.input_parameters,
                    output_parameters=doc.output_parameters,
                    output_parameter_names=doc.output_parameter_names,
                    run_parameters=doc.run_parameters,
                    note=doc.note,
                    figure_path=doc.figure_path,
                    json_figure_path=doc.json_figure_path,
                    raw_data_path=doc.raw_data_path,
                    start_at=doc.start_at,
                    end_at=doc.end_at,
                    elapsed_time=elapsed,
                    task_type=doc.task_type,
                    invocation=doc.invocation,
                    warnings=list(doc.warnings),
                )
            )

        return tasks
