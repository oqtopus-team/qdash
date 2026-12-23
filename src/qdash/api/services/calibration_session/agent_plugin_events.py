"""Tell plugin hooks about agent sessions and their interventions.

QDash records sessions and interventions itself; external channels such as Slack learn of
them only through two plugin events:

- ``agent.session`` (:func:`emit_session_event`): a session started or ended. Each emit
  follows the one update that made the transition: the session's insert for ``started``,
  and the status update guarded by the session's current status for an end. Only one end
  update can match, so a session reports at most one end.
- ``agent.intervention`` (:func:`emit_intervention_event`): an intervention opened, was
  answered, or moved on. ``opened`` follows the write that inserted the record, which a
  pause may leave to the next load after a crash, so it is emitted once either way. The
  event carries the question and a link to the intervention page, never log output or the
  expert's guidance.

Hooks are fail-open and run in the calling thread; a hook such as the Slack plugin's queues
its own delivery.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final
from urllib.parse import quote

from qdash.common.plugins import emit_event
from qdash.config import get_settings
from qdash.datamodel.agent_session import AgentSessionLifecycleEvent, AgentSessionStatus
from qdash.plugin_sdk import AgentInterventionEvent, AgentSessionEvent

if TYPE_CHECKING:
    from qdash.repository.agent_intervention import AgentInterventionRecord
    from qdash.repository.agent_session import AgentSessionRecord

OPENED_ACTION: Final = "opened"
RESUMED_ACTION: Final = "resumed"
RESUME_OUTCOME_ACTION: Final = "resume_outcome"
CLOSED_ACTION: Final = "closed"

_STATUS_AFTER: dict[AgentSessionLifecycleEvent, AgentSessionStatus] = {
    AgentSessionLifecycleEvent.COMPLETED: AgentSessionStatus.COMPLETED,
    AgentSessionLifecycleEvent.CANCELLED: AgentSessionStatus.CANCELLED,
    AgentSessionLifecycleEvent.EXPIRED: AgentSessionStatus.EXPIRED,
}


def _ui_url(path: str, project_id: str) -> str:
    return f"{get_settings().public_url}{path}?project={quote(project_id, safe='')}"


def session_url(doc: AgentSessionRecord) -> str:
    """The session's policy and audit page in the QDash UI, with its project selected."""
    return _ui_url(f"/agent-sessions/{quote(doc.session_id, safe='')}", doc.project_id)


def intervention_url(doc: AgentInterventionRecord) -> str:
    """The intervention's page in the QDash UI, with its project selected."""
    return _ui_url(
        f"/agent-sessions/{quote(doc.session_id, safe='')}"
        f"/interventions/{quote(doc.intervention_id, safe='')}",
        doc.project_id,
    )


def emit_session_event(
    doc: AgentSessionRecord, event: AgentSessionLifecycleEvent, *, actor: str = ""
) -> None:
    """Emit ``agent.session`` for ``doc`` after ``event``; never raises ``Exception``."""
    status = _STATUS_AFTER.get(event, doc.status)
    emit_event(
        AgentSessionEvent(
            project_id=doc.project_id,
            chip_id=doc.chip_id,
            session_id=doc.session_id,
            action=event.value,
            status=status.value,
            actor=actor,
            created_by=doc.created_by,
            qids=tuple(doc.policy.qids),
            url=session_url(doc),
        )
    )


def emit_intervention_event(
    doc: AgentInterventionRecord, *, action: str, actor: str, detail: str = ""
) -> None:
    """Emit ``agent.intervention`` for ``doc`` after ``action``; never raises ``Exception``."""
    emit_event(
        AgentInterventionEvent(
            project_id=doc.project_id,
            chip_id=doc.chip_id,
            intervention_id=doc.intervention_id,
            session_id=doc.session_id,
            action=action,
            status=doc.status.value,
            reason=doc.reason.value,
            summary=doc.summary,
            question=doc.question,
            detail=detail,
            task_name=doc.task_name,
            qids=tuple(doc.qids),
            actor=actor,
            url=intervention_url(doc),
        )
    )
