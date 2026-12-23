"""Durable human interventions for paused agent sessions.

An intervention records that an agent could not continue on its own: why, what it tried
(as references to actions, executions, task results, and evaluations), and what it asks.
Recording it pauses an active session (``waiting_for_human``), which blocks every further
action, dispatch, and commit for that session until an expert answers in QDash.

The expert either stops the session or authorizes a resume. A resume never widens the
session: it reactivates the same immutable policy, budget, and expiry, and for a plan with
a checkpoint it only authorizes a runner to continue. The session stays paused until a
runner claims the resume (``claim_resume``), so QDash never reports a plan as running
when nothing runs it.

Pausing is one atomic update of the session document: it moves the session to
``waiting_for_human``, points it at the new intervention, and stores the intervention record
as a pending payload. The record is written to its collection afterwards, and any later load
of the session writes it if a crash interrupted that step (see ``agent_session_gate``). So
the pause, not the record, is the decision, and every gate that requires an active session
is closed from that update on.

Several documents change for one response (the intervention and the session). The session
update is the single atomic decision; the intervention is written before it in a
``responding`` state and settled after it, and a read settles a response that a crash left
half applied. The intervention's Forum thread is opened after it is persisted, and a failed
attempt is retried without affecting the pause (see ``agent_intervention.forum``). Each
transition is announced to plugin hooks as ``agent.intervention``, and a session that a
response ends as ``agent.session`` (see ``agent_plugin_events``).
"""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from fastapi import HTTPException, status

from qdash.api.schemas.agent_session import (
    AgentInterventionResponse,
    ClaimAgentResumeRequest,
    CreateAgentInterventionRequest,
    ListAgentInterventionsResponse,
    RecordAgentResumeOutcomeRequest,
    RespondAgentInterventionRequest,
)
from qdash.api.services.agent.agent_intervention.documents import (
    PauseUpdate,
    new_intervention_document,
    pause_update,
    request_human_document,
)
from qdash.api.services.agent.agent_intervention.plan import (
    intervention_request_hash,
    plan_binding,
)
from qdash.api.services.agent.agent_intervention.records import (
    interventions,
    push_event,
    reload_intervention,
)
from qdash.api.services.agent.agent_intervention.responses import (
    intervention_response,
    intervention_resume_blockers,
    page_path,
)
from qdash.api.services.agent.agent_intervention.settlement import (
    close_for_stopped_session,
    settle,
    status_after_response,
)
from qdash.api.services.agent.agent_intervention.validation import (
    conflict,
    invalid,
    validate_references,
)
from qdash.api.services.agent.agent_session_gate import (
    admission_refusal,
    autonomous_session_refusal,
)
from qdash.api.services.calibration_session.agent_gate import (
    ADMITTED_FILTER,
    load_agent_session,
    materialize_pending_intervention,
    to_bson,
)
from qdash.api.services.calibration_session.agent_plugin_events import (
    CLOSED_ACTION,
    OPENED_ACTION,
    RESUME_OUTCOME_ACTION,
    RESUMED_ACTION,
    emit_intervention_event,
    emit_session_event,
)
from qdash.common.utils.datetime import now
from qdash.datamodel.agent_session import (
    AgentInterventionDecision,
    AgentInterventionResponseRecord,
    AgentInterventionStatus,
    AgentModelIdentity,
    AgentResumeOutcomeRecord,
    AgentSessionLifecycleEvent,
    AgentSessionStatus,
)
from qdash.repository.agent_session import MongoAgentSessionRepository

if TYPE_CHECKING:
    from collections.abc import Callable

    from qdash.repository.agent_intervention import (
        AgentInterventionRecord,
        MongoAgentInterventionRepository,
    )
    from qdash.repository.agent_session import AgentActionRecord, AgentSessionRecord

# Pause attempts before giving up on a session whose state keeps changing.
MAX_PAUSE_ATTEMPTS = 5


class AgentInterventionService:
    """Record, answer, and resume agent interventions, and announce them to plugin hooks."""

    def __init__(
        self,
        *,
        intervention_repository: MongoAgentInterventionRepository | None = None,
        session_repository: MongoAgentSessionRepository | None = None,
    ) -> None:
        """Initialize with the repositories, by default the MongoDB ones."""
        # Every intervention module this service composes reads and writes through it.
        self._interventions = intervention_repository or interventions
        self._sessions = session_repository or MongoAgentSessionRepository()
        # An attribute, so a test can interleave a concurrent request with the validation.
        self._validate_references: Callable[
            [AgentSessionRecord, CreateAgentInterventionRequest], None
        ] = partial(validate_references, intervention_repository=self._interventions)

    # Lookups

    @staticmethod
    def _load_session(project_id: str, session_id: str) -> AgentSessionRecord:
        """Load a session, finish a half-written pause, and apply its expiry."""
        return load_agent_session(project_id, session_id)

    def _load(
        self, project_id: str, session_id: str, intervention_id: str
    ) -> AgentInterventionRecord:
        doc = self._interventions.find_in_session(project_id, session_id, intervention_id)
        if doc is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Agent intervention '{intervention_id}' not found",
            )
        return doc

    def close_for_stopped_session(self, session: AgentSessionRecord) -> list[str]:
        """Close the session's open and resume-authorized records after a stop request.

        Idempotent. A record that was being answered when the stop won is rolled back to
        ``open`` by its response and closed by the next load (``settle``). Each record this
        call closed is announced to plugin hooks.
        """
        closed = close_for_stopped_session(session, repository=self._interventions)
        stopped_by = session.stop.stopped_by if session.stop is not None else ""
        for intervention_id in closed:
            emit_intervention_event(
                reload_intervention(intervention_id, self._interventions),
                action=CLOSED_ACTION,
                actor=stopped_by,
                detail=f"{stopped_by} stopped the session." if stopped_by else "",
            )
        return closed

    @staticmethod
    def page_path(doc: AgentInterventionRecord) -> str:
        """The QDash UI path of the intervention page."""
        return page_path(doc)

    # Create

    @staticmethod
    def pause_update(
        doc: AgentInterventionRecord, *, action: AgentActionRecord | None = None
    ) -> PauseUpdate:
        """The session fields that pause it on ``doc`` and carry the records to write."""
        return pause_update(doc, action=action)

    def _find_by_key(
        self, project_id: str, session_id: str, idempotency_key: str
    ) -> AgentInterventionRecord | None:
        return self._interventions.find_by_key(project_id, session_id, idempotency_key)

    def _replay(
        self,
        existing: AgentInterventionRecord,
        session: AgentSessionRecord,
        request_hash: str,
    ) -> AgentInterventionResponse:
        if existing.request_hash != request_hash:
            raise conflict("Idempotency key was already used for a different intervention")
        return intervention_response(
            settle(existing, session, repository=self._interventions), session
        )

    def create_intervention(
        self,
        *,
        project_id: str,
        session_id: str,
        username: str,
        body: CreateAgentInterventionRequest,
    ) -> AgentInterventionResponse:
        """Pause an active session on a new intervention, or record it on an ended one.

        For an active session the pause and the record are one atomic session update (the
        record is written from it), so no action, dispatch, or commit can pass the session's
        gate once the intervention is accepted. Budgets and expiry never prevent recording:
        a session with no actions left, or one that expired, still gets the record, marked
        as not resumable. A retry with the same idempotency key returns the same record,
        including after a crash at any step.
        """
        request_hash = intervention_request_hash(body)
        # Loading the session first writes a record that a crashed request left pending.
        session = self._load_session(project_id, session_id)
        existing = self._find_by_key(project_id, session_id, body.idempotency_key)
        if existing is not None:
            return self._replay(existing, session, request_hash)
        if body.autonomous:
            autonomous_session_refusal(session, username)
        for _ in range(MAX_PAUSE_ATTEMPTS):
            # Validated against each session state the pause is attempted on, so actions
            # recorded since an earlier attempt are reconciled too.
            self._validate_references(session, body)
            if session.status == AgentSessionStatus.WAITING_FOR_HUMAN:
                raise conflict(
                    f"Agent session already waits on intervention {session.active_intervention_id}"
                )
            # A session never admitted in its calibration session records nothing: it has no
            # work to ask about, and a pause would lead to a resume.
            admission_refusal(session)
            if session.status != AgentSessionStatus.ACTIVE:
                return self._record_without_pause(
                    session=session, username=username, body=body, request_hash=request_hash
                )
            doc = new_intervention_document(
                session=session,
                username=username,
                body=body,
                request_hash=request_hash,
                pauses=True,
            )
            # The pause binds the plan (first checkpoint) or records how far it got; the
            # state version filter makes the check above and this update one decision.
            binding_update = (
                {"plan_binding": plan_binding(body.checkpoint, doc.intervention_id)}
                if body.checkpoint is not None
                else {}
            )
            paused = self._sessions.advance_state(
                project_id,
                session_id,
                expect={
                    "status": AgentSessionStatus.ACTIVE.value,
                    "state_version": session.state_version,
                    **ADMITTED_FILTER,
                },
                fields={**self.pause_update(doc), **binding_update, "updated_at": now()},
            )
            if paused:
                # The load writes the record from the pause and announces it.
                session = self._load_session(project_id, session_id)
                opened = reload_intervention(doc.intervention_id, self._interventions)
                return intervention_response(opened, session)
            # Another update won; a concurrent request with the same key may have paused it.
            session = self._load_session(project_id, session_id)
            existing = self._find_by_key(project_id, session_id, body.idempotency_key)
            if existing is not None:
                return self._replay(existing, session, request_hash)
        raise conflict("Agent session kept changing while the intervention was recorded")

    def _record_without_pause(
        self,
        *,
        session: AgentSessionRecord,
        username: str,
        body: CreateAgentInterventionRequest,
        request_hash: str,
    ) -> AgentInterventionResponse:
        """Record an intervention on a session that is no longer active; it cannot resume."""
        doc = new_intervention_document(
            session=session,
            username=username,
            body=body,
            request_hash=request_hash,
            pauses=False,
        )
        stored = self._interventions.insert_or_stored(doc)
        if stored is not doc:
            # A concurrent request with the same key recorded it first.
            return self._replay(stored, session, request_hash)
        emit_intervention_event(doc, action=OPENED_ACTION, actor=username)
        return intervention_response(doc, session)

    def build_request_human(
        self,
        *,
        session: AgentSessionRecord,
        action_id: str,
        username: str,
        diagnosis: str,
        model: AgentModelIdentity | None = None,
    ) -> AgentInterventionRecord:
        """The intervention of an authorized ``request_human`` action, not yet persisted.

        ``AgentSessionService.submit_action`` stores it in the same session update that
        pauses the session (see ``pause_update``).
        """
        return request_human_document(
            session=session,
            action_id=action_id,
            username=username,
            diagnosis=diagnosis,
            model=model,
        )

    # Read

    def list_interventions(
        self, *, project_id: str, session_id: str
    ) -> ListAgentInterventionsResponse:
        """List a session's interventions, newest first."""
        session = self._load_session(project_id, session_id)
        docs = self._interventions.list_for_session(project_id, session_id)
        items = [
            intervention_response(settle(doc, session, repository=self._interventions), session)
            for doc in docs
        ]
        return ListAgentInterventionsResponse(items=items, total=len(items))

    def get_intervention(
        self, *, project_id: str, session_id: str, intervention_id: str
    ) -> AgentInterventionResponse:
        """Get one intervention with the session state needed to answer it."""
        session = self._load_session(project_id, session_id)
        doc = settle(
            self._load(project_id, session_id, intervention_id),
            session,
            repository=self._interventions,
        )
        return intervention_response(doc, session)

    # Respond

    def respond(
        self,
        *,
        project_id: str,
        session_id: str,
        intervention_id: str,
        username: str,
        body: RespondAgentInterventionRequest,
    ) -> AgentInterventionResponse:
        """Record an expert's answer and apply it to the session."""
        session = self._load_session(project_id, session_id)
        doc = settle(
            self._load(project_id, session_id, intervention_id),
            session,
            repository=self._interventions,
        )
        if doc.response is not None and doc.response.idempotency_key == body.idempotency_key:
            expected_node = None
            if body.decision == AgentInterventionDecision.RESUME and doc.checkpoint is not None:
                expected_node = body.resume_node_id or doc.checkpoint.stopped_node_id
            if (
                doc.response.decision == body.decision
                and doc.response.guidance == body.guidance
                and doc.response.resume_node_id == expected_node
            ):
                return intervention_response(doc, session)
            raise conflict("Idempotency key was already used for a different response")
        if doc.status != AgentInterventionStatus.OPEN:
            raise conflict(f"The intervention was already answered: {doc.status.value}")
        if body.expected_state_version != session.state_version:
            raise conflict(
                "Agent session state version mismatch: "
                f"expected {body.expected_state_version}, current {session.state_version}; "
                "reload the intervention before answering"
            )

        resume_node_id: str | None = None
        if body.decision == AgentInterventionDecision.RESUME:
            if doc.checkpoint is None and body.resume_node_id is not None:
                raise invalid("This intervention has no plan checkpoint to choose a node from")
            if doc.checkpoint is not None:
                resume_node_id = body.resume_node_id or doc.checkpoint.stopped_node_id
            blockers = intervention_resume_blockers(
                doc,
                session,
                resume_node_id=resume_node_id,
                expected_status=AgentInterventionStatus.OPEN,
            )
            if blockers:
                raise conflict("Resume is not possible: " + "; ".join(blockers))

        timestamp = now()
        record = AgentInterventionResponseRecord(
            response_id=str(uuid4()),
            idempotency_key=body.idempotency_key,
            decision=body.decision,
            guidance=body.guidance,
            resume_node_id=resume_node_id,
            responded_by=username,
            responded_at=timestamp,
            expected_state_version=body.expected_state_version,
        )
        claimed = self._interventions.claim_response(
            intervention_id, to_bson(record.model_dump()), at=timestamp
        )
        if not claimed:
            raise conflict("Another response is being recorded for this intervention")

        paused_here = (
            session.status == AgentSessionStatus.WAITING_FOR_HUMAN
            and session.active_intervention_id == intervention_id
        )
        if paused_here:
            next_session: dict[str, Any] = {
                "intervention_resolution_id": record.response_id,
                "updated_at": timestamp,
            }
            if body.decision == AgentInterventionDecision.STOP:
                next_session |= {
                    "status": AgentSessionStatus.CANCELLED.value,
                    "active_intervention_id": None,
                }
            elif doc.checkpoint is None:
                next_session |= {
                    "status": AgentSessionStatus.ACTIVE.value,
                    "active_intervention_id": None,
                }
            updated = self._sessions.advance_state(
                project_id,
                session_id,
                expect={
                    "status": AgentSessionStatus.WAITING_FOR_HUMAN.value,
                    "state_version": body.expected_state_version,
                    "active_intervention_id": intervention_id,
                },
                fields=next_session,
            )
            if not updated:
                self._interventions.set_for_response(
                    intervention_id,
                    record.response_id,
                    {
                        "status": AgentInterventionStatus.OPEN.value,
                        "response": None,
                        "responding_since": None,
                        "updated_at": now(),
                    },
                )
                raise conflict(
                    "Agent session changed while the response was recorded; reload and try again"
                )
        elif body.decision == AgentInterventionDecision.RESUME:
            # Unreachable after the blocker check; kept so a resume never passes silently.
            raise conflict("Resume is not possible: the session is not paused on it")

        final_status = status_after_response(doc, body.decision)
        self._interventions.set_for_response(
            intervention_id,
            record.response_id,
            {"status": final_status.value, "responding_since": None, "updated_at": now()},
        )
        detail = {
            AgentInterventionStatus.STOPPED: (
                "Stopped the session" if paused_here else "Closed the record"
            ),
            AgentInterventionStatus.RESUMED: "Reactivated the session for the agent",
            AgentInterventionStatus.RESUME_AUTHORIZED: (
                f"Authorized a resume from node {resume_node_id}; waiting for the runner"
            ),
        }[final_status]
        push_event(
            intervention_id,
            username,
            body.decision.value,
            detail,
            repository=self._interventions,
        )
        session = self._load_session(project_id, session_id)
        answered = reload_intervention(intervention_id, self._interventions)
        announcement = {
            AgentInterventionStatus.STOPPED: (
                f"{username} stopped the session."
                if paused_here
                else f"{username} closed the record."
            ),
            AgentInterventionStatus.RESUMED: (f"{username} reactivated the session for the agent."),
            AgentInterventionStatus.RESUME_AUTHORIZED: (
                f"{username} authorized a resume; the plan continues when its runner claims it."
            ),
        }[final_status]
        emit_intervention_event(
            answered, action=body.decision.value, actor=username, detail=announcement
        )
        if paused_here and body.decision == AgentInterventionDecision.STOP:
            emit_session_event(session, AgentSessionLifecycleEvent.CANCELLED, actor=username)
        return intervention_response(answered, session)

    # Resume

    def claim_resume(
        self,
        *,
        project_id: str,
        session_id: str,
        intervention_id: str,
        username: str,
        body: ClaimAgentResumeRequest,
    ) -> AgentInterventionResponse:
        """Reactivate the session for exactly one runner, after an authorized resume."""
        session = self._load_session(project_id, session_id)
        doc = settle(
            self._load(project_id, session_id, intervention_id),
            session,
            repository=self._interventions,
        )
        if doc.status == AgentInterventionStatus.RESUMED:
            if doc.resume_claim_key == body.claim_key:
                return intervention_response(doc, session)
            raise conflict("Another runner already resumed this intervention")
        if doc.checkpoint is None or doc.response is None:
            raise conflict("This intervention has no plan for a runner to resume")
        blockers = intervention_resume_blockers(
            doc,
            session,
            resume_node_id=doc.response.resume_node_id,
            expected_status=AgentInterventionStatus.RESUME_AUTHORIZED,
        )
        if session.intervention_resolution_id != doc.response.response_id:
            blockers.append("The session was changed by another response")
        if blockers:
            raise conflict("Resume is not possible: " + "; ".join(blockers))

        timestamp = now()
        updated = self._sessions.advance_state(
            project_id,
            session_id,
            expect={
                "status": AgentSessionStatus.WAITING_FOR_HUMAN.value,
                "active_intervention_id": intervention_id,
                "intervention_resolution_id": doc.response.response_id,
                **ADMITTED_FILTER,
            },
            fields={
                "status": AgentSessionStatus.ACTIVE.value,
                "active_intervention_id": None,
                "resume_claim_key": body.claim_key,
                "updated_at": timestamp,
            },
        )
        if not updated:
            raise conflict("Agent session changed while the resume was claimed")
        self._interventions.set_from_status(
            intervention_id,
            "resume_authorized",
            {
                "status": AgentInterventionStatus.RESUMED.value,
                "resume_claim_key": body.claim_key,
                "resumed_by": username,
                "resumed_at": timestamp,
                "updated_at": timestamp,
            },
        )
        detail = f"A runner resumed the plan from node {doc.response.resume_node_id}"
        push_event(intervention_id, username, "resumed", detail, repository=self._interventions)
        session = self._load_session(project_id, session_id)
        resumed = reload_intervention(intervention_id, self._interventions)
        emit_intervention_event(resumed, action=RESUMED_ACTION, actor=username, detail=detail)
        return intervention_response(resumed, session)

    def record_resume_outcome(
        self,
        *,
        project_id: str,
        session_id: str,
        intervention_id: str,
        username: str,
        body: RecordAgentResumeOutcomeRequest,
    ) -> AgentInterventionResponse:
        """Record how the resumed run ended, once, for the runner that claimed it."""
        session = self._load_session(project_id, session_id)
        doc = settle(
            self._load(project_id, session_id, intervention_id),
            session,
            repository=self._interventions,
        )
        if doc.status != AgentInterventionStatus.RESUMED:
            raise conflict(f"The intervention was not resumed: {doc.status.value}")
        if doc.resume_claim_key != body.claim_key:
            raise conflict("Only the runner that claimed the resume can record its outcome")
        if doc.resume_outcome is not None:
            same = (
                doc.resume_outcome.transition == body.transition
                and doc.resume_outcome.reason == body.reason
                and doc.resume_outcome.follow_up_intervention_id == body.follow_up_intervention_id
            )
            if same:
                return intervention_response(doc, session)
            raise conflict("The resume outcome was already recorded")
        if body.follow_up_intervention_id is not None:
            follow_up = self._interventions.find_in_session(
                project_id,
                session_id,
                body.follow_up_intervention_id,
                previous_intervention_id=intervention_id,
            )
            if follow_up is None:
                raise invalid("The follow-up intervention does not continue this one")
        outcome = AgentResumeOutcomeRecord(
            transition=body.transition,
            reason=body.reason,
            follow_up_intervention_id=body.follow_up_intervention_id,
            recorded_by=username,
            recorded_at=now(),
        )
        self._interventions.record_resume_outcome(
            intervention_id, to_bson(outcome.model_dump()), at=now()
        )
        push_event(
            intervention_id,
            username,
            "resume_outcome",
            f"{body.transition}: {body.reason}",
            repository=self._interventions,
        )
        recorded = reload_intervention(intervention_id, self._interventions)
        emit_intervention_event(
            recorded,
            action=RESUME_OUTCOME_ACTION,
            actor=username,
            detail=f"The resumed plan ended: {body.transition}.",
        )
        return intervention_response(recorded, session)

    # Recovery

    def materialize_pending_pauses(self, *, limit: int = 20) -> None:
        """Write the intervention records of pauses whose request crashed before writing them."""
        pending = self._sessions.list_with_pending_intervention(limit=limit)
        for session in pending:
            materialize_pending_intervention(session, intervention_repository=self._interventions)
