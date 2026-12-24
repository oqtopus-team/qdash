"""Default data access for Agent services.

The Agent reads stored records only through
``qdash.repository.protocols.AgentContextRepository``; the MongoDB implementation lives in
``qdash.repository``. Tests and alternative data sources inject their own repository.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from qdash.repository.protocols import AgentContextRepository


def default_agent_data_access(fallback_query_limit: int) -> AgentContextRepository:
    """The MongoDB-backed repository the Agent uses when none is injected."""
    from qdash.repository.agent_context import MongoAgentContextRepository

    return MongoAgentContextRepository(fallback_query_limit)
