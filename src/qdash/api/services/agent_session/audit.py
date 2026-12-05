"""Chronological experiment audit of one agent session, built from QDash's own records.

The timeline is read, not stored: every event comes from an authoritative record that already
exists (the session, its actions, executions, task results, evaluations, candidate commits,
backend applies, and interventions). The only records this module writes are agent decisions
(``AgentDecisionDocument``): the agent's concise reading of a result and the step it chose,
with a frozen snapshot of what QDash's records said about the cited evidence at that moment.
Decisions are append-only; a correction is a new decision that supersedes an earlier one.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from fastapi import HTTPException, status

from qdash.api.schemas.agent_session import (
    AgentAuditEvent,
    AgentAuditSessionHeader,
    AgentDecisionResponse,
    AgentSessionAuditResponse,
    ListAgentDecisionsResponse,
    RecordAgentDecisionRequest,
)
from qdash.api.services.agent_session.audit_events import build_session_timeline
from qdash.api.services.agent_session.audit_records import (
    SessionAuditRecords,
    evaluation_facts,
    measurement_facts,
)
from qdash.api.services.agent_session_audit_notes import AUDIT_NOTES
from qdash.api.services.agent_session_gate import given, load_agent_session
from qdash.api.services.audit_timeline import (
    DEFAULT_PAGE_SIZE,
    AuditSnapshot,
    DecisionLedger,
    decision_request_hash,
    fingerprint,
    json_safe,
    read_export,
    read_page,
    read_snapshot,
    utc,
)
from qdash.common.utils.datetime import now
from qdash.datamodel.agent_session import model_label
from qdash.dbmodel.agent_session import AgentDecisionDocument
from qdash.dbmodel.odm import SortDirection

if TYPE_CHECKING:
    from datetime import datetime

    from qdash.dbmodel.agent_session import AgentSessionDocument

# Decisions one session may record; far above any real loop, it bounds a runaway client.
MAX_DECISIONS_PER_SESSION = 2000

SessionAuditSnapshot = AuditSnapshot[AgentAuditSessionHeader]


def _forbidden_unless_creator(session: AgentSessionDocument, username: str) -> None:
    if username != session.created_by:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"Only {session.created_by}, who created this agent session, records its decisions"
            ),
        )


def _conflict(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail)


def _check_references(records: SessionAuditRecords, body: RecordAgentDecisionRequest) -> None:
    """Refuse a decision that cites a record of another session."""
    actions = {action.action_id for action in records.actions}
    referenced = [
        *dict.fromkeys(body.evidence_action_ids),
        *([body.next_action_id] if given(body.next_action_id) else []),
    ]
    unknown = [action_id for action_id in referenced if action_id not in actions]
    if unknown:
        raise _conflict(f"Not actions of this session: {', '.join(unknown)}")
    session_task_ids = {result.task_id for result in records.task_results.values()}
    evaluations = {evaluation.evaluation_id: evaluation for evaluation in records.evaluations}
    foreign = [
        evaluation_id
        for evaluation_id in dict.fromkeys(body.evaluation_ids)
        if evaluation_id not in evaluations
        or evaluations[evaluation_id].task_id not in session_task_ids
    ]
    if foreign:
        raise _conflict("Not evaluations of this session's task results: " + ", ".join(foreign))
    if given(body.intervention_id) and body.intervention_id not in {
        item.intervention_id for item in records.interventions
    }:
        raise _conflict(f"Not an intervention of this session: {body.intervention_id}")
    if given(body.supersedes_decision_id) and body.supersedes_decision_id not in {
        item.decision_id for item in records.decisions
    }:
        raise _conflict(f"Not a decision of this session: {body.supersedes_decision_id}")


def _evidence_snapshot(
    records: SessionAuditRecords, evidence_ids: list[str], evaluation_ids: list[str]
) -> Any:
    """What QDash's records say about the cited actions and evaluations right now."""
    actions = {action.action_id: action for action in records.actions}
    evaluations = {evaluation.evaluation_id: evaluation for evaluation in records.evaluations}
    snapshot_actions: list[dict[str, Any]] = []
    for action_id in evidence_ids:
        action = actions[action_id]
        facts, missing = measurement_facts(records, action)
        snapshot_actions.append(
            {
                "action_id": action_id,
                "action_type": action.action_type.value,
                "task_name": action.task_name,
                "qids": list(action.qids),
                "decision": action.decision.value,
                **facts,
                "missing": missing,
            }
        )
    return json_safe(
        {
            "actions": snapshot_actions,
            "evaluations": [
                evaluation_facts(evaluations[evaluation_id]) for evaluation_id in evaluation_ids
            ],
        }
    )


def session_header(session: AgentSessionDocument) -> AgentAuditSessionHeader:
    """The session's identity, policy, and the client-reported facts it lacks."""
    missing = [
        name
        for name in ("skill_name", "skill_version", "skill_hash", "model")
        if not getattr(session, name)
    ]
    return AgentAuditSessionHeader(
        session_id=session.session_id,
        project_id=session.project_id,
        chip_id=session.chip_id,
        created_by=session.created_by,
        created_at=cast("datetime", utc(session.created_at)),
        expires_at=cast("datetime", utc(session.expires_at)),
        status=session.status,
        state_version=session.state_version,
        action_count=session.action_count,
        policy=session.policy,
        skill_name=session.skill_name,
        skill_version=session.skill_version,
        skill_hash=session.skill_hash,
        model=session.model,
        model_name=model_label(session.model),
        missing=missing,
    )


class AgentSessionAuditService:
    """Record agent decisions and read a session's chronological experiment audit."""

    @staticmethod
    def _decision_response(doc: AgentDecisionDocument) -> AgentDecisionResponse:
        return AgentDecisionResponse.model_validate(doc.model_dump())

    def record_decision(
        self,
        *,
        project_id: str,
        session_id: str,
        username: str,
        body: RecordAgentDecisionRequest,
    ) -> AgentDecisionResponse:
        """Append one agent decision to a session the signed-in user created.

        Recording changes no session state and passes no execution gate, so it is allowed in
        every session status, including a paused, completed, stopped, or expired session.
        A retry with the same idempotency key returns the same record.
        """
        session = load_agent_session(project_id, session_id)
        _forbidden_unless_creator(session, username)
        request_hash = decision_request_hash(body)
        scope = {"project_id": project_id, "session_id": session_id}
        existing = DECISION_LEDGER.precheck(scope, body.idempotency_key, request_hash)
        if existing is not None:
            return self._decision_response(existing)

        records = SessionAuditRecords(session)
        _check_references(records, body)
        evidence_ids = list(dict.fromkeys(body.evidence_action_ids))
        evaluation_ids = list(dict.fromkeys(body.evaluation_ids))
        fields: dict[str, Any] = {
            "project_id": project_id,
            "session_id": session_id,
            "chip_id": session.chip_id,
            "idempotency_key": body.idempotency_key,
            "request_hash": request_hash,
            "recorded_by": username,
            "session_status_at_record": session.status.value,
            "session_state_version_at_record": session.state_version,
            "assessment": body.assessment,
            "interpretation": body.interpretation,
            "next_action": body.next_action,
            "next_detail": body.next_detail,
            "evidence_action_ids": evidence_ids,
            "evaluation_ids": evaluation_ids,
            "next_action_id": body.next_action_id,
            "intervention_id": body.intervention_id,
            "supersedes_decision_id": body.supersedes_decision_id,
            "model": body.model,
            "evidence_snapshot": _evidence_snapshot(records, evidence_ids, evaluation_ids),
        }
        return self._decision_response(DECISION_LEDGER.insert(scope, fields, request_hash))

    @staticmethod
    def _used_slots(scope: dict[str, str]) -> int:
        """The next free quota slot: one past the highest slot a decision of the session holds.

        Slots are taken in order, so this is also the number of decisions. A record removed
        outside the API leaves its slot unused rather than reused.
        """
        return DECISION_LEDGER.count_slots(scope)

    def list_decisions(self, *, project_id: str, session_id: str) -> ListAgentDecisionsResponse:
        """A session's decisions, oldest first."""
        load_agent_session(project_id, session_id)
        docs = cast(
            "list[AgentDecisionDocument]",
            AgentDecisionDocument.find(
                {"project_id": project_id, "session_id": session_id},
                sort=[("recorded_at", SortDirection.ASCENDING)],
            ).run(),
        )
        return ListAgentDecisionsResponse(
            items=[self._decision_response(doc) for doc in docs], total=len(docs)
        )

    def timeline(self, session: AgentSessionDocument) -> list[AgentAuditEvent]:
        """Every event of the session, in stable chronological order."""
        return build_session_timeline(SessionAuditRecords(session))

    def _read_once(self, project_id: str, session_id: str) -> SessionAuditSnapshot:
        """One read of every record of the session, with the fingerprint of what it read."""
        session = load_agent_session(project_id, session_id)
        header = session_header(session)
        events = self.timeline(session)
        return SessionAuditSnapshot(
            header=header, events=events, snapshot_id=fingerprint(header, events)
        )

    def _read_snapshot(self, project_id: str, session_id: str) -> SessionAuditSnapshot:
        """Two matching projected reads, or 503 if observed changes persist (``read_snapshot``)."""
        return read_snapshot(lambda: self._read_once(project_id, session_id), "session")

    def _response(
        self,
        snapshot: SessionAuditSnapshot,
        events: list[AgentAuditEvent],
        next_cursor: str | None,
    ) -> AgentSessionAuditResponse:
        return AgentSessionAuditResponse(
            generated_at=cast("datetime", utc(now())),
            snapshot_id=snapshot.snapshot_id,
            session=snapshot.header,
            events=events,
            total_events=len(snapshot.events),
            next_cursor=next_cursor,
            complete=next_cursor is None,
            notes=AUDIT_NOTES,
        )

    def read_audit(
        self,
        *,
        project_id: str,
        session_id: str,
        cursor: str | None = None,
        limit: int = DEFAULT_PAGE_SIZE,
    ) -> AgentSessionAuditResponse:
        """One page of a snapshot of the timeline, oldest first (``read_page``).

        Every page of one cursor chain comes from the same records; when they changed, a later
        page is refused with 409 and the client starts again from the first page.
        """
        page = read_page(
            project_id=project_id,
            scope_id=session_id,
            noun="session",
            read_once=lambda: self._read_once(project_id, session_id),
            cursor=cursor,
            limit=limit,
        )
        return self._response(page.snapshot, page.events, page.next_cursor)

    def export_audit(self, *, project_id: str, session_id: str) -> AgentSessionAuditResponse:
        """The whole of one snapshot of the timeline; refused, never cut short, when it
        exceeds the export bound."""
        snapshot = read_export(lambda: self._read_once(project_id, session_id), "session")
        return self._response(snapshot, snapshot.events, None)


# Decisions of agent sessions; the quota read goes through the service so it stays observable.
DECISION_LEDGER: DecisionLedger[AgentDecisionDocument] = DecisionLedger(
    AgentDecisionDocument,
    limit=MAX_DECISIONS_PER_SESSION,
    noun="session",
    slots=lambda scope: AgentSessionAuditService._used_slots(dict(scope)),
)
