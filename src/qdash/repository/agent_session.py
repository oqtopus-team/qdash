"""Reads of agent sessions and their actions, and the conditional session state updates.

A list row of an agent session shows the session, its actions, and how many of its
interventions are unanswered and decisions are recorded. Each batched read here covers every
session of one page in one query, so a page never reads per session.

A session's state changes only through ``advance_state``: one conditional update that
expects the state the caller decided on and increments ``state_version``.
"""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING, Any, TypeAlias

from pymongo import ReturnDocument

from qdash.dbmodel.agent_session import (
    AgentActionDocument,
    AgentDecisionDocument,
    AgentInterventionDocument,
    AgentSessionDocument,
)

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping, Sequence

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

    def advance_state(
        self,
        project_id: str,
        session_id: str,
        *,
        expect: Mapping[str, Any],
        fields: Mapping[str, Any],
    ) -> bool:
        """Set ``fields`` and increment ``state_version`` while the session matches ``expect``.

        One atomic update: False when another update changed the session first.
        """
        updated = AgentSessionDocument.get_collection().find_one_and_update(
            {"project_id": project_id, "session_id": session_id, **expect},
            {"$set": dict(fields), "$inc": {"state_version": 1}},
            return_document=ReturnDocument.AFTER,
        )
        return updated is not None

    def list_with_pending_intervention(self, *, limit: int) -> list[AgentSessionDocument]:
        """Sessions whose pause still carries an intervention record to write, in any project."""
        return AgentSessionDocument.find({"pending_intervention": {"$ne": None}}, limit=limit).run()

    def list_actions_by_ids(
        self, project_id: str, session_id: str, action_ids: Collection[str]
    ) -> list[AgentActionDocument]:
        """The session's recorded actions with these IDs."""
        return AgentActionDocument.find(
            {
                "project_id": project_id,
                "session_id": session_id,
                "action_id": {"$in": sorted(action_ids)},
            }
        ).run()

    def list_actions_of_type(
        self, project_id: str, session_id: str, action_type: str
    ) -> list[AgentActionDocument]:
        """The session's recorded actions of ``action_type``."""
        return AgentActionDocument.find(
            {"project_id": project_id, "session_id": session_id, "action_type": action_type}
        ).run()


def _scope(project_id: str, session_ids: Sequence[str]) -> dict[str, object]:
    return {"project_id": project_id, "session_id": {"$in": list(session_ids)}}


__all__ = ["AgentActionRecord", "AgentSessionRecord", "MongoAgentSessionRepository"]
