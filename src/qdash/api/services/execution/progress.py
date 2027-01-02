"""Progress of a calibration run, assembled from the executions of its steps."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from qdash.api.schemas.execution import RunProgress, RunStepProgress
from qdash.api.services.execution.reconciliation import reconcile_with_prefect
from qdash.api.services.execution.step_status import (
    FINISHED_TASK_STATUSES,
    OPEN_STEP_STATUSES,
    filter_result,
    latest_attempts,
    lone_step_status,
    ran_after,
    segment_step_keys,
    segment_step_status,
    task_counts,
    taskless_step_status,
)
from qdash.datamodel.execution import ExecutionStatusModel
from qdash.datamodel.step_record import (
    PLAN_RECORDS_TRANSFORMS,
    read_filter_records,
    read_transform_record,
    step_keys,
)
from qdash.repository.run_ledger import NOTE_RUN_KEY

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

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


def by_index_ids(by_index: dict[int, ExecutionHistoryRecord]) -> set[str]:
    """Execution ids of a run's started steps."""
    return {doc.execution_id for doc in by_index.values()}


def _step_id(entry: dict[str, Any]) -> str | None:
    step_id = entry.get("step_id")
    return step_id if isinstance(step_id, str) else None


def _kind(entry: dict[str, Any]) -> str:
    return str(entry.get("kind") or "calibration")


def _passed_alone(
    index: int, earlier: Sequence[RunStepProgress], by_index: dict[int, ExecutionHistoryRecord]
) -> bool:
    """Whether the run went past a ``Barrier`` that no Execution names.

    One between two steps that already separate the run (two ConfigureAll, say) adds nothing
    to wait for, so the engine starts no Execution for it.
    """
    return any(started > index for started in by_index) or (
        bool(earlier) and earlier[-1].status == ExecutionStatusModel.COMPLETED.value
    )


def _scoped_siblings(
    execution: ExecutionHistoryRecord, siblings: Iterable[ExecutionHistoryRecord]
) -> list[ExecutionHistoryRecord]:
    """The ``siblings`` of one flow run that belong to the run of ``execution``.

    Another run or chip can share the flow run. A stamped execution belongs with those of the
    same run only, and one without a stamp with others without one: which run it is of is
    never guessed.
    """
    run_id = (execution.note or {}).get(NOTE_RUN_KEY)
    return [
        doc
        for doc in siblings
        if doc.chip_id == execution.chip_id and (doc.note or {}).get(NOTE_RUN_KEY) == run_id
    ]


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
        *,
        include_figures: bool = True,
        task_rows: Mapping[str, list[TaskProgressRow]] | None = None,
    ) -> RunProgress | None:
        """The whole run this execution is a step of, or None.

        Steps are ``run_executions``, oldest first, when the caller knows the run's own, and
        otherwise the executions sharing ``note.flow_run_id`` that belong to this one's run. The
        plan comes from ``note.pipeline`` written by the calibration run flow. ``task_rows``
        are the executions' task results when the caller has read them; otherwise they are
        read here, with their figure paths only for ``include_figures``.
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
            else _scoped_siblings(
                execution, self._history_repo.list_by_flow_run_id(project_id, flow_run_id)
            )
        )
        reconcile_with_prefect(siblings, self._flow_runs)
        entries: list[dict[str, Any]] = [entry for entry in planned if isinstance(entry, dict)]
        keys = step_keys([(str(entry.get("name") or ""), _step_id(entry)) for entry in entries])
        index_of = {
            key: int(entry.get("index", 0)) for entry, key in zip(entries, keys, strict=True)
        }
        by_index: dict[int, ExecutionHistoryRecord] = {}
        for doc in siblings:
            index = (doc.note or {}).get("step_index")
            if isinstance(index, int) and index not in by_index:
                by_index[index] = doc
            for key in segment_step_keys(doc) or ():
                step_index = index_of.get(key)
                if step_index is not None and step_index not in by_index:
                    by_index[step_index] = doc
        # Runs recorded before transform steps had executions mark none in their plan.
        records_transforms = plan.get(PLAN_RECORDS_TRANSFORMS) is True
        if task_rows is None:
            # Every started calibration step's tasks, in one query rather than one per step.
            task_rows = self._task_results.list_progress_by_executions(
                project_id=project_id,
                execution_ids=list(
                    dict.fromkeys(
                        by_index[index].execution_id
                        for entry in entries
                        if _kind(entry) == "calibration"
                        and (index := int(entry.get("index", 0))) in by_index
                    )
                ),
                include_figures=include_figures,
            )

        steps: list[RunStepProgress] = []
        any_open = False
        last_terminal: str | None = None
        counted: set[str] = set()
        for entry, key in zip(entries, keys, strict=True):
            index = int(entry.get("index", 0))
            kind = _kind(entry)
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
                elif kind == "barrier" and _passed_alone(index, steps, by_index):
                    base.status = ExecutionStatusModel.COMPLETED.value
                steps.append(base)
                continue
            if started.status in OPEN_STEP_STATUSES:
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
            if kind != "calibration":
                record = read_filter_records(started.note).get(key) if kind == "filter" else None
                steps.append(
                    base.model_copy(
                        update={
                            "execution_id": started.execution_id,
                            "status": taskless_step_status(
                                started.status,
                                steps[-1].status if steps else None,
                                kind=kind,
                                recorded=record is not None,
                                passed=ran_after(
                                    started, key, task_rows.get(started.execution_id, ())
                                ),
                            ),
                            "filter_result": filter_result(record) if record else None,
                        }
                    )
                )
                continue
            rows = task_rows.get(started.execution_id, [])
            in_segment = segment_step_keys(started) is not None
            if in_segment:
                # The Execution ran this step with others: its own tasks only.
                rows = [row for row in rows if row.step_id == key]
            tasks = latest_attempts(rows)
            step_status = segment_step_status if in_segment else lone_step_status
            steps.append(
                base.model_copy(
                    update={
                        "execution_id": started.execution_id,
                        "status": step_status(started.status, tasks),
                        **task_counts(tasks).model_dump(),
                        "task_finished": sum(t.status in FINISHED_TASK_STATUSES for t in tasks),
                        "figure_paths": [
                            path
                            for row in rows
                            if row.status in ("completed", "failed")
                            for path in row.figure_path
                        ],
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
