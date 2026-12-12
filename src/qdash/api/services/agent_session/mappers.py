"""Pure response builders, request hashes and measurement identity for agent sessions."""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING

from qdash.api.schemas.agent_session import (
    AgentActionResponse,
    AgentCandidateCommitResponse,
    AgentCandidateSetCommitResponse,
    AgentSessionResponse,
)
from qdash.datamodel.agent_session import model_label

if TYPE_CHECKING:
    from qdash.api.schemas.agent_session import (
        ApplyAgentCandidateRequest,
        SubmitAgentActionRequest,
    )
    from qdash.api.schemas.task_file import TaskInfo
    from qdash.repository.agent_candidate_commit import (
        CandidateCommitRecord,
        CandidateSetCommitRecord,
    )
    from qdash.repository.agent_session import AgentActionRecord, AgentSessionRecord

MeasurementKey = tuple[str, str, tuple[tuple[str, float], ...]]


def session_response(doc: AgentSessionRecord) -> AgentSessionResponse:
    return AgentSessionResponse.model_validate(
        {**doc.model_dump(), "model_name": model_label(doc.model)}
    )


def action_response(doc: AgentActionRecord) -> AgentActionResponse:
    return AgentActionResponse.model_validate(
        {
            **doc.model_dump(),
            "intervention_id": doc.metadata.get("intervention_id"),
            "autonomous": bool(doc.metadata.get("autonomous", False)),
            "model": doc.metadata.get("model"),
        }
    )


def candidate_commit_response(doc: CandidateCommitRecord) -> AgentCandidateCommitResponse:
    return AgentCandidateCommitResponse.model_validate(doc.model_dump())


def candidate_set_commit_response(
    doc: CandidateSetCommitRecord,
) -> AgentCandidateSetCommitResponse:
    return AgentCandidateSetCommitResponse.model_validate(doc.model_dump())


def measurement_key(
    task_name: str | None, qid: str | None, overrides: dict[str, float]
) -> MeasurementKey:
    """Same task, target, and overrides measure the same thing."""
    return (task_name or "", qid or "", tuple(sorted(overrides.items())))


def typed_overrides(task: TaskInfo, overrides: dict[str, float]) -> dict[str, int | float]:
    """Agent overrides arrive as floats; give whole numbers to integer inputs as ints."""
    typed: dict[str, int | float] = {}
    for name, value in overrides.items():
        value_type = task.input_parameters.get(name, {}).get("value_type")
        typed[name] = int(value) if value_type == "int" and float(value).is_integer() else value
    return typed


def request_hash(body: SubmitAgentActionRequest) -> str:
    """The idempotency hash of an action proposal."""
    # Fields at their defaults hash as they did before they existed, so a retry of an
    # older request still matches its record. The reported model is provenance, not part
    # of the proposal: a retry keeps the first record's model.
    exclude = {"model"} | {
        name
        for name, default in (("autonomous", False), ("repeat_of_action_id", None))
        if getattr(body, name) == default
    }
    payload = json.dumps(
        body.model_dump(mode="json", exclude=exclude),
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def backend_apply_request_hash(body: ApplyAgentCandidateRequest) -> str:
    """The idempotency hash of a backend apply request."""
    # A reviewed request hashes as it did before autonomous existed.
    exclude = {"autonomous"} if not body.autonomous else set()
    payload = json.dumps(
        body.model_dump(mode="json", exclude=exclude),
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode()).hexdigest()
