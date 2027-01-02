"""Execution service for QDash API.

The facade routers use for execution lists, details, activity, lock status and
cancellation, over the execution history and lock repositories.
"""

from __future__ import annotations

from time import monotonic
from typing import TYPE_CHECKING

from qdash.api.schemas.execution import (
    CancelExecutionResponse,
    ExecutionActivityGranularity,
    ExecutionActivityResponse,
    ExecutionGraphResponse,
    ExecutionLockStatusResponse,
    ExecutionResponseDetail,
    ExecutionResponseSummary,
    RunProgress,
)
from qdash.api.services.calibration_session.agent_execution_links import (
    link_for_execution,
    resolve_chip_links,
    summary_link,
)
from qdash.api.services.calibration_session.links import (
    NO_RELATIONS,
    resolve_execution_relations,
)
from qdash.api.services.execution.activity import execution_activity, optional_day_window
from qdash.api.services.execution.cancellation import cancel_flow_run
from qdash.api.services.execution.graph import build_execution_graph
from qdash.api.services.execution.progress import RunProgressReader
from qdash.api.services.execution.reconciliation import (
    RUNNING_LOCK_RECONCILE_INTERVAL_SECONDS,
    LockReconciler,
    reconcile_with_prefect,
)
from qdash.api.services.execution.responses import (
    ExecutionMetadata,
    execution_metadata,
    execution_summary,
    fetch_execution_tasks,
)
from qdash.common.utils.datetime import parse_elapsed_time
from qdash.repository.task_result_history import MongoTaskResultHistoryRepository

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash.api.services.orchestration import FlowRunController
    from qdash.repository.execution_history import (
        ExecutionHistoryRecord,
        MongoExecutionHistoryRepository,
    )
    from qdash.repository.execution_lock import MongoExecutionLockRepository
    from qdash.repository.task_result_history import TaskProgressRow


class ExecutionService:
    """Service for execution-related operations.

    Parameters
    ----------
    execution_history_repository : MongoExecutionHistoryRepository
        Repository for execution history access
    execution_lock_repository : MongoExecutionLockRepository
        Repository for execution lock operations
    flow_runs : FlowRunController | None
        Reads and cancels flow runs; the Prefect adapter when omitted
    task_result_history_repository : MongoTaskResultHistoryRepository | None
        Reads the task results of an execution; the MongoDB repository when omitted

    """

    def __init__(
        self,
        execution_history_repository: MongoExecutionHistoryRepository,
        execution_lock_repository: MongoExecutionLockRepository,
        flow_runs: FlowRunController | None = None,
        task_result_history_repository: MongoTaskResultHistoryRepository | None = None,
    ) -> None:
        """Initialize the service with repositories."""
        self._history_repo = execution_history_repository
        self._lock_repo = execution_lock_repository
        self._task_results = task_result_history_repository or MongoTaskResultHistoryRepository()
        self._flow_runs = flow_runs
        self._locks = LockReconciler(
            execution_history_repository, execution_lock_repository, flow_runs
        )
        self._run_progress = RunProgressReader(
            execution_history_repository, execution_lock_repository, self._task_results, flow_runs
        )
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
        return execution_activity(
            self._history_repo, project_id, chip_id, days, timezone, granularity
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
            started_between=optional_day_window(date, timezone),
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
            started_between=optional_day_window(date, timezone),
        )

    def get_execution_graph(
        self,
        project_id: str,
        execution_id: str,
        *,
        include_qids: bool = True,
        include_tasks: bool = False,
    ) -> ExecutionGraphResponse | None:
        """The execution's tasks aggregated into one node per planned call, or None if not found.

        A Prefect flow-run ID is accepted as an alias, as in :meth:`get_execution`. Only the
        fields the graph aggregates are read, however many tasks the execution ran. Without
        ``include_qids`` each node only counts and samples its targets. With ``include_tasks``
        each task's lightweight graph entry is included for per-target matrix rendering.
        """
        execution = self._find_execution(project_id, execution_id)
        if execution is None:
            return None
        self._reconcile_with_prefect([execution])
        rows = self._task_results.list_graph_rows_by_execution(
            project_id=project_id, execution_id=execution.execution_id
        )
        return build_execution_graph(
            execution.execution_id,
            rows,
            include_qids=include_qids,
            include_tasks=include_tasks,
        )

    def _find_execution(self, project_id: str, execution_id: str) -> ExecutionHistoryRecord | None:
        """The execution with ``execution_id``, or the one a flow run with that ID created."""
        execution = self._history_repo.find_by_id(project_id, execution_id)
        if execution is None:
            # Flow dispatch endpoints return a Prefect flow-run ID before the
            # worker has created its QDash execution. Accept that ID as an
            # alias once the worker stores it in execution.note.flow_run_id.
            execution = self._history_repo.find_by_flow_run_id(project_id, execution_id)
        return execution

    def get_execution(
        self,
        project_id: str,
        execution_id: str,
        *,
        include_tasks: bool = True,
        include_run_progress: bool = True,
    ) -> ExecutionResponseDetail | None:
        """Get execution detail by ID, or None if not found.

        A Prefect flow-run ID is accepted as an alias of the execution it created. Without
        ``include_tasks`` the task results are not read and ``task`` is empty; without
        ``include_run_progress`` neither are those of the run's other steps, and
        ``run_progress`` is null.
        """
        execution = self._find_execution(project_id, execution_id)
        if execution is None:
            return None

        self._reconcile_with_prefect([execution])

        tasks = (
            fetch_execution_tasks(self._task_results, project_id, execution.execution_id)
            if include_tasks
            else []
        )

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
            run_progress=(
                self._run_progress.progress(project_id, execution) if include_run_progress else None
            ),
            agent_session=agent_session,
            calibration_session=relations.calibration_session,
            reported_origin=relations.reported_origin,
        )

    def run_progress_of(
        self,
        project_id: str,
        executions: list[ExecutionHistoryRecord],
        task_rows: Mapping[str, list[TaskProgressRow]],
    ) -> RunProgress | None:
        """The run whose executions these are, oldest first, or None. No other one is read.

        The first execution that carries the plan (``note.pipeline``) is read; the scheduled
        row QDash pre-creates carries none until the flow adopts it. ``task_rows`` are the
        executions' task results, as ``list_progress_by_executions`` reads them; the run's own
        status needs none of them.
        """
        for execution in executions:
            progress = self._run_progress.progress(
                project_id, execution, executions, task_rows=task_rows
            )
            if progress is not None:
                return progress
        return None

    def get_execution_metadata(
        self,
        project_id: str,
        execution_id: str,
    ) -> ExecutionMetadata | None:
        """The chip, name, tags and username a re-execution starts from, or None."""
        execution = self._history_repo.find_by_id(project_id, execution_id)
        if execution is None:
            return None
        return execution_metadata(execution)

    def get_lock_status(self, project_id: str) -> ExecutionLockStatusResponse:
        """Get the execution lock status after reconciling stale reservations.

        See ``reconcile_project_locks`` for what is reconciled first. Running owners and
        calibration run reservations are checked against Prefect at most once per
        ``RUNNING_LOCK_RECONCILE_INTERVAL_SECONDS`` per project.
        """
        checked = self._last_running_reconcile.get(project_id)
        include_running = (
            checked is None or monotonic() - checked >= RUNNING_LOCK_RECONCILE_INTERVAL_SECONDS
        )
        latest = self._locks.reconcile(project_id, include_running=include_running)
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
        self._locks.reconcile(project_id)

    async def cancel_execution(
        self,
        flow_run_id: str,
        project_id: str,
    ) -> CancelExecutionResponse:
        """Cancel a running or scheduled flow run of ``project_id`` via Prefect."""
        return await cancel_flow_run(flow_run_id, project_id, self._flow_runs)

    def _reconcile_with_prefect(self, executions: list[ExecutionHistoryRecord]) -> None:
        """Close executions whose Prefect flow run has already finished; see
        ``reconcile_with_prefect``."""
        reconcile_with_prefect(executions, self._flow_runs)
