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
import logging
import os
from contextlib import contextmanager, suppress
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException, status

from qdash.api.schemas.evaluation import EvaluationRunDetailResponse
from qdash.api.services.evaluation import chat_recorder, lifecycle
from qdash.api.services.evaluation.assets import load_asset, store_assets
from qdash.api.services.evaluation.chat_recorder import ChatEvaluationRecorder
from qdash.api.services.evaluation.models import (
    ChatTurnRefusedError,
    RunsPage,
    model_from_identity,
    planner_model_config,
)
from qdash.api.services.evaluation.selection import RunSelector, natural_key
from qdash.api.services.evaluation.serialization import (
    evaluator_from_record,
    input_from_record,
    output_from_record,
    planner_from_record,
    run_summary,
    to_item,
)
from qdash.api.services.pi_evaluation_service import (
    EvaluationRuntimeError,
    evaluate_task_result,
)
from qdash.common.utils.datetime import now
from qdash.datamodel.evaluation import EvaluationVerdictIssue, EvaluationVerdictModel
from qdash.dbmodel.evaluation import EvaluationDocument
from qdash.dbmodel.evaluation_run import EvaluationRunDocument
from qdash.dbmodel.odm import SortDirection

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Collection, Generator

    from qdash.api.schemas.evaluation import EvaluationItem, EvaluationRunSummary
    from qdash.api.services.chat_types import JsonObject
    from qdash.api.services.evaluation.models import (
        ChatCallKey,
        EvaluationRecord,
        RunSelection,
    )
    from qdash.api.services.evaluation.serialization import TaskFigures
    from qdash.api.services.knowledge_draft_service import KnowledgeDraft
    from qdash.api.services.pi_chat import QDashAuth
    from qdash.repository.chip import MongoChipRepository
    from qdash.repository.task_result_history import MongoTaskResultHistoryRepository

logger = logging.getLogger(__name__)

# Evaluations sent to the runtime at once per run. The calibration VLM serves
# several requests concurrently; two keeps a 64-qubit run under twenty minutes
# without starving the chat.
DEFAULT_CONCURRENCY = int(os.environ.get("EVALUATION_CONCURRENCY", "2"))
# Most runs one list request returns; older runs are reached with `skip`.
MAX_RUNS_PAGE = 200


class EvaluationService:
    """Create, execute and read bulk evaluation runs."""

    def __init__(
        self,
        chip_repository: MongoChipRepository,
        task_result_repository: MongoTaskResultHistoryRepository,
        *,
        concurrency: int = DEFAULT_CONCURRENCY,
        evaluate: Callable[..., Awaitable[JsonObject]] = evaluate_task_result,
    ) -> None:
        self._task_result_repo = task_result_repository
        self._selector = RunSelector(chip_repository, task_result_repository)
        self._concurrency = max(1, concurrency)
        self._evaluate = evaluate
        # Background runs, referenced so the event loop does not drop them.
        self._background: dict[str, asyncio.Task[None]] = {}
        # Runs between a relaunch request and the launch of their task.
        self._launching: set[str] = set()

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
        available_evaluation_models: Collection[tuple[str, str]] | None = None,
    ) -> RunSelection:
        """Create a run over the latest evaluable result of `task` per entity.

        `task_ids` or `qids` narrow the run to named results or entities; the
        rest are out of scope rather than skipped. A `knowledge_draft` replaces
        the shared knowledge of `task` for this run only. Without an
        `evaluation_model`, the first of `available_evaluation_models` (from the
        runtime; ``None`` when unknown) judges the run.
        """
        return self._selector.select(
            project_id=project_id,
            chip_id=chip_id,
            task=task,
            entity_type=entity_type,
            date=date,
            task_ids=task_ids,
            qids=qids,
            knowledge_draft=knowledge_draft,
            trigger=trigger,
            mode=mode,
            evaluation_model=evaluation_model,
            with_examples=with_examples,
            requested_by=requested_by,
            available_evaluation_models=available_evaluation_models,
        )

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
        run = lifecycle.find_run(run_id)
        if run is None:
            return
        pending = EvaluationDocument.find({"run_id": run_id, "status": "pending"}).to_list()
        semaphore = asyncio.Semaphore(self._concurrency)
        model: dict[str, str] | None = None
        thinking: str | None = None
        if run.mode == "planner":
            model, thinking = planner_model_config()
        evaluation_model = model_from_identity(run.evaluation_model)
        heartbeat = asyncio.create_task(lifecycle.heartbeat(run_id))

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
                lifecycle.refresh_run(run_id)

        try:
            await asyncio.gather(*(one(doc) for doc in pending))
        finally:
            heartbeat.cancel()
            with suppress(asyncio.CancelledError):
                await heartbeat
            lifecycle.refresh_run(run_id)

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
            lifecycle.fail(doc, str(exc))
            return
        except Exception as exc:
            logger.exception("evaluation %s of %s failed", doc.evaluation_id, doc.task_id)
            lifecycle.fail(doc, f"runtime: {exc}")
            return
        store_assets(doc.project_id, record)
        doc.input = input_from_record(
            record,
            run.question,
            reference_requested=True,
            examples_requested=run.with_examples,
        )
        doc.output = output_from_record(record)
        doc.evaluator = evaluator_from_record(record)
        doc.planner = planner_from_record(record)
        doc.status = "completed"
        doc.completed_at = now()
        doc.error = None
        doc.save()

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
            turn = chat_recorder.find_chat_turn(
                username=username, session_id=session_id, request_id=request_id
            )
            if turn is None:
                logger.warning(
                    "no admission record for chat turn %s of session %s; its evaluations "
                    "are not recorded from the reattach",
                    request_id,
                    session_id,
                )
                return None
        else:
            turn = chat_recorder.admit_chat_turn(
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

    def record_chat_evaluation(
        self,
        *,
        project_id: str,
        username: str,
        planner_model: str,
        record: EvaluationRecord,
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
        return chat_recorder.record_chat_evaluation(
            self._task_result_repo,
            project_id=project_id,
            username=username,
            planner_model=planner_model,
            record=record,
            call_key=call_key,
        )

    def attach_chat_answer(
        self, evaluation_ids: list[str], answer: str, *, project_id: str | None = None
    ) -> None:
        """Keep the planner's final answer with the evaluations it made in the turn.

        Setting the same answer again, as a reattached stream of the turn does, changes
        nothing. With `project_id`, evaluations of other projects are left alone.
        """
        chat_recorder.attach_chat_answer(evaluation_ids, answer, project_id=project_id)

    # --- reads ---------------------------------------------------------------------------

    def summarize(self, run: EvaluationRunDocument) -> EvaluationRunSummary:
        """The run with counts derived from its evaluations."""
        if self._reconcile_run(run):
            refreshed = lifecycle.find_run(run.run_id)
            if refreshed is not None:
                run = refreshed
        evaluations = EvaluationDocument.find({"run_id": run.run_id}).to_list()
        return run_summary(run, evaluations)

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
                refreshed = lifecycle.find_run(run.run_id)
                if refreshed is not None:
                    runs[index] = refreshed
        by_run: dict[str, list[EvaluationDocument]] = {run.run_id: [] for run in runs}
        for doc in EvaluationDocument.find({"run_id": {"$in": list(by_run)}}).to_list():
            by_run.setdefault(doc.run_id, []).append(doc)
        return RunsPage(
            runs=[run_summary(run, by_run[run.run_id]) for run in runs],
            has_more=has_more,
            total=total,
        )

    def get_run(self, *, project_id: str, run_id: str) -> EvaluationRunDetailResponse:
        """One run with its evaluations in entity order."""
        run = self._require_run(project_id, run_id)
        if self._reconcile_run(run):
            run = self._require_run(project_id, run_id)
        evaluations = EvaluationDocument.find({"run_id": run_id}).to_list()
        evaluations.sort(key=lambda doc: natural_key(doc.qid))
        figures = self._figures_of(project_id, [doc.task_id for doc in evaluations])
        return EvaluationRunDetailResponse(
            run=run_summary(run, evaluations),
            evaluations=[to_item(doc, figures) for doc in evaluations],
        )

    def _figures_of(self, project_id: str, task_ids: list[str]) -> TaskFigures:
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
            EvaluationDocument.find({"project_id": project_id, "task_id": task_id})
            .sort([("requested_at", SortDirection.DESCENDING)])
            .to_list()
        )
        figures = self._figures_of(project_id, [task_id])
        return [to_item(doc, figures) for doc in docs]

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
            {"project_id": project_id, "evaluation_id": evaluation_id}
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
        return to_item(doc)

    def cancel_run(self, *, project_id: str, run_id: str) -> EvaluationRunSummary:
        """Cancel unfinished evaluations and stop this worker's background task."""
        run = self._require_run(project_id, run_id)
        if run.status != "running":
            return self.summarize(run)
        completed_at = now()
        # One conditional update: an evaluation that finishes while this runs keeps its
        # result instead of being overwritten from a stale read.
        EvaluationDocument.find(
            {"run_id": run_id, "status": {"$in": ["pending", "running"]}}
        ).update_many(
            {
                "$set": {
                    "status": "cancelled",
                    "error": "cancelled by user",
                    "completed_at": completed_at,
                }
            }
        ).run()
        run.status = "cancelled"
        run.completed_at = completed_at
        run.save()
        task = self._background.get(run_id)
        if task is not None:
            # The API calls this from a worker thread; a task is cancelled on its own loop.
            task.get_loop().call_soon_threadsafe(task.cancel)
        lifecycle.refresh_run(run_id)
        return self.summarize(run)

    @contextmanager
    def reserve_relaunch(self, run_id: str) -> Generator[None]:
        """Hold ``run_id`` from its relaunch request until its task is launched.

        Enter on the event loop before handing the retry to a worker thread and call
        ``launch`` inside the block. A second relaunch of the same run, or one of a run
        that is still executing, is refused with 409 until the block exits.
        """
        active = self._background.get(run_id)
        if run_id in self._launching or (active is not None and not active.done()):
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="run is still active")
        self._launching.add(run_id)
        try:
            yield
        finally:
            self._launching.discard(run_id)

    def retry_run(self, *, project_id: str, run_id: str) -> tuple[EvaluationRunSummary, int]:
        """Reset failed, interrupted or cancelled items so the caller can relaunch the run."""
        run = self._require_run(project_id, run_id)
        active = self._background.get(run_id)
        if active is not None and not active.done():
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="run is still active")
        retried = 0
        for doc in EvaluationDocument.find({"run_id": run_id}).to_list():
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
        lifecycle.refresh_run(run_id)
        return self.summarize(run), retried

    def evaluation_asset(
        self, *, project_id: str, evaluation_id: str, sha256: str
    ) -> tuple[bytes, str]:
        """Return a snapshotted figure only when the evaluation references its hash."""
        doc = EvaluationDocument.find_one(
            {"project_id": project_id, "evaluation_id": evaluation_id}
        ).run()
        if doc is None or doc.input is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="figure not found")
        referenced = {figure.sha256 for figure in doc.input.figures}
        referenced.update(
            figure.sha256 for example in doc.input.examples for figure in example.figures
        )
        if sha256 not in referenced:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="figure not found")
        asset = load_asset(project_id, sha256)
        if asset is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="figure not found")
        return base64.b64decode(asset.base64_data), asset.mime_type

    def _reconcile_run(self, run: EvaluationRunDocument) -> bool:
        return lifecycle.reconcile_run(run, owned=run.run_id in self._background)

    def _require_run(self, project_id: str, run_id: str) -> EvaluationRunDocument:
        run = EvaluationRunDocument.find_one({"project_id": project_id, "run_id": run_id}).run()
        if not isinstance(run, EvaluationRunDocument):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail=f"evaluation run {run_id} not found"
            )
        return run
