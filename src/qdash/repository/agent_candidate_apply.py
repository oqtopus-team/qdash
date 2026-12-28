"""MongoDB access for the worker-side apply of a gated agent candidate commit.

The workflow's ``agent_candidate_apply`` flow claims, fences and settles one commit record,
holds the chip's backend apply lease, and compares the stored parameter with the committed
value. This module keeps those reads and writes behind one repository so the flow does not
touch the documents directly.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol

from qdash.dbmodel.calibration import agent_parameter_state
from qdash.dbmodel.calibration.agent_session import (
    AgentCandidateCommitDocument,
    AgentSessionDocument,
)
from qdash.repository import agent_parameter_state as agent_parameters
from qdash.repository.calibration_state import StoredParameter, parameter_matches

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = [
    "AgentCandidateCommitRecord",
    "MongoAgentCandidateApplyRepository",
    "StoredParameter",
    "parameter_matches",
]


class AgentCandidateCommitRecord(Protocol):
    """The fields of a committed agent candidate that its backend apply reads."""

    @property
    def commit_id(self) -> str: ...

    @property
    def project_id(self) -> str: ...

    @property
    def chip_id(self) -> str: ...

    @property
    def qid(self) -> str: ...

    @property
    def parameter_name(self) -> str: ...

    @property
    def execution_id(self) -> str: ...

    @property
    def committed_by(self) -> str: ...

    @property
    def after_snapshot(self) -> dict[str, Any] | None: ...

    @property
    def backend_status(self) -> str: ...

    @property
    def backend_authority(self) -> str | None: ...

    @property
    def backend_dispatch_token(self) -> str | None: ...

    @property
    def backend_operation_id(self) -> str | None: ...


class MongoAgentCandidateApplyRepository:
    """Commit records, apply leases and stored parameters used by a backend apply."""

    def find_commit(self, query: Mapping[str, Any]) -> AgentCandidateCommitDocument | None:
        """The candidate commit matching ``query`` exactly, or None."""
        return AgentCandidateCommitDocument.find_one(dict(query)).run()

    def update_commit(self, query: Mapping[str, Any], fields: Mapping[str, Any]) -> int:
        """Set ``fields`` on the one commit matching ``query``; returns the modified count.

        The query is the caller's fence, so a write for a superseded attempt changes nothing.
        """
        result = AgentCandidateCommitDocument.get_collection().update_one(
            dict(query), {"$set": dict(fields)}
        )
        return int(result.modified_count)

    def find_session_chip_id(self, project_id: str, session_id: str) -> str | None:
        """The chip of an agent session, or None when the session does not exist."""
        session = AgentSessionDocument.find_one(
            {"project_id": project_id, "session_id": session_id}
        ).run()
        return session.chip_id if session is not None else None

    def read_parameter(
        self, project_id: str, chip_id: str, qid: str, name: str
    ) -> StoredParameter | None:
        """The parameter of a qubit as stored, or None when the qubit does not exist."""
        return agent_parameters.read_parameter(project_id, chip_id, qid, name)

    def acquire_apply_lock(
        self, *, project_id: str, chip_id: str, session_id: str, commit_id: str, token: str
    ) -> str | None:
        """Take the chip's apply lease; None when taken, else the commit holding it."""
        return agent_parameter_state.acquire_backend_apply_lock(
            project_id=project_id,
            chip_id=chip_id,
            session_id=session_id,
            commit_id=commit_id,
            token=token,
        )

    def holds_apply_lock(self, chip_id: str, commit_id: str, token: str | None) -> bool:
        """Whether the apply of ``commit_id`` with ``token`` holds the chip's lease."""
        return agent_parameter_state.holds_backend_apply_lock(chip_id, commit_id, token)

    def release_apply_lock(self, chip_id: str, commit_id: str, token: str | None) -> None:
        """Release the chip's lease if the apply of ``commit_id`` with ``token`` holds it."""
        agent_parameter_state.release_backend_apply_lock(chip_id, commit_id, token)
