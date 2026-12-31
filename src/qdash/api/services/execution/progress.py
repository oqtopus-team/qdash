"""Progress of a calibration run, assembled from the executions of its steps."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from qdash.api.schemas.execution import RunProgress, RunStepProgress
from qdash.api.services.execution.reconciliation import reconcile_with_prefect
from qdash.datamodel.execution import ExecutionStatusModel
from qdash.datamodel.step_record import (
    PLAN_RECORDS_TRANSFORMS,
    read_transform_record,
    step_keys,
)

if TYPE_CHECKING:
    from qdash.api.services.orchestration import FlowRunController
    from qdash.repository.execution_history import (
        ExecutionHistoryRecord,
        MongoExecutionHistoryRepository,
    )
    from qdash.repository.execution_lock import MongoExecutionLockRepository
    from qdash.repository.task_result_history import (
        MongoTaskResultHistoryRepository,
        TaskProgressRow,
    )

_OPEN_STEP_STATUSES = frozenset(
    {
        ExecutionStatusModel.RUNNING.value,
        ExecutionStatusModel.SCHEDULED.value,
        ExecutionStatusModel.CANCELLING.value,
    }
)


def by_index_ids(by_index: dict[int, ExecutionHistoryRecord]) -> set[str]:
    """Execution ids of a run's started steps."""
    return {doc.execution_id for doc in by_index.values()}


# Note key of an Execution in which the workflow engine ran consecutive steps together.
_SEGMENT_NOTE_KEY = "segment"
_LEGACY_SEGMENT_NOTE_KEY = "v2_segment"
"""The note key segment Executions recorded before ``segment``: still read, never written."""
_SEGMENT_NOTE_KEYS = (_SEGMENT_NOTE_KEY, _LEGACY_SEGMENT_NOTE_KEY)


def _step_id(entry: dict[str, Any]) -> str | None:
    step_id = entry.get("step_id")
    return step_id if isinstance(step_id, str) else None


def segment_step_keys(doc: ExecutionHistoryRecord) -> list[str] | None:
    """The keys of the steps a segment Execution ran, or None for a one-step Execution.

    The first of ``segment`` and the legacy ``v2_segment`` that holds a segment (a mapping
    with a list of ``step_keys``) is read: another value under ``segment`` (a lab's own
    note, say) never hides a legacy segment.
    """
    note = doc.note or {}
    for name in _SEGMENT_NOTE_KEYS:
        segment = note.get(name)
        keys = segment.get("step_keys") if isinstance(segment, Mapping) else None
        if isinstance(keys, list):
            return [key for key in keys if isinstance(key, str)]
    return None


def _segment_step_status(execution_status: str, tasks: list[TaskProgressRow]) -> str:
    """One step's status within the V2 segment Execution that ran it with others.

    A finished segment gives each step its own status; a step it reached no target of
    (every candidate dropped, say) completed with it, or was skipped when it failed. While
    the segment runs, a step is running once it has a task, and pending before.
    """
    if execution_status in _OPEN_STEP_STATUSES:
        return ExecutionStatusModel.RUNNING.value if tasks else "pending"
    if tasks or execution_status == ExecutionStatusModel.COMPLETED.value:
        return execution_status
    return "skipped"


class RunProgressReader:
    """Reads the run an execution is a step of."""

    def __init__(
        self,
        history_repo: MongoExecutionHistoryRepository,
        lock_repo: MongoExecutionLockRepository,
        task_results: MongoTaskResultHistoryRepository,
        flow_runs: FlowRunController | None = None,
    ) -> None:
        self._history_repo = history_repo
        self._lock_repo = lock_repo
        self._task_results = task_results
        self._flow_runs = flow_runs

    def progress(
        self,
        project_id: str,
        execution: ExecutionHistoryRecord,
        run_executions: list[ExecutionHistoryRecord] | None = None,
    ) -> RunProgress | None:
        """The whole run this execution is a step of, or None.

        Steps are ``run_executions``, oldest first, when the caller knows the run's own, and
        otherwise the executions sharing ``note.flow_run_id``, which another run may share
        too. The plan comes from ``note.pipeline`` written by the calibration run flow.
        """
        note = execution.note or {}
        plan = note.get("pipeline")
        flow_run_id = note.get("flow_run_id")
        if not isinstance(plan, dict) or not isinstance(flow_run_id, str) or not flow_run_id:
            return None
        planned = plan.get("steps")
        if not isinstance(planned, list) or not planned:
            return None

        siblings: list[ExecutionHistoryRecord] = (
            run_executions
            if run_executions is not None
            else list(self._history_repo.list_by_flow_run_id(project_id, flow_run_id))
        )
        reconcile_with_prefect(siblings, self._flow_runs)
        entries: list[dict[str, Any]] = [entry for entry in planned if isinstance(entry, dict)]
        keys = step_keys([(str(entry.get("name") or ""), _step_id(entry)) for entry in entries])
        index_of = {
            key: int(entry.get("index", 0)) for entry, key in zip(entries, keys, strict=True)
        }
        by_index: dict[int, ExecutionHistoryRecord] = {}
        # Indexes of steps a V2 segment Execution ran together with others.
        segmented: set[int] = set()
        for doc in siblings:
            index = (doc.note or {}).get("step_index")
            if isinstance(index, int) and index not in by_index:
                by_index[index] = doc
            for key in segment_step_keys(doc) or ():
                step_index = index_of.get(key)
                if step_index is not None and step_index not in by_index:
                    by_index[step_index] = doc
                    segmented.add(step_index)
            if segment_step_keys(doc) is not None and isinstance(index, int):
                segmented.add(index)
        # Runs recorded before transform steps had executions mark none in their plan.
        records_transforms = plan.get(PLAN_RECORDS_TRANSFORMS) is True
        # Every started calibration step's tasks, read in one query rather than one per step.
        task_rows = self._task_results.list_progress_by_executions(
            project_id=project_id,
            execution_ids=list(
                dict.fromkeys(
                    by_index[index].execution_id
                    for entry in entries
                    if str(entry.get("kind") or "calibration") != "transform"
                    and (index := int(entry.get("index", 0))) in by_index
                )
            ),
        )

        steps: list[RunStepProgress] = []
        any_open = False
        last_terminal: str | None = None
        counted: set[str] = set()
        for entry, key in zip(entries, keys, strict=True):
            index = int(entry.get("index", 0))
            kind = str(entry.get("kind") or "calibration")
            started = by_index.get(index)
            base = RunStepProgress(
                index=index,
                name=str(entry.get("name") or ""),
                step_id=_step_id(entry),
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
            if started.status in _OPEN_STEP_STATUSES:
                any_open = True
            elif started.execution_id not in counted:
                last_terminal = started.status
            counted.add(started.execution_id)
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
            tasks = task_rows.get(started.execution_id, [])
            status = started.status
            if index in segmented:
                # V2 ran this step with others in one Execution: its own tasks only.
                tasks = [t for t in tasks if t.step_id == key]
                status = _segment_step_status(started.status, tasks)
            finished = [t for t in tasks if t.status in ("completed", "failed")]
            figures = [path for t in finished for path in t.figure_path]
            steps.append(
                base.model_copy(
                    update={
                        "execution_id": started.execution_id,
                        "status": status,
                        "task_total": len(tasks),
                        "task_finished": len(finished),
                        "task_failed": sum(1 for t in finished if t.status == "failed"),
                        "figure_paths": figures,
                    }
                )
            )

        root = min(by_index.items(), key=lambda item: item[0])[1] if by_index else execution
        status = self._run_status(project_id, by_index, steps, any_open, last_terminal)
        if status != ExecutionStatusModel.RUNNING.value:
            # The run ended: a step it never reached was skipped, and has no execution.
            for step in steps:
                if step.status == "pending":
                    step.status = "skipped"

        return RunProgress(
            name=str(plan.get("name") or execution.name),
            flow_run_id=flow_run_id,
            root_execution_id=root.execution_id,
            status=status,
            steps=steps,
        )

    def _run_status(
        self,
        project_id: str,
        by_index: dict[int, ExecutionHistoryRecord],
        steps: list[RunStepProgress],
        any_open: bool,
        last_terminal: str | None,
    ) -> str:
        """The run's overall status from its steps and, between steps, the project lock."""
        if any_open:
            return ExecutionStatusModel.RUNNING.value
        if last_terminal in (
            ExecutionStatusModel.FAILED.value,
            ExecutionStatusModel.CANCELLED.value,
        ):
            return last_terminal
        if any(s.status == "pending" for s in steps):
            # Between steps the flow still holds the project lock as the root
            # execution; without it the run died before finishing the plan.
            lock = self._lock_repo.get_lock_status(project_id)
            latest = self._history_repo.find_latest_by_project(project_id)
            held_by_run = (
                bool(lock) and latest is not None and latest.execution_id in by_index_ids(by_index)
            )
            return (
                ExecutionStatusModel.RUNNING.value
                if held_by_run
                else ExecutionStatusModel.FAILED.value
            )
        return last_terminal or ExecutionStatusModel.COMPLETED.value
