"""Read-only Agent diagnosis of one execution, started by hand from the execution page.

It reuses the post-run triage's parts and differs from it in what it needs: any execution
that ended can be diagnosed, whether or not a calibration run launched it, for the whole
execution or for one qubit or task result. Lifecycle of one ``ExecutionTriageRecord``:

- The request first resolves the chat model the Agent turn would run: an explicit choice must
  be one of the configured ``chat_models`` (400 otherwise); without one, the first chat model
  whose credential the agent runtime has is taken (503 when it has none).
- It then resolves the evaluation model the Agent passes to ``qcal_evaluate``: an explicit
  choice must be one of the configured ``evaluation_models`` (400 otherwise); without one, the
  first evaluation model whose credential the runtime has is taken, and none leaves it unset so
  ``qcal_evaluate`` falls back to its own default instead of refusing the diagnosis.
- The request then evaluates the deterministic gate (``run_triage_gate``) over the scope's task
  results at once. Nothing flagged: the diagnosis is recorded ``skipped_clean`` and no model
  is called.
- Something flagged: the diagnosis is recorded ``pending`` holding its scope, so a second
  request for the same execution, qubit, and task result is refused (409) while it is active.
- In a background task of the same process, a chat of the requesting user is created, the
  diagnosis moves to ``running``, and one read-only Agent turn runs in it: the runtime offers
  it no QDash write tool, so it can never measure. Its report (the Triage Summary and the
  Detailed Findings) is recorded with the task results it cites (``completed``), or the reason
  it failed (``failed``). Either way the scope is released. The structured report the
  Agent submitted with ``qdash_submit_triage_report`` is recorded too; when its answer is blank,
  the summary is rendered from it.

A diagnosis whose process stopped mid-way stays active until ``TRIAGE_STALE_AFTER`` passed;
the next request or read of the execution then records it ``failed``.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from fastapi import HTTPException, status
from pydantic import ValidationError

from qdash.agent.config import (
    AgentConfig,
    ModelConfig,
    NoChatModelAvailableError,
    available_evaluation_models,
    load_agent_config,
    select_chat_model,
)
from qdash.api.schemas.execution_triage import (
    ChatModelSelection,
    ExecutionDiagnosisBundleResponse,
    ExecutionTriageListItemResponse,
    ExecutionTriageResponse,
    ExecutionTriagesResponse,
    ListExecutionTriagesResponse,
)
from qdash.api.services.agent.evaluation.models import evaluation_model_config
from qdash.api.services.agent.run_triage_chat import (
    TriageChat,
    TriageChatResult,
    create_triage_chat_session,
    run_triage_chat,
    triage_chat_result,
)
from qdash.api.services.agent.run_triage_service import (
    STOPPED_WITH_API,
    TRIAGE_STALE_AFTER,
    TriageRefusedError,
    authorized_token,
    spawn,
)
from qdash.api.services.execution_triage_report import (
    evidence_tasks,
    execution_triage_summary,
)
from qdash.api.services.run_triage_gate import GateTaskResult, evaluate_triage_gate
from qdash.api.services.run_triage_prompt import (
    ExecutionTriageSubject,
    build_execution_triage_opening,
    execution_triage_chat_message,
)
from qdash.api.services.triage_structured_report import accepted_triage_report, findings_markdown
from qdash.api.services.triage_tool_trace import bounded_tool_trace, bounded_triage_context
from qdash.common.utils.datetime import now
from qdash.datamodel.execution import ExecutionStatusModel
from qdash.datamodel.execution_triage import (
    ACTIVE_EXECUTION_TRIAGE_STATUSES,
    ExecutionTriageModel,
    ExecutionTriageUsage,
    execution_triage_scope_key,
)
from qdash.datamodel.run_triage import RunTriageStatus
from qdash.repository.execution_history import (
    ExecutionHistoryRecord,
    MongoExecutionHistoryRepository,
)
from qdash.repository.execution_triage import (
    ExecutionTriageRecord,
    MongoExecutionTriageRepository,
)
from qdash.repository.task_result_history import MongoTaskResultHistoryRepository
from qdash.repository.types import SortDirection

if TYPE_CHECKING:
    from qdash.agent.contracts import ChatThinkingLevel
    from qdash.api.services.agent.run_triage_chat import TriageChatRunner

logger = logging.getLogger("uvicorn.app")

# An execution in one of these states ran all it will run, so its results can be diagnosed.
ENDED_EXECUTION_STATUSES = frozenset(
    {
        ExecutionStatusModel.COMPLETED.value,
        ExecutionStatusModel.FAILED.value,
        ExecutionStatusModel.CANCELLED.value,
    }
)
# Diagnoses of one execution returned with it; older ones stay in the project list.
EXECUTION_TRIAGES_SHOWN = 50
CLEAN_SUMMARY = "Nothing to diagnose: no task result in scope failed or reported a warning."


@dataclass(frozen=True)
class _Started:
    """A flagged diagnosis recorded ``pending``, with what its background turn needs."""

    doc: ExecutionTriageRecord
    opening: str
    message: str
    # The requesting user's token, held in memory for the turn only; never stored.
    access_token: str
    # The planner resolved at request time; the turn runs it as given.
    model: ModelConfig
    thinking: ChatThinkingLevel | None = None
    evaluation_model: str | None = None


@dataclass
class _TurnClock:
    """When the diagnosis's Agent turn started, to record how long it ran, also on failure."""

    started: float | None = field(default=None)

    def start(self) -> None:
        self.started = time.monotonic()

    def elapsed_ms(self) -> int | None:
        if self.started is None:
            return None
        return round((time.monotonic() - self.started) * 1000)


class ExecutionTriageService:
    """Start, run, and read read-only Agent diagnoses of executions."""

    def __init__(
        self,
        *,
        repository: MongoExecutionTriageRepository | None = None,
        chat_runner: TriageChatRunner | None = None,
    ) -> None:
        self._repository = repository or MongoExecutionTriageRepository()
        self._chat_runner = chat_runner

    # -- Start ---------------------------------------------------------------------------

    async def trigger(
        self,
        *,
        project_id: str,
        execution_id: str,
        username: str,
        qid: str | None = None,
        task_id: str | None = None,
        chat_model: ChatModelSelection | None = None,
        thinking: ChatThinkingLevel | None = None,
        evaluation_model: ChatModelSelection | None = None,
        include_provenance: bool = True,
    ) -> ExecutionTriageResponse:
        """Diagnose an ended execution as ``username``; the chat turn runs in the background.

        ``include_provenance`` False has the Agent diagnose from the execution alone, without
        the chip-scoped parameter history and lineage, to compare diagnoses with and without.

        Refused with 400 while the Agent is disabled, ``chat_model`` is not a configured chat
        model, or ``evaluation_model`` is not a configured evaluation model, 503 when no chat model has its credential set in the agent runtime, 404 for an
        execution (or a qubit or task result of it) that does not exist, 403 when the user may
        not run the Agent's turn, and 409 while the execution has not ended or a diagnosis of
        the same scope is active.
        """
        config = load_agent_config()
        if not config.enabled:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="AI diagnosis needs the Agent, which is disabled on this server",
            )
        model = await resolve_chat_model(config, chat_model)
        evaluator = await resolve_evaluation_model(config, evaluation_model)
        started = await asyncio.to_thread(
            self._start,
            project_id,
            execution_id,
            username,
            qid,
            task_id,
            model,
            thinking,
            evaluator,
            include_provenance,
        )
        if isinstance(started, _Started):
            spawn(self.execute(started))
            return _response(started.doc)
        return _response(started)

    def _start(
        self,
        project_id: str,
        execution_id: str,
        username: str,
        qid: str | None,
        task_id: str | None,
        model: ModelConfig,
        thinking: ChatThinkingLevel | None,
        evaluation_model: str | None = None,
        include_provenance: bool = True,
    ) -> ExecutionTriageRecord | _Started:
        execution = _ended_execution(project_id, execution_id)
        results = gate_results(execution, qid=qid, task_id=task_id)
        if (qid is not None or task_id is not None) and not results:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Execution {execution_id} has no task result {_scope_label(qid, task_id)}",
            )
        self._repository.fail_stale(project_id, execution_id, TRIAGE_STALE_AFTER)
        gate = evaluate_triage_gate(results)
        timestamp = now()
        doc = ExecutionTriageRecord(
            evaluation_id=f"etr_{uuid4().hex}",
            project_id=project_id,
            execution_id=execution_id,
            execution_name=execution.name,
            chip_id=execution.chip_id,
            qid=qid,
            task_id=task_id,
            triggered_by=username,
            requested_at=timestamp,
            started_at=timestamp,
            flagged_count=gate.flagged_count,
            flagged_qids=gate.flagged_qids,
            flagged_task_ids=gate.flagged_task_ids,
        )
        if gate.clean:
            doc.status = RunTriageStatus.SKIPPED_CLEAN
            doc.summary = CLEAN_SUMMARY
            doc.completed_at = timestamp
            self._repository.insert(doc)
            return doc
        try:
            access_token = authorized_token(username, project_id)
        except TriageRefusedError as exc:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc

        from qdash.agent.prompts.task_chat import build_language_instruction

        opening = build_execution_triage_opening(
            execution=ExecutionTriageSubject(
                execution_id=execution_id,
                execution_name=execution.name,
                chip_id=execution.chip_id,
                status=execution.status,
                qid=qid,
                task_id=task_id,
            ),
            gate=gate,
            language_instruction=build_language_instruction(load_agent_config()),
            evaluation_model=evaluation_model,
            include_provenance=include_provenance,
        )
        doc.status = RunTriageStatus.PENDING
        # Only a queued diagnosis runs a model, so a skipped one records neither.
        doc.model = f"{model.provider}/{model.name}"
        doc.thinking = thinking
        doc.evaluation_model = evaluation_model
        doc.include_provenance = include_provenance
        doc.active_key = execution_triage_scope_key(execution_id, qid, task_id)
        if not self._repository.start(doc):
            active = self._repository.find_active(project_id, doc.active_key)
            held_by = f" ({active.evaluation_id})" if active is not None else ""
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"A diagnosis of execution {execution_id} {_scope_label(qid, task_id)} "
                    f"is already running{held_by}"
                ),
            )
        return _Started(
            doc=doc,
            opening=opening,
            message=execution_triage_chat_message(execution.name, execution_id),
            access_token=access_token,
            model=model,
            thinking=thinking,
            evaluation_model=evaluation_model,
        )

    # -- Background turn -----------------------------------------------------------------

    async def execute(self, started: _Started) -> None:
        """Run a started diagnosis to its end; every failure is recorded on it."""
        evaluation_id = started.doc.evaluation_id
        clock = _TurnClock()
        try:
            await self._execute(started, clock)
        except asyncio.CancelledError:
            await asyncio.to_thread(
                self._repository.fail, evaluation_id, STOPPED_WITH_API, clock.elapsed_ms()
            )
            raise
        except HTTPException as exc:
            logger.warning("Diagnosis %s refused: %s", evaluation_id, exc.detail)
            await asyncio.to_thread(
                self._repository.fail, evaluation_id, str(exc.detail), clock.elapsed_ms()
            )
        except Exception as exc:
            logger.exception("Diagnosis %s failed", evaluation_id)
            await asyncio.to_thread(
                self._repository.fail,
                evaluation_id,
                f"{type(exc).__name__}: {exc}",
                clock.elapsed_ms(),
            )

    async def _execute(self, started: _Started, clock: _TurnClock) -> None:
        doc = started.doc
        chat_session_id = f"triage-{doc.execution_id}-{uuid4().hex[:8]}"
        await asyncio.to_thread(
            create_triage_chat_session,
            doc.triggered_by,
            chat_session_id,
            title=f"Diagnosis: {doc.execution_name or doc.execution_id}",
            # Not a task chat (no taskName) or an investigation; the extra keys name the
            # execution and the diagnosis.
            context={
                "kind": "execution_triage",
                "executionId": doc.execution_id,
                "chipId": doc.chip_id,
                "evaluationId": doc.evaluation_id,
            },
        )
        if not await asyncio.to_thread(
            self._repository.transition,
            doc.evaluation_id,
            RunTriageStatus.PENDING,
            status=RunTriageStatus.RUNNING,
            chat_session_id=chat_session_id,
        ):
            return
        clock.start()
        outcome = await (self._chat_runner or run_triage_chat)(
            TriageChat(
                username=doc.triggered_by,
                project_id=doc.project_id,
                session_id=chat_session_id,
                chip_id=doc.chip_id,
                message=started.message,
                opening=started.opening,
                access_token=started.access_token,
                read_only=True,
                model=started.model,
                thinking=started.thinking,
            )
        )
        duration_ms = clock.elapsed_ms()
        result = triage_chat_result(outcome)
        usage = _turn_usage(doc.evaluation_id, result.usage)
        # Sanitized and bounded here, whatever runner produced it: the turn's own token and
        # any credential it echoed never reach the stored evidence.
        secrets = (started.access_token,)
        # A diagnosis is always read-only, so it can never have resolved a qubit by a retry.
        report = accepted_triage_report(
            result.triage_report,
            secrets=secrets,
            read_only=True,
            label=f"Diagnosis {doc.evaluation_id}",
        )
        findings = report.findings if report is not None else []
        # Prose the Agent wrote is kept, whatever its headings; only a blank answer is
        # rendered from the findings.
        if report is not None and result.answer.strip() == "":
            summary = execution_triage_summary(findings_markdown(report))
        else:
            summary = execution_triage_summary(result.answer)
        evidence = await asyncio.to_thread(evidence_tasks, doc, summary, findings)
        tool_trace = bounded_tool_trace(result.tool_trace, secrets)
        triage_context = bounded_triage_context(result.triage_context, secrets)
        tool_call_count: int | None = None
        # A runner that returned a bare answer recorded no trace to count.
        if isinstance(outcome, TriageChatResult):
            tool_call_count = (
                result.tool_call_count
                if result.tool_call_count is not None
                else len(result.tool_trace)
            )
        await asyncio.to_thread(
            self._repository.transition,
            doc.evaluation_id,
            RunTriageStatus.RUNNING,
            status=RunTriageStatus.COMPLETED,
            summary=summary,
            report=report.model_dump(mode="json") if report is not None else None,
            evidence_tasks=[task.model_dump() for task in evidence],
            completed_at=now(),
            duration_ms=duration_ms,
            usage=usage.model_dump() if usage is not None else None,
            triage_context=triage_context,
            tool_trace=[step.model_dump() for step in tool_trace],
            tool_call_count=tool_call_count,
            has_evidence_bundle=bool(tool_trace) or triage_context is not None,
        )

    # -- Reads ---------------------------------------------------------------------------

    def get(self, project_id: str, evaluation_id: str) -> ExecutionTriageResponse:
        """One diagnosis of the project, recorded ``failed`` first when it went stale."""
        return _response(self._current(project_id, evaluation_id))

    def bundle(self, project_id: str, evaluation_id: str) -> ExecutionDiagnosisBundleResponse:
        """One diagnosis of the project with its triage context and tool trace."""
        doc = self._current(project_id, evaluation_id)
        return ExecutionDiagnosisBundleResponse.model_validate(doc, from_attributes=True)

    def _current(self, project_id: str, evaluation_id: str) -> ExecutionTriageRecord:
        """The stored diagnosis, recorded ``failed`` first when it went stale; 404 if none."""
        doc = self._repository.find(project_id, evaluation_id)
        if (
            doc is not None
            and doc.status in ACTIVE_EXECUTION_TRIAGE_STATUSES
            and self._repository.fail_stale(project_id, doc.execution_id, TRIAGE_STALE_AFTER)
        ):
            doc = self._repository.find(project_id, evaluation_id)
        if doc is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Execution diagnosis {evaluation_id} not found",
            )
        return doc

    def for_execution(self, project_id: str, execution_id: str) -> ExecutionTriagesResponse:
        """The execution's recent diagnoses, and the newest of the whole execution."""
        if _execution(project_id, execution_id) is None:
            raise _execution_not_found(execution_id)
        self._repository.fail_stale(project_id, execution_id, TRIAGE_STALE_AFTER)
        docs = self._repository.list_for_execution(
            project_id, execution_id, limit=EXECUTION_TRIAGES_SHOWN
        )
        latest = self._repository.latest_whole(project_id, execution_id)
        return ExecutionTriagesResponse(
            execution_id=execution_id,
            latest=_response(latest) if latest is not None else None,
            evaluations=[_response(doc) for doc in docs],
        )

    def list_page(
        self,
        project_id: str,
        *,
        chip_id: str | None = None,
        execution_id: str | None = None,
        triage_status: RunTriageStatus | None = None,
        skip: int = 0,
        limit: int = 20,
    ) -> ListExecutionTriagesResponse:
        """One page of the project's diagnoses, newest first, none of them left stale."""
        self._repository.fail_stale(project_id, execution_id, TRIAGE_STALE_AFTER)
        page = self._repository.list_page(
            project_id,
            chip_id=chip_id,
            execution_id=execution_id,
            statuses=[triage_status] if triage_status is not None else None,
            skip=skip,
            limit=limit,
        )
        return ListExecutionTriagesResponse(
            evaluations=[
                ExecutionTriageListItemResponse.model_validate(doc, from_attributes=True)
                for doc in page.items
            ],
            skip=skip,
            limit=limit,
            has_more=skip + len(page.items) < page.total,
            total=page.total,
        )


async def resolve_chat_model(
    config: AgentConfig, selection: ChatModelSelection | None
) -> ModelConfig:
    """The chat model a diagnosis runs: the configured one selected, else the default.

    An explicit selection must name one of ``chat_models`` (400 otherwise) and is never
    switched. Without one, the first chat model whose credential the agent runtime has is the
    default (503 when it has none); when the runtime cannot be asked, ``chat_models[0]``.
    """
    from qdash.api.services.agent import pi_chat

    if selection is not None:
        configured = config.chat_models or [config.model]
        for model in configured:
            if (model.provider, model.name) == (selection.provider, selection.name):
                return model
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Chat model {selection.provider}/{selection.name} is not configured on this server"
            ),
        )
    available: set[tuple[str, str]] | None = None
    if config.chat_models:
        try:
            available = await pi_chat.available_chat_models()
        except Exception as exc:
            logger.warning("chat model availability unavailable: %s", exc)
    try:
        return select_chat_model(config, None, available)
    except NoChatModelAvailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc


async def resolve_evaluation_model(
    config: AgentConfig, selection: ChatModelSelection | None
) -> str | None:
    """The ``provider/name`` of the evaluation model a diagnosis passes to ``qcal_evaluate``.

    An explicit selection must name one of ``evaluation_models`` (400 otherwise) and is never
    switched. Without one, the first evaluation model whose credential the agent runtime has
    is the default; when the runtime cannot be asked, ``evaluation_models[0]``. ``None`` when
    none is configured or available: the diagnosis still runs, and ``qcal_evaluate`` falls
    back to its own default model.
    """
    if selection is not None:
        resolved = evaluation_model_config(selection.model_dump())
        return f"{resolved['provider']}/{resolved['name']}" if resolved is not None else None
    if not config.evaluation_models:
        return None
    from qdash.api.services.agent import pi_chat

    available: set[tuple[str, str]] | None = None
    try:
        available = await pi_chat.available_evaluation_models()
    except Exception as exc:
        logger.warning("evaluation model availability unavailable: %s", exc)
    usable = available_evaluation_models(config, available)
    return f"{usable[0].provider}/{usable[0].name}" if usable else None


def gate_results(
    execution: ExecutionHistoryRecord, *, qid: str | None = None, task_id: str | None = None
) -> list[GateTaskResult]:
    """The execution's task results in scope, as the gate reads them, in the order they ran."""
    query: dict[str, str] = {
        "project_id": str(execution.project_id),
        "chip_id": execution.chip_id,
        "execution_id": execution.execution_id,
    }
    if qid is not None:
        query["qid"] = qid
    if task_id is not None:
        query["task_id"] = task_id
    docs = MongoTaskResultHistoryRepository().find(
        query, sort=[("start_at", SortDirection.ASCENDING)]
    )
    return [
        GateTaskResult(
            task_id=doc.task_id,
            task_name=doc.name,
            qid=doc.qid,
            status=doc.status,
            message=doc.message,
            stack_trace=doc.stack_trace,
            warnings=doc.warnings,
            start_at=doc.start_at,
        )
        for doc in docs
    ]


def _execution(project_id: str, execution_id: str) -> ExecutionHistoryRecord | None:
    return MongoExecutionHistoryRepository().find_by_id(project_id, execution_id)


def _ended_execution(project_id: str, execution_id: str) -> ExecutionHistoryRecord:
    execution = _execution(project_id, execution_id)
    if execution is None:
        raise _execution_not_found(execution_id)
    if execution.status not in ENDED_EXECUTION_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Execution {execution_id} has not ended (it is {execution.status}), so it "
                "cannot be diagnosed yet"
            ),
        )
    return execution


def _execution_not_found(execution_id: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND, detail=f"Execution {execution_id} not found"
    )


def _scope_label(qid: str | None, task_id: str | None) -> str:
    parts = []
    if qid is not None:
        parts.append(f"for qubit {qid}")
    if task_id is not None:
        parts.append(f"for task result {task_id}")
    return " ".join(parts) or "as a whole"


def _turn_usage(evaluation_id: str, reported: dict[str, Any] | None) -> ExecutionTriageUsage | None:
    """The usage the runtime reported for a turn; one it reported malformed is left unset."""
    if reported is None:
        return None
    try:
        return ExecutionTriageUsage.model_validate(reported)
    except ValidationError:
        logger.warning("Diagnosis %s: the runtime reported malformed usage", evaluation_id)
        return None


def _response(doc: ExecutionTriageModel) -> ExecutionTriageResponse:
    return ExecutionTriageResponse.model_validate(doc, from_attributes=True)


__all__ = [
    "CLEAN_SUMMARY",
    "ENDED_EXECUTION_STATUSES",
    "ExecutionTriageService",
    "gate_results",
    "resolve_chat_model",
    "resolve_evaluation_model",
]
