"""Bulk calibration evaluation runs: selection, execution, records, verdicts.

A run evaluates the latest result of one task for every qubit or coupling of
a chip through the Pi Agent Runtime's planner-less `/evaluate` route, and
stores one evaluation record per task result. The API process executes the
run in the background with bounded concurrency; stale work is marked
interrupted and can be retried without repeating completed evaluations.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import re
import uuid
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from bunnet import SortDirection
from fastapi import HTTPException, status
from pymongo.errors import DuplicateKeyError

from qdash.agent.config import load_agent_config
from qdash.api.schemas.evaluation import (
    EvaluationItem,
    EvaluationRunDetailResponse,
    EvaluationRunSummary,
)
from qdash.api.services.pi_chat_service import thinking_level
from qdash.api.services.pi_evaluation_service import (
    EvaluationRuntimeError,
    evaluate_task_result,
)
from qdash.common.utils.datetime import end_of_day, ensure_timezone, now, parse_date, start_of_day
from qdash.datamodel.evaluation import (
    EvaluationCallModel,
    EvaluationExampleModel,
    EvaluationFigureModel,
    EvaluationInputModel,
    EvaluationOutputModel,
    EvaluationPlannerModel,
    EvaluationVerdictIssue,
    EvaluationVerdictModel,
    EvaluatorModel,
)
from qdash.dbmodel.agent_chat_turn import AgentChatTurnDocument
from qdash.dbmodel.evaluation import EvaluationDocument
from qdash.dbmodel.evaluation_asset import EvaluationAssetDocument
from qdash.dbmodel.evaluation_run import EvaluationRunDocument

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from qdash.api.services.knowledge_draft_service import KnowledgeDraft
    from qdash.api.services.pi_chat_service import QDashAuth
    from qdash.dbmodel.task_result_history import TaskResultHistoryDocument
    from qdash.repository.chip import MongoChipRepository
    from qdash.repository.task_result_history import MongoTaskResultHistoryRepository

logger = logging.getLogger(__name__)

# Evaluations sent to the runtime at once per run. The calibration VLM serves
# several requests concurrently; two keeps a 64-qubit run under twenty minutes
# without starving the chat.
DEFAULT_CONCURRENCY = int(os.environ.get("EVALUATION_CONCURRENCY", "2"))
STALE_AFTER = timedelta(
    seconds=max(60, int(os.environ.get("EVALUATION_STALE_AFTER_SECONDS", "1800")))
)
HEARTBEAT_SECONDS = max(5, int(os.environ.get("EVALUATION_HEARTBEAT_SECONDS", "30")))
MAX_SNAPSHOT_BYTES = 10 * 1024 * 1024
# Most runs one list request returns; older runs are reached with `skip`.
MAX_RUNS_PAGE = 200
# A task result is evaluable once the calibration has stopped touching it.
TERMINAL_STATUSES = frozenset({"completed", "failed"})
TRIGGERS = frozenset({"bulk", "single", "chat"})
MODES = frozenset({"direct", "planner"})


def planner_model_config() -> tuple[dict[str, str], str | None]:
    """The chat planner the UI would use, as the runtime wants it, with its thinking level."""
    config = load_agent_config()
    model = config.chat_models[0] if config.chat_models else config.model
    return (
        {"provider": model.provider, "name": model.name},
        thinking_level(config.model_copy(update={"model": model})),
    )


def evaluation_model_config(requested: dict[str, str] | None) -> dict[str, str] | None:
    """Resolve a requested evaluator against the configured evaluation model list."""
    candidates = load_agent_config().evaluation_models
    if not candidates:
        if requested is not None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="no evaluation models are configured",
            )
        return None
    if requested is None:
        default = candidates[0]
        return {"provider": default.provider, "name": default.name}
    selected = next(
        (
            candidate
            for candidate in candidates
            if candidate.provider == requested.get("provider")
            and candidate.name == requested.get("name")
        ),
        None,
    )
    if selected is None:
        identity = f"{requested.get('provider', '')}/{requested.get('name', '')}"
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"evaluation model {identity} is not configured",
        )
    return {"provider": selected.provider, "name": selected.name}


def _model_from_identity(identity: str | None) -> dict[str, str] | None:
    """Parse a stored `provider/modelId`, preserving slashes in the model id."""
    if identity is None or identity == "" or "/" not in identity:
        return None
    provider, name = identity.split("/", 1)
    return {"provider": provider, "name": name}


@dataclass
class RunsPage:
    """One page of runs, newest first."""

    runs: list[EvaluationRunSummary]
    has_more: bool
    total: int


@dataclass
class RunSelection:
    """A created run, its queued evaluations, and why entities were left out."""

    run: EvaluationRunDocument
    evaluations: list[EvaluationDocument]
    skipped: dict[str, str] = field(default_factory=dict)


def _natural_key(qid: str) -> tuple[Any, ...]:
    return tuple(int(part) if part.isdigit() else part for part in re.split(r"(\d+)", qid))


def _success(doc: EvaluationDocument) -> bool:
    diagnosis = doc.output.diagnosis if doc.output else None
    return isinstance(diagnosis, dict) and diagnosis.get("success") is True


def _to_item(
    doc: EvaluationDocument, figures: dict[str, tuple[list[str], list[str]]] | None = None
) -> EvaluationItem:
    figure_path, json_figure_path = (figures or {}).get(doc.task_id, ([], []))
    return EvaluationItem(
        evaluation_id=doc.evaluation_id,
        run_id=doc.run_id,
        task_id=doc.task_id,
        task_name=doc.task_name,
        qid=doc.qid,
        execution_id=doc.execution_id,
        figure_path=figure_path,
        json_figure_path=json_figure_path,
        status=doc.status,
        requested_at=doc.requested_at,
        started_at=doc.started_at,
        completed_at=doc.completed_at,
        error=doc.error,
        input=doc.input,
        output=doc.output,
        evaluator=doc.evaluator,
        planner=doc.planner,
        verdict=doc.verdict,
        verdicts=doc.verdicts,
        verdict_history=doc.verdict_history,
    )


def _summary(
    run: EvaluationRunDocument, evaluations: list[EvaluationDocument]
) -> EvaluationRunSummary:
    completed = [doc for doc in evaluations if doc.status == "completed"]
    models = sorted({doc.output.model or "" for doc in completed if doc.output} - {""})
    evaluators_by_identity = {
        (
            doc.evaluator.name,
            doc.evaluator.version,
            doc.evaluator.source,
            doc.evaluator.commit,
        ): doc.evaluator
        for doc in completed
        if doc.evaluator
    }
    evaluators = list(evaluators_by_identity.values())
    return EvaluationRunSummary(
        run_id=run.run_id,
        chip_id=run.chip_id,
        task_name=run.task_name,
        entity_type=run.entity_type,
        date=run.date,
        question=run.question,
        knowledge_draft_id=run.knowledge_draft_id,
        knowledge_draft_name=run.knowledge_draft_name,
        trigger=run.trigger,
        mode=run.mode,
        with_examples=run.with_examples,
        planner_model=run.planner_model,
        evaluation_model=run.evaluation_model,
        requested_by=run.requested_by,
        requested_at=run.requested_at,
        completed_at=run.completed_at,
        status=run.status,
        total=run.total,
        completed_count=run.completed_count,
        failed_count=run.failed_count,
        interrupted_count=sum(1 for doc in evaluations if doc.status == "interrupted"),
        cancelled_count=sum(1 for doc in evaluations if doc.status == "cancelled"),
        pending_count=sum(1 for doc in evaluations if doc.status in {"pending", "running"}),
        parsed_count=sum(1 for doc in completed if doc.output and doc.output.parsed),
        complete_count=sum(1 for doc in completed if doc.output and doc.output.complete),
        elapsed_ms=(
            int((run.completed_at - run.requested_at).total_seconds() * 1000)
            if run.completed_at
            else None
        ),
        duration_ms_total=sum(doc.output.duration_ms for doc in completed if doc.output),
        success_count=sum(1 for doc in completed if _success(doc)),
        agree_count=sum(1 for doc in evaluations if doc.verdict and doc.verdict.agree is True),
        disagree_count=sum(1 for doc in evaluations if doc.verdict and doc.verdict.agree is False),
        reference_used_count=sum(1 for doc in completed if doc.input and doc.input.reference_used),
        examples_used_count=sum(
            1 for doc in completed if doc.input and doc.input.examples_used > 0
        ),
        model=models[0] if len(models) == 1 else None,
        models=models,
        evaluator=evaluators[0] if len(evaluators) == 1 else None,
        evaluators=evaluators,
    )


def _input_from_record(
    record: dict[str, Any],
    question: str | None,
    *,
    reference_requested: bool = True,
    examples_requested: bool = False,
) -> EvaluationInputModel:
    knowledge = record.get("knowledge") or {}
    evaluation = record.get("evaluation") or {}
    examples = [
        EvaluationExampleModel(
            id=str(example.get("id") or ""),
            title=str(example.get("title") or ""),
            outcome=str(example.get("outcome") or ""),
            status=str(example.get("status") or ""),
            figures=_figures_from(example.get("figures")),
        )
        for example in record.get("examples") or []
        if isinstance(example, dict)
    ]
    return EvaluationInputModel(
        context=str(record.get("context") or ""),
        prompt=evaluation.get("prompt"),
        system_prompt=evaluation.get("system_prompt"),
        question=question,
        knowledge_chars=knowledge.get("chars"),
        knowledge_sha256=knowledge.get("sha256"),
        reference_requested=reference_requested,
        reference_used=bool(knowledge.get("sha256")),
        examples_requested=examples_requested,
        examples_used=len(examples),
        figures=_figures_from(record.get("figures")),
        examples=examples,
    )


def _figures_from(value: Any) -> list[EvaluationFigureModel]:
    return [
        EvaluationFigureModel(
            sha256=str(figure.get("sha256", "")),
            mime_type=str(figure.get("mime_type", "")),
            bytes=int(figure.get("bytes", 0)),
            path=figure.get("path") or None,
        )
        for figure in value or []
        if isinstance(figure, dict)
    ]


def _context_window(model: Any) -> int | None:
    """The configured context window (`num_ctx`) of the `provider/name` that judged."""
    if not isinstance(model, str) or not model:
        return None
    try:
        config = load_agent_config()
    except Exception:
        logger.warning("agent config unavailable; context window of %s unknown", model)
        return None
    for candidate in [*config.evaluation_models, *config.chat_models, config.model]:
        if f"{candidate.provider}/{candidate.name}" == model:
            return candidate.num_ctx
    return None


def _output_from_record(record: dict[str, Any]) -> EvaluationOutputModel:
    evaluation = record.get("evaluation") or {}
    diagnosis = evaluation.get("diagnosis")
    parsed = isinstance(diagnosis, dict)
    return EvaluationOutputModel(
        model=evaluation.get("model"),
        fallback=evaluation.get("fallback") is True,
        diagnosis=diagnosis if parsed else None,
        raw=evaluation.get("raw"),
        answers=_answers_from(evaluation.get("answers")),
        questions=[key for key in evaluation.get("questions") or [] if isinstance(key, str)],
        parsed=parsed,
        attempts=evaluation.get("attempts")
        if isinstance(evaluation.get("attempts"), int)
        else None,
        structured=evaluation.get("structured")
        if isinstance(evaluation.get("structured"), bool)
        else None,
        stop_reason=evaluation.get("stop_reason")
        if isinstance(evaluation.get("stop_reason"), str)
        else None,
        calls=_calls_from(evaluation.get("calls")),
        duration_ms=int(evaluation.get("duration_ms") or 0),
        usage=evaluation.get("usage") if isinstance(evaluation.get("usage"), dict) else None,
        # Kept with the record: a later change to the config does not rewrite it.
        context_window=_context_window(evaluation.get("model")),
    )


def _answers_from(value: Any) -> dict[str, str] | None:
    if not isinstance(value, dict):
        return None
    answers: dict[str, str] = {
        str(key): text for key, text in value.items() if isinstance(text, str) and text.strip()
    }
    return answers or None


def _calls_from(value: Any) -> list[EvaluationCallModel]:
    calls: list[EvaluationCallModel] = []
    for call in value if isinstance(value, list) else []:
        if not isinstance(call, dict) or not isinstance(call.get("stop_reason"), str):
            continue
        calls.append(
            EvaluationCallModel(
                question=call.get("question") if isinstance(call.get("question"), str) else None,
                duration_ms=int(call.get("duration_ms") or 0),
                stop_reason=call["stop_reason"],
                structured=call.get("structured") is True,
                input_tokens=(
                    call.get("input_tokens") if isinstance(call.get("input_tokens"), int) else None
                ),
                output_tokens=(
                    call.get("output_tokens")
                    if isinstance(call.get("output_tokens"), int)
                    else None
                ),
                missing_keys=[
                    key for key in call.get("missing_keys") or [] if isinstance(key, str)
                ],
            )
        )
    return calls


def _planner_from_record(record: dict[str, Any]) -> EvaluationPlannerModel | None:
    planner = record.get("planner")
    if not isinstance(planner, dict) or not planner.get("model"):
        return None
    return EvaluationPlannerModel(
        model=str(planner["model"]),
        answer=str(planner.get("answer") or ""),
        tool_calls=[str(name) for name in planner.get("tool_calls") or []],
        duration_ms=int(planner.get("duration_ms") or 0),
    )


def _evaluator_from_record(record: dict[str, Any]) -> EvaluatorModel | None:
    evaluator = record.get("evaluator")
    if not isinstance(evaluator, dict) or not evaluator.get("name"):
        return None
    return EvaluatorModel(
        name=str(evaluator["name"]),
        version=str(evaluator.get("version") or "unknown"),
        source=str(evaluator.get("source") or "package"),
        commit=evaluator.get("commit"),
    )


class EvaluationService:
    """Create, execute and read bulk evaluation runs."""

    def __init__(
        self,
        chip_repository: MongoChipRepository,
        task_result_repository: MongoTaskResultHistoryRepository,
        *,
        concurrency: int = DEFAULT_CONCURRENCY,
        evaluate: Callable[..., Awaitable[dict[str, Any]]] = evaluate_task_result,
    ) -> None:
        self._chip_repo = chip_repository
        self._task_result_repo = task_result_repository
        self._concurrency = max(1, concurrency)
        self._evaluate = evaluate
        # Background runs, referenced so the event loop does not drop them.
        self._background: dict[str, asyncio.Task[None]] = {}

    # --- selection -----------------------------------------------------------------------

    def request_run(
        self,
        *,
        project_id: str,
        chip_id: str,
        task: str,
        entity_type: str,
        date: str | None = None,
        task_ids: list[str] | None = None,
        qids: list[str] | None = None,
        knowledge_draft: KnowledgeDraft | None = None,
        trigger: str = "bulk",
        mode: str = "direct",
        evaluation_model: dict[str, str] | None = None,
        with_examples: bool = False,
        requested_by: str,
    ) -> RunSelection:
        """Create a run over the latest evaluable result of `task` per entity.

        `task_ids` or `qids` narrow the run to named results or entities; the
        rest are out of scope rather than skipped. A `knowledge_draft` replaces
        the shared knowledge of `task` for this run only.
        """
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
        if knowledge_draft is not None:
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
        planner_model: str | None = None
        if mode == "planner":
            model, _ = planner_model_config()
            planner_model = f"{model['provider']}/{model['name']}"
        selected_evaluation_model = evaluation_model_config(evaluation_model)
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
            targets = self._task_result_repo.find(
                {
                    "project_id": project_id,
                    "chip_id": chip_id,
                    "name": task,
                    "task_id": {"$in": sorted(requested)},
                    "qid": {"$in": qids},
                }
            )
            if effective_date is not None:
                parsed = parse_date(effective_date, "YYYYMMDD")
                targets = [
                    doc
                    for doc in targets
                    if start_of_day(parsed)
                    <= (ensure_timezone(doc.start_at) or start_of_day(parsed))
                    < end_of_day(parsed)
                ]
            targets.sort(key=lambda doc: (_natural_key(doc.qid or ""), doc.task_id))
        else:
            latest = self._latest_results(
                project_id=project_id, chip_id=chip_id, task=task, qids=qids, date=effective_date
            )
            targets = [
                latest[qid]
                for qid in sorted(qids, key=_natural_key)
                if qid in latest and (not chosen or qid in chosen)
            ]
            for qid in sorted(qids, key=_natural_key):
                if chosen and qid not in chosen:
                    continue
                if qid not in latest:
                    skipped[qid] = "no result"
        run = EvaluationRunDocument(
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
        evaluations: list[EvaluationDocument] = []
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
                EvaluationDocument(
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
        run.insert()
        EvaluationDocument.insert_many(evaluations)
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

    def _latest_results(
        self,
        *,
        project_id: str,
        chip_id: str,
        task: str,
        qids: list[str],
        date: str | None,
    ) -> dict[str, TaskResultHistoryDocument]:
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
        latest: dict[str, TaskResultHistoryDocument] = {}
        for doc in docs:
            if doc.qid and doc.qid not in latest:
                latest[doc.qid] = doc
        return latest

    # --- execution -----------------------------------------------------------------------

    def launch(self, run_id: str, auth: QDashAuth) -> None:
        """Execute a run in the background of the current event loop."""
        task = asyncio.get_running_loop().create_task(self.execute_run(run_id, auth))
        self._background[run_id] = task
        task.add_done_callback(
            lambda finished: (
                self._background.pop(run_id, None)
                if self._background.get(run_id) is finished
                else None
            )
        )

    async def execute_run(self, run_id: str, auth: QDashAuth) -> None:
        """Evaluate every pending item of a run, a few at a time, then close the run."""
        run = EvaluationRunDocument.find_one(EvaluationRunDocument.run_id == run_id).run()
        if run is None:
            return
        pending = EvaluationDocument.find(
            EvaluationDocument.run_id == run_id, EvaluationDocument.status == "pending"
        ).to_list()
        semaphore = asyncio.Semaphore(self._concurrency)
        model: dict[str, str] | None = None
        thinking: str | None = None
        if run.mode == "planner":
            model, thinking = planner_model_config()
        evaluation_model = _model_from_identity(run.evaluation_model)
        heartbeat = asyncio.create_task(self._heartbeat(run_id))

        async def one(doc: EvaluationDocument) -> None:
            async with semaphore:
                await self._evaluate_one(
                    doc,
                    run,
                    auth,
                    model=model,
                    evaluation_model=evaluation_model,
                    thinking=thinking,
                )
                self._refresh_run(run_id)

        try:
            await asyncio.gather(*(one(doc) for doc in pending))
        finally:
            heartbeat.cancel()
            with suppress(asyncio.CancelledError):
                await heartbeat
            self._refresh_run(run_id)

    @staticmethod
    async def _heartbeat(run_id: str) -> None:
        """Keep a durable lease fresh while this process owns a run."""
        while True:
            run = EvaluationRunDocument.find_one(EvaluationRunDocument.run_id == run_id).run()
            if run is None or run.status != "running":
                return
            run.heartbeat_at = now()
            run.save()
            await asyncio.sleep(HEARTBEAT_SECONDS)

    async def _evaluate_one(
        self,
        doc: EvaluationDocument,
        run: EvaluationRunDocument,
        auth: QDashAuth,
        *,
        model: dict[str, str] | None = None,
        evaluation_model: dict[str, str] | None = None,
        thinking: str | None = None,
    ) -> None:
        doc.status = "running"
        doc.started_at = now()
        doc.save()
        try:
            record = await self._evaluate(
                doc.task_id,
                auth=auth,
                question=run.question,
                knowledge_draft_id=run.knowledge_draft_id,
                mode=run.mode,
                with_examples=run.with_examples,
                model=model,
                evaluation_model=evaluation_model,
                thinking_level=thinking,
            )
        except EvaluationRuntimeError as exc:
            self._fail(doc, str(exc))
            return
        except Exception as exc:
            logger.exception("evaluation %s of %s failed", doc.evaluation_id, doc.task_id)
            self._fail(doc, f"runtime: {exc}")
            return
        self._store_assets(doc.project_id, record)
        doc.input = _input_from_record(
            record,
            run.question,
            reference_requested=True,
            examples_requested=run.with_examples,
        )
        doc.output = _output_from_record(record)
        doc.evaluator = _evaluator_from_record(record)
        doc.planner = _planner_from_record(record)
        doc.status = "completed"
        doc.completed_at = now()
        doc.error = None
        doc.save()

    @staticmethod
    def _fail(doc: EvaluationDocument, error: str) -> None:
        doc.status = "failed"
        doc.error = error[:2000]
        doc.completed_at = now()
        doc.save()

    def _refresh_run(self, run_id: str) -> None:
        """Recompute a run's progress from its evaluations."""
        run = EvaluationRunDocument.find_one(EvaluationRunDocument.run_id == run_id).run()
        if run is None:
            return
        evaluations = EvaluationDocument.find(EvaluationDocument.run_id == run_id).to_list()
        run.total = len(evaluations)
        run.completed_count = sum(1 for doc in evaluations if doc.status == "completed")
        run.failed_count = sum(1 for doc in evaluations if doc.status == "failed")
        first = next((doc for doc in evaluations if doc.status == "completed"), None)
        if first is not None:
            run.model = run.model or (first.output.model if first.output else None)
            run.evaluator = run.evaluator or first.evaluator
        unfinished = any(doc.status in {"pending", "running"} for doc in evaluations)
        if not unfinished and run.status == "running":
            run.status = "completed"
            run.completed_at = now()
        run.save()

    @staticmethod
    def _store_assets(project_id: str, record: dict[str, Any]) -> None:
        """Persist exact figure bytes once, addressed by the recorded SHA-256."""
        figures = list(record.get("figures") or [])
        for example in record.get("examples") or []:
            if isinstance(example, dict):
                figures.extend(example.get("figures") or [])
        for figure in figures:
            if not isinstance(figure, dict) or not isinstance(figure.get("data"), str):
                continue
            try:
                raw = base64.b64decode(figure["data"], validate=True)
            except (ValueError, TypeError):
                continue
            sha256 = str(figure.get("sha256") or "")
            if not raw or len(raw) > MAX_SNAPSHOT_BYTES:
                continue
            if hashlib.sha256(raw).hexdigest() != sha256:
                logger.warning("discarding evaluation figure with a mismatched SHA-256")
                continue
            existing = EvaluationAssetDocument.find_one(
                EvaluationAssetDocument.project_id == project_id,
                EvaluationAssetDocument.sha256 == sha256,
            ).run()
            if existing is None:
                # Another worker may persist the same content-addressed image first.
                with suppress(DuplicateKeyError):
                    EvaluationAssetDocument(
                        project_id=project_id,
                        sha256=sha256,
                        mime_type=str(figure.get("mime_type") or "application/octet-stream"),
                        bytes=len(raw),
                        base64_data=figure["data"],
                    ).insert()

    # --- chat ------------------------------------------------------------------------------

    def chat_recorder(
        self,
        *,
        project_id: str,
        username: str,
        session_id: str | None,
        planner_model: str,
        task_id: str | None = None,
        request_id: str | None = None,
    ) -> ChatEvaluationRecorder:
        """A recorder for the evaluations one chat turn's planner makes.

        `task_id` is the task result a task chat is about: the figures it opens
        with are that result's, so a judgement of them without a tool-fetched
        provenance is filed under it. `request_id` names the turn: with it and
        `session_id`, each evaluation is stored once however many streams of the
        turn (the original and any reattach) report it.
        """
        return ChatEvaluationRecorder(
            self,
            project_id=project_id,
            username=username,
            session_id=session_id,
            planner_model=planner_model,
            task_id=task_id,
            request_id=request_id,
        )

    def chat_turn_recorder(
        self,
        *,
        project_id: str,
        username: str,
        session_id: str | None,
        request_id: str | None,
        planner_model: str,
        task_id: str | None,
        reattach: bool,
    ) -> ChatEvaluationRecorder | None:
        """The recorder for one chat turn, filed under what the turn was admitted with.

        The turn's first request (not a reattach) stores its project, planner model
        and task once (`AgentChatTurnDocument`); a later request of the same turn,
        a retry or a reattach, reads that record and never what it says itself, so
        a call first reported by a replay is filed exactly as the original stream
        would have filed it. A reattach whose turn has no record (it was admitted
        before records were kept, or its record could not be written) records
        nothing: its provenance is not known. Raises `ChatTurnRefusedError` when the
        turn was admitted in another project than `project_id`.
        """
        if session_id is None or session_id == "" or request_id is None or request_id == "":
            if reattach:
                return None
            # Without a turn identity a call cannot be named again; it is filed once, as streamed.
            return self.chat_recorder(
                project_id=project_id,
                username=username,
                session_id=session_id,
                planner_model=planner_model,
                task_id=task_id,
            )
        if reattach:
            turn = AgentChatTurnDocument.find_one(
                AgentChatTurnDocument.username == username,
                AgentChatTurnDocument.session_id == session_id,
                AgentChatTurnDocument.request_id == request_id,
            ).run()
            if turn is None:
                logger.warning(
                    "no admission record for chat turn %s of session %s; its evaluations "
                    "are not recorded from the reattach",
                    request_id,
                    session_id,
                )
                return None
        else:
            turn = self._admit_chat_turn(
                project_id=project_id,
                username=username,
                session_id=session_id,
                request_id=request_id,
                planner_model=planner_model,
                task_id=task_id,
            )
        if turn.project_id != project_id:
            raise ChatTurnRefusedError
        return ChatEvaluationRecorder(
            self,
            project_id=turn.project_id,
            username=turn.username,
            session_id=turn.session_id,
            planner_model=turn.planner_model,
            task_id=turn.task_id,
            request_id=turn.request_id,
        )

    def _admit_chat_turn(
        self,
        *,
        project_id: str,
        username: str,
        session_id: str,
        request_id: str,
        planner_model: str,
        task_id: str | None,
    ) -> AgentChatTurnDocument:
        """Store what the turn is admitted with, or read what its first request stored."""
        turn = AgentChatTurnDocument(
            username=username,
            session_id=session_id,
            request_id=request_id,
            project_id=project_id,
            planner_model=planner_model,
            task_id=task_id,
        )
        try:
            turn.insert()
        except DuplicateKeyError:
            stored = AgentChatTurnDocument.find_one(
                AgentChatTurnDocument.username == username,
                AgentChatTurnDocument.session_id == session_id,
                AgentChatTurnDocument.request_id == request_id,
            ).run()
            if not isinstance(stored, AgentChatTurnDocument):
                raise
            return stored
        return turn

    def record_chat_evaluation(
        self,
        *,
        project_id: str,
        username: str,
        planner_model: str,
        record: dict[str, Any],
        call_key: ChatCallKey | None = None,
    ) -> tuple[str, str] | None:
        """Store one `qcal_evaluate` call the chat planner made, as a run of one.

        The figures a chat judges come from a tool that fetched them for a task
        result; its id rides on the record. A judgement of a figure with no
        known task result (a user attachment) is not recorded.

        With `call_key`, the run and evaluation IDs are derived from it, so
        storing the same call again (a reattached stream replaying the turn, a
        concurrent stream of it, or a retry after a partial write) returns the
        stored IDs and changes nothing; a write that stopped between the run
        and the evaluation is completed. Raises when the call could not be stored.
        """
        task_id = record.get("task_id")
        if not isinstance(task_id, str) or not task_id:
            return None
        if call_key is not None:
            run_id, evaluation_id = call_key.ids(project_id, username)
            stored = EvaluationDocument.find_one(
                EvaluationDocument.evaluation_id == evaluation_id
            ).run()
            if stored is not None:
                return _same_chat_call(stored, project_id, run_id)
        else:
            run_id, evaluation_id = f"evr_{uuid.uuid4().hex}", f"ev_{uuid.uuid4().hex}"
        docs = self._task_result_repo.find({"project_id": project_id, "task_id": task_id}, limit=1)
        if not docs:
            return None
        doc = docs[0]
        output = _output_from_record(record)
        evaluator = _evaluator_from_record(record)
        self._store_assets(project_id, record)
        requested = now()
        run = EvaluationRunDocument(
            run_id=run_id,
            project_id=project_id,
            chip_id=doc.chip_id,
            task_name=doc.name,
            entity_type="coupling" if "-" in (doc.qid or "") else "qubit",
            trigger="chat",
            mode="planner",
            planner_model=planner_model,
            requested_by=username,
            requested_at=requested,
            completed_at=requested,
            status="completed",
            total=1,
            completed_count=1,
            model=output.model,
            evaluator=evaluator,
        )
        evaluation = EvaluationDocument(
            evaluation_id=evaluation_id,
            run_id=run.run_id,
            project_id=project_id,
            chip_id=doc.chip_id,
            task_id=task_id,
            task_name=doc.name,
            qid=doc.qid or "",
            execution_id=doc.execution_id or "",
            status="completed",
            requested_at=requested,
            started_at=requested,
            completed_at=requested,
            input=_input_from_record(
                record,
                None,
                reference_requested=True,
                examples_requested=bool(record.get("examples")),
            ),
            output=output,
            evaluator=evaluator,
            planner=EvaluationPlannerModel(model=planner_model),
        )
        if call_key is None:
            run.insert()
            evaluation.insert()
            return run.run_id, evaluation.evaluation_id
        # Another stream of the turn may store the same call at the same time:
        # the unique IDs let exactly one write win, and the first write is kept.
        try:
            run.insert()
        except DuplicateKeyError:
            existing_run = EvaluationRunDocument.find_one(
                EvaluationRunDocument.run_id == run_id
            ).run()
            if existing_run is None or existing_run.project_id != project_id:
                raise
        try:
            evaluation.insert()
        except DuplicateKeyError:
            stored = EvaluationDocument.find_one(
                EvaluationDocument.evaluation_id == evaluation_id
            ).run()
            if stored is None:
                raise
            return _same_chat_call(stored, project_id, run_id)
        return run_id, evaluation_id

    def attach_chat_answer(
        self, evaluation_ids: list[str], answer: str, *, project_id: str | None = None
    ) -> None:
        """Keep the planner's final answer with the evaluations it made in the turn.

        Setting the same answer again, as a reattached stream of the turn does, changes
        nothing. With `project_id`, evaluations of other projects are left alone.
        """
        if not evaluation_ids or not answer:
            return
        query: dict[str, Any] = {"evaluation_id": {"$in": evaluation_ids}}
        if project_id is not None:
            query["project_id"] = project_id
        for doc in EvaluationDocument.find(query).to_list():
            if doc.planner is None or doc.planner.answer == answer:
                continue
            doc.planner = doc.planner.model_copy(update={"answer": answer})
            doc.save()

    # --- reads ---------------------------------------------------------------------------

    def summarize(self, run: EvaluationRunDocument) -> EvaluationRunSummary:
        """The run with counts derived from its evaluations."""
        if self._reconcile_run(run):
            refreshed = EvaluationRunDocument.find_one(
                EvaluationRunDocument.run_id == run.run_id
            ).run()
            if isinstance(refreshed, EvaluationRunDocument):
                run = refreshed
        evaluations = EvaluationDocument.find(EvaluationDocument.run_id == run.run_id).to_list()
        return _summary(run, evaluations)

    def list_runs(
        self,
        *,
        project_id: str,
        chip_id: str | None = None,
        task: str | None = None,
        limit: int = 20,
        skip: int = 0,
    ) -> list[EvaluationRunSummary]:
        """Runs of a project, newest first, optionally for one chip or task."""
        return self.list_runs_page(
            project_id=project_id, chip_id=chip_id, task=task, limit=limit, skip=skip
        ).runs

    def list_runs_page(
        self,
        *,
        project_id: str,
        chip_id: str | None = None,
        task: str | None = None,
        limit: int = 20,
        skip: int = 0,
    ) -> RunsPage:
        """One page of the project's runs, newest first, with whether older runs follow it.

        Runs requested at the same instant are ordered by run ID, so consecutive pages
        neither repeat nor drop a run. `limit` is clamped to 1..MAX_RUNS_PAGE and `skip`
        to at least 0; there is no cap on how far back `skip` reaches.
        """
        size = max(1, min(limit, MAX_RUNS_PAGE))
        query: dict[str, Any] = {"project_id": project_id}
        if chip_id is not None and chip_id != "":
            query["chip_id"] = chip_id
        if task is not None and task != "":
            query["task_name"] = task
        runs = (
            EvaluationRunDocument.find(query)
            .sort(
                [("requested_at", SortDirection.DESCENDING), ("run_id", SortDirection.DESCENDING)]
            )
            .skip(max(0, skip))
            .limit(size + 1)
            .to_list()
        )
        has_more = len(runs) > size
        runs = runs[:size]
        total = EvaluationRunDocument.find(query).count()
        if not runs:
            return RunsPage(runs=[], has_more=False, total=total)
        for index, run in enumerate(runs):
            if self._reconcile_run(run):
                refreshed = EvaluationRunDocument.find_one(
                    EvaluationRunDocument.run_id == run.run_id
                ).run()
                if refreshed is not None:
                    runs[index] = refreshed
        by_run: dict[str, list[EvaluationDocument]] = {run.run_id: [] for run in runs}
        for doc in EvaluationDocument.find({"run_id": {"$in": list(by_run)}}).to_list():
            by_run.setdefault(doc.run_id, []).append(doc)
        return RunsPage(
            runs=[_summary(run, by_run[run.run_id]) for run in runs],
            has_more=has_more,
            total=total,
        )

    def get_run(self, *, project_id: str, run_id: str) -> EvaluationRunDetailResponse:
        """One run with its evaluations in entity order."""
        run = self._require_run(project_id, run_id)
        if self._reconcile_run(run):
            run = self._require_run(project_id, run_id)
        evaluations = EvaluationDocument.find(EvaluationDocument.run_id == run_id).to_list()
        evaluations.sort(key=lambda doc: _natural_key(doc.qid))
        figures = self._figures_of(project_id, [doc.task_id for doc in evaluations])
        return EvaluationRunDetailResponse(
            run=_summary(run, evaluations),
            evaluations=[_to_item(doc, figures) for doc in evaluations],
        )

    def _figures_of(
        self, project_id: str, task_ids: list[str]
    ) -> dict[str, tuple[list[str], list[str]]]:
        """Figure paths of the task results, in one query, for display next to the records."""
        if not task_ids:
            return {}
        docs = self._task_result_repo.find(
            {"project_id": project_id, "task_id": {"$in": list(set(task_ids))}}
        )
        return {
            doc.task_id: (list(doc.figure_path or []), list(doc.json_figure_path or []))
            for doc in docs
        }

    def list_for_task(self, *, project_id: str, task_id: str) -> list[EvaluationItem]:
        """Every evaluation of one task result, newest first."""
        docs = (
            EvaluationDocument.find(
                EvaluationDocument.project_id == project_id, EvaluationDocument.task_id == task_id
            )
            .sort([("requested_at", SortDirection.DESCENDING)])
            .to_list()
        )
        figures = self._figures_of(project_id, [task_id])
        return [_to_item(doc, figures) for doc in docs]

    def set_verdict(
        self,
        *,
        project_id: str,
        evaluation_id: str,
        agree: bool | None,
        note: str | None,
        issues: list[EvaluationVerdictIssue],
        username: str,
    ) -> EvaluationItem:
        """Record a person's judgement; `agree=None` with no note clears it."""
        doc = EvaluationDocument.find_one(
            EvaluationDocument.project_id == project_id,
            EvaluationDocument.evaluation_id == evaluation_id,
        ).run()
        if doc is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"evaluation {evaluation_id} not found",
            )
        note = (note or "").strip() or None
        event = EvaluationVerdictModel(
            agree=agree, note=note, issues=issues, username=username, updated_at=now()
        )
        prior_current = doc.verdicts or ([doc.verdict] if doc.verdict else [])
        prior_history = doc.verdict_history or ([doc.verdict] if doc.verdict else [])
        doc.verdict_history = [*prior_history, event]
        current = [verdict for verdict in prior_current if verdict.username != username]
        if agree is not None or note is not None or issues:
            current.append(event)
        doc.verdicts = current
        doc.verdict = max(current, key=lambda verdict: verdict.updated_at) if current else None
        doc.save()
        return _to_item(doc)

    def cancel_run(self, *, project_id: str, run_id: str) -> EvaluationRunSummary:
        """Cancel unfinished evaluations and stop this worker's background task."""
        run = self._require_run(project_id, run_id)
        if run.status != "running":
            return self.summarize(run)
        completed_at = now()
        for doc in EvaluationDocument.find(EvaluationDocument.run_id == run_id).to_list():
            if doc.status in {"pending", "running"}:
                doc.status = "cancelled"
                doc.error = "cancelled by user"
                doc.completed_at = completed_at
                doc.save()
        run.status = "cancelled"
        run.completed_at = completed_at
        run.save()
        task = self._background.get(run_id)
        if task is not None:
            task.cancel()
        self._refresh_run(run_id)
        return self.summarize(run)

    def retry_run(self, *, project_id: str, run_id: str) -> tuple[EvaluationRunSummary, int]:
        """Reset failed, interrupted or cancelled items so the caller can relaunch the run."""
        run = self._require_run(project_id, run_id)
        active = self._background.get(run_id)
        if active is not None and not active.done():
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="run is still active")
        retried = 0
        for doc in EvaluationDocument.find(EvaluationDocument.run_id == run_id).to_list():
            if doc.status not in {"failed", "interrupted", "cancelled"}:
                continue
            doc.status = "pending"
            doc.started_at = None
            doc.completed_at = None
            doc.error = None
            doc.save()
            retried += 1
        if retried == 0:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="run has no failed, interrupted or cancelled evaluations to retry",
            )
        run.status = "running"
        run.completed_at = None
        run.heartbeat_at = None
        run.save()
        self._refresh_run(run_id)
        return self.summarize(run), retried

    def evaluation_asset(
        self, *, project_id: str, evaluation_id: str, sha256: str
    ) -> tuple[bytes, str]:
        """Return a snapshotted figure only when the evaluation references its hash."""
        doc = EvaluationDocument.find_one(
            EvaluationDocument.project_id == project_id,
            EvaluationDocument.evaluation_id == evaluation_id,
        ).run()
        if doc is None or doc.input is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="figure not found")
        referenced = {figure.sha256 for figure in doc.input.figures}
        referenced.update(
            figure.sha256 for example in doc.input.examples for figure in example.figures
        )
        if sha256 not in referenced:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="figure not found")
        asset = EvaluationAssetDocument.find_one(
            EvaluationAssetDocument.project_id == project_id,
            EvaluationAssetDocument.sha256 == sha256,
        ).run()
        if not isinstance(asset, EvaluationAssetDocument):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="figure not found")
        return base64.b64decode(asset.base64_data), asset.mime_type

    def _reconcile_run(self, run: EvaluationRunDocument) -> bool:
        """Close unfinished work that this process cannot own after its lease expires."""
        if run.status != "running" or run.run_id in self._background:
            return False
        cutoff = now() - STALE_AFTER
        heartbeat_at = ensure_timezone(run.heartbeat_at or run.requested_at)
        if heartbeat_at is not None and heartbeat_at > cutoff:
            return False
        unfinished = EvaluationDocument.find(
            {"run_id": run.run_id, "status": {"$in": ["pending", "running"]}}
        ).to_list()
        if not unfinished:
            self._refresh_run(run.run_id)
            return True
        completed_at = now()
        for doc in unfinished:
            doc.status = "interrupted"
            doc.error = "evaluation worker stopped before completion; retry the run"
            doc.completed_at = completed_at
            doc.save()
        self._refresh_run(run.run_id)
        refreshed = EvaluationRunDocument.find_one(EvaluationRunDocument.run_id == run.run_id).run()
        if refreshed is not None:
            refreshed.status = "interrupted"
            refreshed.save()
        return True

    def _require_run(self, project_id: str, run_id: str) -> EvaluationRunDocument:
        run = EvaluationRunDocument.find_one(
            EvaluationRunDocument.project_id == project_id, EvaluationRunDocument.run_id == run_id
        ).run()
        if not isinstance(run, EvaluationRunDocument):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail=f"evaluation run {run_id} not found"
            )
        return run


@dataclass(frozen=True)
class ChatCallKey:
    """One evaluation tool call of one chat turn, as every stream of the turn names it.

    `call` names the call within the turn: the durable entry of its result in the
    runtime's transcript, which every stream of the turn reports the same way
    whatever ID the model gave the call.
    """

    session_id: str
    request_id: str
    call: str

    def ids(self, project_id: str, username: str) -> tuple[str, str]:
        """The run and evaluation IDs of this call in the project's ledger."""
        material = json.dumps(
            [project_id, username, self.session_id, self.request_id, self.call],
            separators=(",", ":"),
        )
        digest = hashlib.sha256(material.encode()).hexdigest()[:32]
        return f"evr_{digest}", f"ev_{digest}"


class ChatTurnRefusedError(Exception):
    """A request of a chat turn came from another project than the turn's own."""

    detail = "This message was sent in another project; open the chat in that project."


def _same_chat_call(stored: EvaluationDocument, project_id: str, run_id: str) -> tuple[str, str]:
    """The IDs of a chat evaluation already stored for this call, refusing a foreign one."""
    if stored.project_id != project_id or stored.run_id != run_id:
        msg = f"evaluation {stored.evaluation_id} belongs to another chat call"
        raise RuntimeError(msg)
    return stored.run_id, stored.evaluation_id


class ChatEvaluationRecorder:
    """Records the evaluations the planner makes during one chat turn.

    `record` is called from the SSE translation on every `qcal_evaluate`
    result; `finish` once the turn's answer is known. Failures are logged and
    never interrupt the chat; an evaluation that was not stored is reported
    without IDs.

    With the turn's `session_id` and `request_id`, the original stream of a
    turn and every reattached stream that replays it store each call once, so
    a call whose result reached only a reattached stream is still recorded and
    the answer is attached by whichever stream sees the turn finish.
    """

    def __init__(
        self,
        service: EvaluationService,
        *,
        project_id: str,
        username: str,
        session_id: str | None,
        planner_model: str,
        task_id: str | None = None,
        request_id: str | None = None,
    ) -> None:
        self._service = service
        self._project_id = project_id
        self._username = username
        self._session_id = session_id
        self._request_id = request_id
        self._planner_model = planner_model
        self._task_id = task_id
        self.evaluation_ids: list[str] = []

    def record(self, record: dict[str, Any], call: str | None = None) -> dict[str, str] | None:
        """Store one evaluation; returns its run and evaluation ids, or None when not stored.

        `call` names the tool call within the turn; see `ChatCallKey`. A recorder of
        a known turn (with `session_id` and `request_id`) stores nothing without it.
        """
        if not record.get("task_id") and self._task_id is not None and self._task_id != "":
            # The opening figures of a task chat are the task's own.
            record = {**record, "task_id": self._task_id}
        key = None
        session_id, request_id = self._session_id, self._request_id
        if session_id is not None and request_id is not None and session_id and request_id:
            if call is None:
                # The call cannot be named the same way by every stream of the turn, so
                # storing it could file it twice: it is not stored.
                logger.warning(
                    "a chat evaluation without a result entry was not recorded (session %s)",
                    self._session_id,
                )
                return None
            key = ChatCallKey(session_id=session_id, request_id=request_id, call=call)
        try:
            ids = self._service.record_chat_evaluation(
                project_id=self._project_id,
                username=self._username,
                planner_model=self._planner_model,
                record=record,
                call_key=key,
            )
        except Exception:
            logger.exception("recording a chat evaluation failed (session %s)", self._session_id)
            return None
        if ids is None:
            return None
        run_id, evaluation_id = ids
        if evaluation_id not in self.evaluation_ids:
            self.evaluation_ids.append(evaluation_id)
        return {"run_id": run_id, "evaluation_id": evaluation_id}

    def finish(self, answer: str) -> None:
        """Attach the planner's answer to the evaluations of this turn."""
        try:
            self._service.attach_chat_answer(
                self.evaluation_ids, answer, project_id=self._project_id
            )
        except Exception:
            logger.exception("attaching the chat answer failed (session %s)", self._session_id)
