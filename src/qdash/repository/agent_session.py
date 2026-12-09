"""Batched reads of agent sessions and their records for the API's list views.

A list row of an agent session shows the session, its actions, and how many of its
interventions are unanswered and decisions are recorded. Each read here covers every session
of one page in one query, so a page never reads per session.
"""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING, TypeAlias

from qdash.dbmodel.agent_session import (
    AgentActionDocument,
    AgentDecisionDocument,
    AgentInterventionDocument,
    AgentSessionDocument,
)

if TYPE_CHECKING:
    from collections.abc import Collection, Sequence

# The stored records this repository returns. Services name them through these aliases so
# they depend on the repository's contract, not on the persistence models.
AgentSessionRecord: TypeAlias = AgentSessionDocument
AgentActionRecord: TypeAlias = AgentActionDocument


class MongoAgentSessionRepository:
    """Read the agent sessions of a page and what their rows count."""

    def list_sessions(
        self, project_id: str, session_ids: Sequence[str]
    ) -> list[AgentSessionDocument]:
        """The project's agent sessions with these IDs."""
        return AgentSessionDocument.find(_scope(project_id, session_ids)).run()

    def list_actions(
        self, project_id: str, session_ids: Sequence[str]
    ) -> list[AgentActionDocument]:
        """The recorded actions of the project's agent sessions with these IDs."""
        return AgentActionDocument.find(_scope(project_id, session_ids)).run()

    def count_interventions(
        self, project_id: str, session_ids: Sequence[str], *, statuses: Collection[str]
    ) -> Counter[str]:
        """How many interventions in one of ``statuses`` each session has, by session ID."""
        counts: Counter[str] = Counter()
        for doc in AgentInterventionDocument.get_collection().find(
            {**_scope(project_id, session_ids), "status": {"$in": sorted(statuses)}},
            {"_id": 0, "session_id": 1},
        ):
            counts[str(doc["session_id"])] += 1
        return counts

    def count_decisions(self, project_id: str, session_ids: Sequence[str]) -> Counter[str]:
        """How many decisions each session recorded, by session ID."""
        counts: Counter[str] = Counter()
        for doc in AgentDecisionDocument.get_collection().find(
            _scope(project_id, session_ids), {"_id": 0, "session_id": 1}
        ):
            counts[str(doc["session_id"])] += 1
        return counts

    def policy_qids(self, project_id: str, session_ids: Sequence[str]) -> dict[str, list[str]]:
        """The qubits each session's policy targets, by session ID; only that field is read."""
        return {
            str(doc["session_id"]): [str(q) for q in (doc.get("policy") or {}).get("qids") or []]
            for doc in AgentSessionDocument.get_collection().find(
                _scope(project_id, session_ids), {"_id": 0, "session_id": 1, "policy.qids": 1}
            )
        }


def _scope(project_id: str, session_ids: Sequence[str]) -> dict[str, object]:
    return {"project_id": project_id, "session_id": {"$in": list(session_ids)}}


__all__ = ["AgentActionRecord", "AgentSessionRecord", "MongoAgentSessionRepository"]
