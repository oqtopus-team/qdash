"""Selection of the task results a new evaluation run covers."""

from __future__ import annotations

import re
import uuid
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException, status

from qdash.api.services.agent.evaluation.models import (
    RunSelection,
    evaluation_model_config,
    planner_model_config,
)
from qdash.common.utils.datetime import end_of_day, ensure_timezone, parse_date, start_of_day
from qdash.repository.evaluation import (
    EvaluationRunRecord,
    MongoEvaluationRepository,
    TaskEvaluationRecord,
)
from qdash.repository.types import SortDirection

if TYPE_CHECKING:
    from collections.abc import Collection

    from qdash.api.services.knowledge_draft_service import KnowledgeDraft
    from qdash.repository.chip import MongoChipRepository
    from qdash.repository.task_result_history import (
        MongoTaskResultHistoryRepository,
        TaskResultHistoryRecord,
    )

# A task result is evaluable once the calibration has stopped touching it.
TERMINAL_STATUSES = frozenset({"completed", "failed"})
TRIGGERS = frozenset({"bulk", "single", "chat"})
MODES = frozenset({"direct", "planner"})


def natural_key(qid: str) -> tuple[Any, ...]:
    """Sort key that orders numeric parts of an entity ID by value (`2` before `10`)."""
    return tuple(int(part) if part.isdigit() else part for part in re.split(r"(\d+)", qid))


def _validate_request(
    *, task: str, entity_type: str, trigger: str, mode: str, knowledge_draft: KnowledgeDraft | None
) -> None:
    if entity_type not in {"qubit", "coupling"}:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="entity_type must be 'qubit' or 'coupling'",
        )
    if trigger not in TRIGGERS or mode not in MODES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="trigger must be 'bulk', 'single' or 'chat' and mode 'direct' or 'planner'",
        )
    if knowledge_draft is None:
        return
    if knowledge_draft.task_name != task:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"the knowledge draft describes {knowledge_draft.task_name}, not {task}",
        )
    if mode != "direct":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="a knowledge draft can only be evaluated in direct mode",
        )


class RunSelector:
    """Create runs over the latest evaluable result of a task per chip entity."""

    def __init__(
        self,
        chip_repository: MongoChipRepository,
        task_result_repository: MongoTaskResultHistoryRepository,
        evaluation_repository: MongoEvaluationRepository | None = None,
    ) -> None:
        self._chip_repo = chip_repository
        self._task_result_repo = task_result_repository
        self._evaluation_repo = evaluation_repository or MongoEvaluationRepository()

    def select(
        self,
        *,
        project_id: str,
        chip_id: str,
        task: str,
        entity_type: str,
        date: str | None,
        task_ids: list[str] | None,
        qids: list[str] | None,
        knowledge_draft: KnowledgeDraft | None,
        trigger: str,
        mode: str,
        evaluation_model: dict[str, str] | None,
        with_examples: bool,
        requested_by: str,
        available_evaluation_models: Collection[tuple[str, str]] | None = None,
    ) -> RunSelection:
        """Create and store a run; see `EvaluationService.request_run`."""
        _validate_request(
            task=task,
            entity_type=entity_type,
            trigger=trigger,
            mode=mode,
            knowledge_draft=knowledge_draft,
        )
        planner_model: str | None = None
        if mode == "planner":
            model, _ = planner_model_config()
            planner_model = f"{model['provider']}/{model['name']}"
        selected_evaluation_model = evaluation_model_config(
            evaluation_model, available_evaluation_models
        )
        # Taken before `qids` is rebound to the chip's entity ids below.
        chosen = set(qids or [])
        is_latest = date is None or date == "latest"
        effective_date = None if is_latest else date
        try:
            qids = (
                self._entity_ids(project_id, chip_id, entity_type)
                if is_latest
                else self._historical_entity_ids(project_id, chip_id, entity_type, date or "")
            )
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

        requested = set(task_ids or [])
        skipped: dict[str, str] = {}
        if requested:
            targets = self._requested_results(
                project_id=project_id,
                chip_id=chip_id,
                task=task,
                task_ids=requested,
                qids=qids,
                date=effective_date,
            )
        else:
            latest = self._latest_results(
                project_id=project_id, chip_id=chip_id, task=task, qids=qids, date=effective_date
            )
            targets = [
                latest[qid]
                for qid in sorted(qids, key=natural_key)
                if qid in latest and (not chosen or qid in chosen)
            ]
            for qid in sorted(qids, key=natural_key):
                if chosen and qid not in chosen:
                    continue
                if qid not in latest:
                    skipped[qid] = "no result"
        run = EvaluationRunRecord(
            run_id=f"evr_{uuid.uuid4().hex}",
            project_id=project_id,
            chip_id=chip_id,
            task_name=task,
            entity_type=entity_type,
            date=effective_date,
            knowledge_draft_id=knowledge_draft.draft_id if knowledge_draft else None,
            knowledge_draft_name=knowledge_draft.filename if knowledge_draft else None,
            trigger=trigger,
            mode=mode,
            with_examples=with_examples,
            planner_model=planner_model,
            evaluation_model=(
                f"{selected_evaluation_model['provider']}/{selected_evaluation_model['name']}"
                if selected_evaluation_model is not None
                else None
            ),
            requested_by=requested_by,
        )
        evaluations: list[TaskEvaluationRecord] = []
        for doc in targets:
            qid = doc.qid or ""
            if chosen and qid not in chosen:
                continue
            if doc.status not in TERMINAL_STATUSES:
                skipped[qid] = f"status {doc.status}"
                continue
            if not doc.figure_path:
                skipped[qid] = "no figure"
                continue
            evaluations.append(
                TaskEvaluationRecord(
                    evaluation_id=f"ev_{uuid.uuid4().hex}",
                    run_id=run.run_id,
                    project_id=project_id,
                    chip_id=chip_id,
                    task_id=doc.task_id,
                    task_name=doc.name,
                    qid=qid,
                    execution_id=doc.execution_id or "",
                    requested_at=run.requested_at,
                )
            )
        if not evaluations:
            reasons = ", ".join(f"{qid}: {reason}" for qid, reason in list(skipped.items())[:8])
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"no evaluable result of {task} on {chip_id}"
                + (f" ({reasons})" if reasons else ""),
            )
        run.total = len(evaluations)
        self._evaluation_repo.insert_run(run, evaluations)
        return RunSelection(run=run, evaluations=evaluations, skipped=skipped)

    def _entity_ids(self, project_id: str, chip_id: str, entity_type: str) -> list[str]:
        qids = (
            self._chip_repo.get_qubit_ids(project_id, chip_id)
            if entity_type == "qubit"
            else self._chip_repo.get_coupling_ids(project_id, chip_id)
        )
        if not qids:
            raise ValueError(
                f"Chip {chip_id} not found or has no {entity_type}s in project {project_id}"
            )
        return qids

    def _historical_entity_ids(
        self, project_id: str, chip_id: str, entity_type: str, date: str
    ) -> list[str]:
        qids = (
            self._chip_repo.get_historical_qubit_ids(project_id, chip_id, date)
            if entity_type == "qubit"
            else self._chip_repo.get_historical_coupling_ids(project_id, chip_id, date)
        )
        if not qids:
            raise ValueError(f"Chip {chip_id} not found or has no {entity_type}s for date {date}")
        return qids

    def _requested_results(
        self,
        *,
        project_id: str,
        chip_id: str,
        task: str,
        task_ids: set[str],
        qids: list[str],
        date: str | None,
    ) -> list[TaskResultHistoryRecord]:
        """The named results of `task` on the chip's entities, of one day when given."""
        targets = self._task_result_repo.find(
            {
                "project_id": project_id,
                "chip_id": chip_id,
                "name": task,
                "task_id": {"$in": sorted(task_ids)},
                "qid": {"$in": qids},
            }
        )
        if date is not None:
            parsed = parse_date(date, "YYYYMMDD")
            targets = [
                doc
                for doc in targets
                if start_of_day(parsed)
                <= (ensure_timezone(doc.start_at) or start_of_day(parsed))
                < end_of_day(parsed)
            ]
        targets.sort(key=lambda doc: (natural_key(doc.qid or ""), doc.task_id))
        return targets

    def _latest_results(
        self,
        *,
        project_id: str,
        chip_id: str,
        task: str,
        qids: list[str],
        date: str | None,
    ) -> dict[str, TaskResultHistoryRecord]:
        """The newest result of `task` per entity, for the latest state or one day."""
        if date is None:
            docs = self._task_result_repo.find_latest_by_chip_and_qids(
                project_id=project_id, chip_id=chip_id, qids=qids, task_names=[task]
            )
        else:
            parsed = parse_date(date, "YYYYMMDD")
            docs = self._task_result_repo.find(
                {
                    "project_id": project_id,
                    "chip_id": chip_id,
                    "name": task,
                    "qid": {"$in": qids},
                    "start_at": {"$gte": start_of_day(parsed), "$lt": end_of_day(parsed)},
                },
                sort=[("end_at", SortDirection.DESCENDING)],
            )
        latest: dict[str, TaskResultHistoryRecord] = {}
        for doc in docs:
            if doc.qid and doc.qid not in latest:
                latest[doc.qid] = doc
        return latest
