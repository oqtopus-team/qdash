"""Run a post-run Agent triage once, after the run's flow run ends.

Lifecycle of ``RunDocument.triage``:

- ``pending``: recorded with the run at launch (or by a manual trigger). The lifecycle sweep
  reads Prefect for every dispatched run whose triage is pending.
- A flow run that ended ``cancelled`` or ``crashed`` was stopped, not finished: its triage
  moves ``pending`` -> ``skipped_clean`` and calls nothing.
- A flow run that ended ``completed`` or ``failed`` is claimed with one conditional update,
  ``pending`` -> ``evaluating_gate``, so exactly one API process runs it however many sweep.
- The claimed triage evaluates the deterministic gate (``run_triage_gate``). Nothing flagged:
  ``skipped_clean`` with no model call.
- Something flagged: the user the triage runs as is read at that moment, for their access
  token (held in memory, never stored on the run or put in a prompt) and to check that they
  may still edit the project. ``auto_recover`` with recoverable qubits opens a bounded agent
  session scoped to those qubits and tasks; ``triage_only`` opens none, so it can never
  measure. A chat session of that user then runs one Agent turn, persisted like any chat, and
  the turn's final summary is recorded (``completed``), or the reason it failed (``failed``).
  The structured report the Agent submitted with ``qdash_submit_triage_report`` is recorded
  with it; when its answer is blank, the summary is rendered from it.

The turn runs in a background task of the process that claimed it; the sweep never waits for
it. A triage whose process stopped mid-way stays ``evaluating_gate`` or ``running`` until
``TRIAGE_STALE_AFTER`` has passed, when the sweep records it ``failed``.
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial
from typing import TYPE_CHECKING, Any, cast
from uuid import uuid4

from fastapi import HTTPException, status
from pymongo import ReturnDocument

from qdash.agent.config import load_agent_config
from qdash.api.services import calibration_session_lifecycle as lifecycle
from qdash.api.services.calibration_session_service import execution_scope_of_run
from qdash.api.services.run_ledger import dispatch_status
from qdash.api.services.run_triage_chat import (
    TriageChat,
    TriageChatRunner,
    create_chat_session,
    run_triage_chat,
    triage_chat_result,
)
from qdash.api.services.run_triage_gate import (
    GateTaskResult,
    TriageGateResult,
    evaluate_triage_gate,
)
from qdash.api.services.run_triage_prompt import build_triage_opening, triage_chat_message
from qdash.api.services.triage_structured_report import accepted_triage_report, findings_markdown
from qdash.common.utils.datetime import now
from qdash.datamodel.run import RunDispatchStatus, RunFlowEndState
from qdash.datamodel.run_triage import (
    SETTLED_TRIAGE_STATUSES,
    RunTriageConfig,
    RunTriageMode,
    RunTriageState,
    RunTriageStatus,
)
from qdash.dbmodel.execution_history import ExecutionHistoryDocument
from qdash.dbmodel.odm import SortDirection
from qdash.dbmodel.run import RunDocument
from qdash.dbmodel.task_result_history import TaskResultHistoryDocument

if TYPE_CHECKING:
    import threading
    from collections.abc import Awaitable, Callable, Mapping, Sequence

    from qdash.api.services.agent_session import AgentSessionService

logger = logging.getLogger("uvicorn.app")

# Runs one sweep reads Prefect for; the rest wait for the next sweep.
TRIAGE_SWEEP_BATCH = 200
# A triage still claimed after this belongs to a process that stopped.
TRIAGE_STALE_AFTER = timedelta(hours=6)
SUMMARY_LIMIT = 8_000
TRIAGE_SKILL_NAME = "qdash-run-triage"
STOPPED_WITH_API = "The triage was stopped with the API"
_SKIPPED_ENDS = frozenset({RunFlowEndState.CANCELLED, RunFlowEndState.CRASHED})
_SUMMARY_HEADING = re.compile(r"^#{1,6}\s*triage summary\b", re.IGNORECASE | re.MULTILINE)
_ACTIVE = (RunTriageStatus.EVALUATING_GATE.value, RunTriageStatus.RUNNING.value)


class TriageRefusedError(Exception):
    """The triage cannot run as its user (gone, disabled, or no longer an editor)."""


# Background triage tasks of this process, kept so they are not garbage collected.
_RUNNING: set[asyncio.Task[None]] = set()


class RunTriageService:
    """Claim, gate, and run post-run triages; the sweep and the manual trigger share it."""

    def __init__(
        self,
        *,
        chat_runner: TriageChatRunner | None = None,
        agent_sessions: Callable[[], AgentSessionService] | None = None,
        read_flow_states: Callable[[Sequence[str]], Mapping[str, str | None]] | None = None,
        sweep_batch: int = TRIAGE_SWEEP_BATCH,
    ) -> None:
        self._chat_runner = chat_runner
        self._sweep_batch = sweep_batch
        self._agent_sessions = agent_sessions
        self._read_flow_states = read_flow_states
        # Where the next sweep resumes reading pending runs: (requested_at, run_id) of the
        # last run the previous sweep read, or None to start from the oldest.
        self._cursor: tuple[datetime, str] | None = None

    # -- Claims --------------------------------------------------------------------------

    @staticmethod
    def claim(run_id: str) -> RunDocument | None:
        """Take a pending triage for this process: ``pending`` -> ``evaluating_gate``.

        One conditional update, so of any number of processes exactly one gets the run. The
        claim names its attempt (``attempt_id``); every later write of the attempt requires
        it, so an attempt overtaken by a newer one changes nothing.

        The returned run is the document the conditional update wrote, never a later read,
        so a slow claim cannot adopt a newer attempt's ``attempt_id``.
        """
        timestamp = now()
        attempt_id = new_attempt_id()
        claimed = RunDocument.get_collection().find_one_and_update(
            {"run_id": run_id, "triage.status": RunTriageStatus.PENDING.value},
            {
                "$set": {
                    "triage.status": RunTriageStatus.EVALUATING_GATE.value,
                    "triage.attempt_id": attempt_id,
                    "triage.started_at": timestamp,
                    "triage.error": None,
                }
            },
            return_document=ReturnDocument.AFTER,
        )
        return _claimed_run(claimed, attempt_id)

    @staticmethod
    def skip_unfinished(run_id: str, end: RunFlowEndState) -> bool:
        """Close a pending triage of a cancelled or crashed run without evaluating it."""
        timestamp = now()
        result = RunDocument.get_collection().update_one(
            {"run_id": run_id, "triage.status": RunTriageStatus.PENDING.value},
            {
                "$set": {
                    "triage.status": RunTriageStatus.SKIPPED_CLEAN.value,
                    "triage.summary": _skipped_summary(end),
                    "triage.started_at": timestamp,
                    "triage.completed_at": timestamp,
                }
            },
        )
        return int(result.modified_count) == 1

    # -- Gate ----------------------------------------------------------------------------

    @staticmethod
    def gate_results(run: RunDocument) -> list[GateTaskResult]:
        """Every task result of the run's step executions, as the gate reads them."""
        executions = ExecutionHistoryDocument.find(execution_scope_of_run(run)).run()
        execution_ids = [execution.execution_id for execution in executions]
        if not execution_ids:
            return []
        docs = (
            TaskResultHistoryDocument.find(
                {
                    "project_id": run.project_id,
                    "chip_id": run.chip_id,
                    "execution_id": {"$in": execution_ids},
                }
            )
            .sort([("start_at", SortDirection.ASCENDING)])
            .run()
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
                execution_id=doc.execution_id,
            )
            for doc in docs
        ]

    def evaluate(self, run: RunDocument) -> TriageGateResult:
        return evaluate_triage_gate(self.gate_results(run))

    # -- Execution -----------------------------------------------------------------------

    async def execute(self, run: RunDocument, end: RunFlowEndState | None = None) -> None:
        """Run a claimed triage attempt to its end; every failure is recorded on the run.

        Every write names the attempt, so once a newer attempt claimed the run (after this
        one went stale), nothing this one still does is recorded.
        """
        if run.triage is None or run.triage.attempt_id is None:
            return
        attempt = _Attempt(run.run_id, run.triage.attempt_id)
        try:
            await self._execute(run, attempt, end)
        except asyncio.CancelledError:
            await asyncio.to_thread(attempt.fail, STOPPED_WITH_API)
            raise
        except (TriageRefusedError, HTTPException) as exc:
            detail = exc.detail if isinstance(exc, HTTPException) else str(exc)
            logger.warning("Triage of run %s refused: %s", run.run_id, detail)
            await asyncio.to_thread(attempt.fail, str(detail))
        except Exception as exc:
            logger.exception("Triage of run %s failed", run.run_id)
            await asyncio.to_thread(attempt.fail, f"{type(exc).__name__}: {exc}")

    async def _execute(
        self, run: RunDocument, attempt: _Attempt, end: RunFlowEndState | None
    ) -> None:
        if run.triage is None:
            return
        config = run.triage.config
        if end in _SKIPPED_ENDS:
            # A stopped run is not triaged, whichever path claimed it.
            await asyncio.to_thread(
                attempt.transition,
                RunTriageStatus.EVALUATING_GATE,
                status=RunTriageStatus.SKIPPED_CLEAN,
                summary=_skipped_summary(end),
                completed_at=now(),
            )
            return
        gate = await asyncio.to_thread(self.evaluate, run)
        if gate.clean:
            await asyncio.to_thread(
                attempt.transition,
                RunTriageStatus.EVALUATING_GATE,
                status=RunTriageStatus.SKIPPED_CLEAN,
                flagged_count=0,
                flagged_qids=[],
                flagged_task_ids=[],
                completed_at=now(),
            )
            return
        if not await asyncio.to_thread(
            attempt.transition,
            RunTriageStatus.EVALUATING_GATE,
            flagged_count=gate.flagged_count,
            flagged_qids=gate.flagged_qids,
            flagged_task_ids=gate.flagged_task_ids,
        ):
            # A newer attempt holds the run: provision nothing for this one.
            return
        username = run.triage.triggered_by or run.requested_by
        access_token = await asyncio.to_thread(authorized_token, username, run.project_id)
        agent_config = load_agent_config()
        if not agent_config.enabled:
            raise TriageRefusedError("The Agent is disabled on this server")

        agent_session_id: str | None = None
        if config.mode == RunTriageMode.AUTO_RECOVER and gate.recoverable_qids:
            agent_session_id = await self._open_agent_session_safely(run, gate, config, username)
            # Recorded before anything else, so a recovery session is never left untracked.
            if not await asyncio.to_thread(
                attempt.transition,
                RunTriageStatus.EVALUATING_GATE,
                agent_session_id=agent_session_id,
            ):
                await self._close_agent_session(run, agent_session_id, username)
                return
        chat_session_id = f"triage-{run.run_id}-{uuid4().hex[:8]}"
        try:
            await asyncio.to_thread(create_chat_session, username, chat_session_id, run)
        except BaseException:
            if agent_session_id is not None:
                await self._close_agent_session(run, agent_session_id, username)
            raise
        from qdash.agent.prompts.task_chat import build_language_instruction

        shown = run if end is None else run.model_copy(update={"flow_end_state": end})
        opening = build_triage_opening(
            run=cast("RunDocument", shown),
            gate=gate,
            config=config,
            agent_session_id=agent_session_id,
            language_instruction=build_language_instruction(agent_config),
        )
        if not await asyncio.to_thread(
            attempt.transition,
            RunTriageStatus.EVALUATING_GATE,
            status=RunTriageStatus.RUNNING,
            chat_session_id=chat_session_id,
            agent_session_id=agent_session_id,
        ):
            if agent_session_id is not None:
                await self._close_agent_session(run, agent_session_id, username)
            return
        # Without a recovery session the turn needs, and gets, no write tool.
        read_only = agent_session_id is None
        outcome = await (self._chat_runner or run_triage_chat)(
            TriageChat(
                username=username,
                project_id=run.project_id,
                session_id=chat_session_id,
                chip_id=run.chip_id,
                message=triage_chat_message(run),
                opening=opening,
                access_token=access_token,
                read_only=read_only,
            )
        )
        result = triage_chat_result(outcome)
        report = accepted_triage_report(
            result.triage_report,
            secrets=(access_token,),
            read_only=read_only,
            label=f"Triage of run {run.run_id}",
        )
        # Prose the Agent wrote is kept, whatever its headings; only a blank answer is
        # rendered from the findings.
        if report is not None and result.answer.strip() == "":
            summary = triage_summary(findings_markdown(report))
        else:
            summary = triage_summary(result.answer)
        await asyncio.to_thread(
            attempt.transition,
            RunTriageStatus.RUNNING,
            status=RunTriageStatus.COMPLETED,
            summary=summary,
            report=report.model_dump(mode="json") if report is not None else None,
            completed_at=now(),
        )

    def _open_agent_session(
        self,
        run: RunDocument,
        gate: TriageGateResult,
        config: RunTriageConfig,
        username: str,
    ) -> str:
        """A bounded agent session for the recoverable qubits of an ``auto_recover`` triage.

        Approved ``auto`` by the triage's own user, because the recovery runs unattended once
        the run ended: each step is still checked against the session's qubits, tasks, action
        budget, and ``max_rounds_per_qubit`` (one cap per qubit across all its tasks), and
        committing a result to the calibration stays reviewed.
        """
        from qdash.api.schemas.agent_session import CreateAgentSessionRequest
        from qdash.datamodel.agent_session import (
            AgentActionType,
            AgentAutonomy,
            AgentSessionPolicy,
        )

        qids = gate.recoverable_qids
        policy = AgentSessionPolicy(
            qids=qids,
            allowed_tasks=gate.recoverable_task_names,
            allowed_actions=[
                AgentActionType.RUN_TASK,
                AgentActionType.REQUEST_HUMAN,
                AgentActionType.COMPLETE_SESSION,
            ],
            allowed_tasks_by_qubit=gate.recoverable_tasks_by_qid,
            max_actions=retry_budget(config, len(qids)),
            max_rounds_per_target=config.max_retries_per_qubit,
            max_rounds_per_qubit=config.max_retries_per_qubit,
            autonomy=AgentAutonomy.AUTO,
        )
        body = CreateAgentSessionRequest(
            chip_id=run.chip_id,
            policy=policy,
            skill_name=TRIAGE_SKILL_NAME,
            calibration_session_id=_joinable_session(run, username),
        )
        created = self._agent_session_service().create_session(
            project_id=run.project_id, username=username, body=body
        )
        return created.session_id

    async def _open_agent_session_safely(
        self,
        run: RunDocument,
        gate: TriageGateResult,
        config: RunTriageConfig,
        username: str,
    ) -> str:
        """Open the recovery session in a thread, never leaving it active if cancelled.

        A cancellation while the session is being created still waits for the creation to
        land, and stops the session it created before the cancellation goes on.
        """
        pending = asyncio.ensure_future(
            asyncio.to_thread(self._open_agent_session, run, gate, config, username)
        )
        try:
            return await asyncio.shield(pending)
        except asyncio.CancelledError:
            opened: str | None = None
            try:
                opened = await pending
            except Exception:
                logger.warning(
                    "Opening the recovery session of run %s failed while cancelled",
                    run.run_id,
                    exc_info=True,
                )
            if opened is not None:
                await self._close_agent_session(run, opened, username)
            raise

    async def _close_agent_session(
        self, run: RunDocument, agent_session_id: str, username: str
    ) -> None:
        """Stop a recovery session this attempt opened but will not use.

        Shielded, so a cancellation of the attempt still ends the session it opened.
        """
        from qdash.api.schemas.agent_session import StopAgentSessionRequest

        def stop() -> None:
            self._agent_session_service().stop_session(
                project_id=run.project_id,
                session_id=agent_session_id,
                username=username,
                body=StopAgentSessionRequest(
                    idempotency_key=f"run-triage-abandoned-{agent_session_id}",
                    reason=(
                        f"Post-run triage of run {run.run_id} did not start its recovery; "
                        "the session was stopped unused"
                    ),
                ),
            )

        try:
            await asyncio.shield(asyncio.to_thread(stop))
        except Exception:
            logger.exception(
                "Could not stop the unused recovery session %s of run %s",
                agent_session_id,
                run.run_id,
            )

    def _agent_session_service(self) -> AgentSessionService:
        if self._agent_sessions is not None:
            return self._agent_sessions()
        from qdash.api.dependencies import get_agent_session_service

        return get_agent_session_service()

    # -- Lifecycle -----------------------------------------------------------------------

    def ready_runs(self, *, limit: int | None = None) -> list[tuple[str, RunFlowEndState]]:
        """Runs whose triage is pending and whose flow run Prefect reports ended now.

        Reads at most ``limit`` pending runs, oldest first, from where the previous call of
        this service stopped, and wraps around to the oldest once it reaches the newest. So
        many long-running older runs never keep a run that ended later from being reached.
        """
        limit = limit or self._sweep_batch
        query: dict[str, Any] = {
            "triage.status": RunTriageStatus.PENDING.value,
            "status": RunDispatchStatus.DISPATCHED.value,
            "flow_run_id": {"$nin": [None, ""]},
        }
        if self._cursor is not None:
            requested_at, run_id = self._cursor
            query["$or"] = [
                {"requested_at": {"$gt": requested_at}},
                {"requested_at": requested_at, "run_id": {"$gt": run_id}},
            ]
        runs = (
            RunDocument.find(query)
            .sort([("requested_at", SortDirection.ASCENDING), ("run_id", SortDirection.ASCENDING)])
            .limit(limit)
            .run()
        )
        # A short page reached the newest pending run: the next call starts over.
        self._cursor = (runs[-1].requested_at, runs[-1].run_id) if len(runs) == limit else None
        bound = [run for run in runs if dispatch_status(run) == RunDispatchStatus.DISPATCHED]
        if not bound:
            return []
        read = self._read_flow_states or lifecycle.read_prefect_flow_states
        try:
            states = read([str(run.flow_run_id) for run in bound])
        except Exception:
            logger.warning("Reading flow run states for pending triages failed", exc_info=True)
            return []
        ready: list[tuple[str, RunFlowEndState]] = []
        for run in bound:
            state = str(states.get(str(run.flow_run_id)) or "").upper()
            end = lifecycle.TERMINAL_PREFECT_STATES.get(state)
            if end is not None:
                ready.append((run.run_id, end))
        return ready

    async def sweep(self, *, stop: threading.Event | None = None) -> int:
        """Start the triage of every run whose flow run ended; how many were started.

        Each started triage runs in its own background task: the sweep never waits for a
        turn of the Agent.
        """
        await asyncio.to_thread(fail_stale_triages)
        ready = await asyncio.to_thread(self.ready_runs)
        started = 0
        for run_id, end in ready:
            if stop is not None and stop.is_set():
                break
            if end in _SKIPPED_ENDS:
                await asyncio.to_thread(self.skip_unfinished, run_id, end)
                continue
            claimed = await self._claim_and_spawn(partial(self.claim, run_id), end)
            if claimed is not None:
                started += 1
        return started

    async def _claim_and_spawn(
        self, claim: Callable[[], RunDocument | None], end: RunFlowEndState
    ) -> RunDocument | None:
        """Claim a triage in a thread and start it, never leaving a claim unrun.

        A cancellation while the claim runs still waits for the claim to land; a claim that
        did is recorded ``failed`` for its exact attempt before the cancellation goes on.
        Nothing awaits between the claim and ``spawn``, so a landed claim always runs.
        """
        pending = asyncio.ensure_future(asyncio.to_thread(claim))
        try:
            claimed = await asyncio.shield(pending)
        except asyncio.CancelledError:
            await _settle_cancelled_claim(pending)
            raise
        if claimed is not None:
            spawn(self.execute(claimed, end))
        return claimed

    # -- Manual trigger ------------------------------------------------------------------

    async def trigger(
        self,
        *,
        project_id: str,
        calibration_session_id: str,
        run_id: str,
        username: str,
        config: RunTriageConfig,
    ) -> RunTriageState:
        """Triage a run of a session that already ended, as ``username``, in the background.

        Refused (400) when the Agent is disabled or the config is not enabled, 404 for a run
        not in the session, and 409 while its flow run has not ended, while the triage it was
        launched with is still pending, or while a triage of it runs.
        A run triaged before is triaged again, replacing the earlier record. A run whose
        flow run was cancelled or crashed is refused (409), as the sweep skips it.
        """
        if not config.enabled:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="triage.enabled is false, so there is nothing to start",
            )
        if not load_agent_config().enabled:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Post-run Agent triage needs the Agent, which is disabled on this server",
            )
        run = await asyncio.to_thread(_session_run, project_id, calibration_session_id, run_id)
        from qdash.api.services.calibration_run_state import observe_run_flow

        observation = await asyncio.to_thread(observe_run_flow, run)
        if observation.end_state is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Run {run_id} has not ended, so it cannot be triaged yet: "
                f"{observation.reason}",
            )
        if observation.end_state in _SKIPPED_ENDS:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Run {run_id} ended {observation.end_state.value}: a stopped run is not "
                    "triaged. Run it again to triage its results."
                ),
            )
        claimed = await self._claim_and_spawn(
            partial(_claim_manual, run_id, config, username), observation.end_state
        )
        if claimed is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=await asyncio.to_thread(_busy_detail, run_id),
            )
        return cast("RunTriageState", claimed.triage)


def spawn(coroutine: Awaitable[None]) -> asyncio.Task[None]:
    """Run a triage in the background of this process, keeping a reference to it."""
    task = asyncio.ensure_future(coroutine)
    _RUNNING.add(task)
    task.add_done_callback(_RUNNING.discard)
    return task


def retry_budget(config: RunTriageConfig, recoverable: int) -> int:
    """Actions a bounded recovery may take: per qubit, and never more than the total."""
    return max(1, min(config.max_total_retries, recoverable * config.max_retries_per_qubit))


def triage_summary(answer: str) -> str:
    """The answer's Triage Summary section when it has one, else the answer, clipped."""
    match = _SUMMARY_HEADING.search(answer)
    summary = (answer[match.start() :] if match else answer).strip()
    if len(summary) > SUMMARY_LIMIT:
        summary = summary[:SUMMARY_LIMIT].rstrip() + "\n\n[... clipped]"
    return summary


def authorized_token(username: str, project_id: str) -> str:
    """The access token of the user a triage runs as, after checking they may still edit.

    Read when the triage runs, never stored: a run may end hours after its user's browser
    closed, and the user may since have lost access.
    """
    from qdash.api.lib.project import get_project_context_editor
    from qdash.api.schemas.auth import User
    from qdash.dbmodel.user import UserDocument

    user = UserDocument.find_one({"username": username}).run()
    if user is None or user.disabled:
        raise TriageRefusedError(f"User {username} no longer exists or is disabled")
    if not user.access_token:
        raise TriageRefusedError(f"User {username} has no access token")
    try:
        get_project_context_editor(
            User(
                user_id=user.user_id,
                username=user.username,
                disabled=user.disabled,
                default_project_id=user.default_project_id,
                system_role=user.system_role,
            ),
            project_id,
        )
    except HTTPException as exc:
        raise TriageRefusedError(
            f"User {username} may no longer edit project {project_id}: {exc.detail}"
        ) from exc
    return user.access_token


def fail_stale_triages() -> int:
    """Record ``failed`` for triages claimed longer than ``TRIAGE_STALE_AFTER`` ago."""
    timestamp = now()
    result = RunDocument.get_collection().update_many(
        {
            "triage.status": {"$in": list(_ACTIVE)},
            "triage.started_at": {"$lt": timestamp - TRIAGE_STALE_AFTER},
        },
        {
            "$set": {
                "triage.status": RunTriageStatus.FAILED.value,
                "triage.error": "The triage did not finish; the API process running it stopped",
                "triage.completed_at": timestamp,
            }
        },
    )
    return int(result.modified_count)


def _load(run_id: str) -> RunDocument | None:
    return RunDocument.find_one({"run_id": run_id}).run()


def _claimed_run(raw: Mapping[str, Any] | None, attempt_id: str) -> RunDocument | None:
    """The run exactly as a claim wrote it, or None when the claim matched nothing."""
    if raw is None:
        return None
    run = cast("RunDocument", RunDocument.model_validate(raw))
    if run.triage is None or run.triage.attempt_id != attempt_id:
        # Unreachable for a conditional update that returns its own write; never adopt another.
        return None
    return run


def _busy_detail(run_id: str) -> str:
    """Why a hand-started triage could not claim the run."""
    run = _load(run_id)
    if run is not None and run.triage is not None and run.triage.status == RunTriageStatus.PENDING:
        return (
            f"Run {run_id} was launched with a triage that is still pending; it starts on "
            "its own once QDash sees the run's flow run ended"
        )
    return f"A triage of run {run_id} is already running"


async def _settle_cancelled_claim(pending: asyncio.Future[RunDocument | None]) -> None:
    """Fail the exact attempt a claim cancelled in flight still wrote, if it wrote one."""
    try:
        claimed = await pending
    except Exception:
        logger.warning("A triage claim cancelled in flight failed", exc_info=True)
        return
    if claimed is None or claimed.triage is None or claimed.triage.attempt_id is None:
        return
    attempt = _Attempt(claimed.run_id, claimed.triage.attempt_id)
    await asyncio.to_thread(attempt.fail, STOPPED_WITH_API)


def _session_run(project_id: str, calibration_session_id: str, run_id: str) -> RunDocument:
    run = RunDocument.find_one(
        {
            "project_id": project_id,
            "calibration_session_id": calibration_session_id,
            "run_id": run_id,
        }
    ).run()
    if run is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Run '{run_id}' not found in calibration session '{calibration_session_id}'",
        )
    return run


def _claim_manual(run_id: str, config: RunTriageConfig, username: str) -> RunDocument | None:
    """Record a hand-started triage already claimed, unless one of the run is active."""
    timestamp = now()
    state = RunTriageState(
        config=config,
        status=RunTriageStatus.EVALUATING_GATE,
        attempt_id=new_attempt_id(),
        triggered_by=username,
    )
    # Stored as a date, not JSON text, so the stale check compares it.
    stored = {**state.model_dump(mode="json"), "started_at": timestamp}
    claimed = RunDocument.get_collection().find_one_and_update(
        {
            "run_id": run_id,
            "$or": [
                {"triage": None},
                {"triage.status": {"$in": [value.value for value in SETTLED_TRIAGE_STATUSES]}},
            ],
        },
        {"$set": {"triage": stored}},
        return_document=ReturnDocument.AFTER,
    )
    return _claimed_run(claimed, cast("str", state.attempt_id))


def new_attempt_id() -> str:
    """A fresh ID for one claim of a run's triage."""
    return uuid4().hex


def _skipped_summary(end: RunFlowEndState) -> str:
    return f"Not triaged: the flow run ended {end.value}."


@dataclass(frozen=True)
class _Attempt:
    """One claim of a run's triage; its writes land only while it still holds the run."""

    run_id: str
    attempt_id: str

    def _held(self, statuses: Sequence[str]) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "triage.attempt_id": self.attempt_id,
            "triage.status": {"$in": list(statuses)},
        }

    def transition(self, expected: RunTriageStatus, **fields: Any) -> bool:
        """Write triage fields only while this attempt holds the run in ``expected``."""
        values = {
            f"triage.{name}": value.value if isinstance(value, RunTriageStatus) else value
            for name, value in fields.items()
        }
        result = RunDocument.get_collection().update_one(
            self._held([expected.value]), {"$set": values}
        )
        return int(result.matched_count) == 1

    def fail(self, error: str) -> None:
        RunDocument.get_collection().update_one(
            self._held(_ACTIVE),
            {
                "$set": {
                    "triage.status": RunTriageStatus.FAILED.value,
                    "triage.error": error[:2_000],
                    "triage.completed_at": now(),
                }
            },
        )


def _joinable_session(run: RunDocument, username: str) -> str | None:
    """The run's calibration session when the agent session may join it, else None.

    An automatic session usually closes once its run ended; the agent session then gets an
    automatic session of its own.
    """
    if run.calibration_session_id is None:
        return None
    from qdash.datamodel.calibration_session import CalibrationSessionStatus
    from qdash.dbmodel.calibration_session import CalibrationSessionDocument

    session = CalibrationSessionDocument.find_one(
        {"project_id": run.project_id, "calibration_session_id": run.calibration_session_id}
    ).run()
    if (
        session is None
        or session.status != CalibrationSessionStatus.OPEN
        or session.created_by != username
        or session.chip_id != run.chip_id
    ):
        return None
    return run.calibration_session_id


__all__ = [
    "TRIAGE_STALE_AFTER",
    "RunTriageService",
    "TriageChat",
    "TriageRefusedError",
    "authorized_token",
    "fail_stale_triages",
    "retry_budget",
    "run_triage_chat",
    "spawn",
    "triage_summary",
]
