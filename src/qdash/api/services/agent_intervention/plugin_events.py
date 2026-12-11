"""Tell plugin hooks when an intervention opens or a person answers it."""

from __future__ import annotations

from typing import TYPE_CHECKING

from qdash.common.plugins import emit_event
from qdash.plugin_sdk import AgentInterventionEvent

if TYPE_CHECKING:
    from qdash.repository.agent_intervention import AgentInterventionRecord

OPENED_ACTION = "opened"


def emit_intervention_event(doc: AgentInterventionRecord, *, action: str, actor: str) -> None:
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
            task_name=doc.task_name,
            qids=tuple(doc.qids),
            actor=actor,
        )
    )
