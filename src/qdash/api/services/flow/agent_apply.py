"""Parameters of the system flow that applies an agent candidate on a worker."""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import HTTPException

if TYPE_CHECKING:
    from qdash.api.services.flow.prefect_gateway import SystemDeployment
    from qdash.api.services.flow.types import AgentCandidateApplyFlowParameters

AGENT_CANDIDATE_APPLY_DEPLOYMENT = "agent-candidate-apply/system-candidate-apply"


def agent_apply_parameters(
    deployment: SystemDeployment,
    *,
    project_id: str,
    session_id: str,
    commit_id: str,
    push_to_github: bool,
    dispatch_token: str | None,
) -> AgentCandidateApplyFlowParameters:
    """The flow run parameters of one apply, refusing a deployment that cannot fence it.

    A 503 from here means nothing was dispatched.

    A ``dispatch_token`` fences the run to its apply attempt, so a run superseded by a retry
    writes nothing. A deployment registered from older code does not declare the parameter:
    Prefect would reject or drop it and the run would go out unfenced, so it is refused with
    503 and nothing is dispatched.
    """
    parameters: AgentCandidateApplyFlowParameters = {
        "project_id": project_id,
        "session_id": session_id,
        "commit_id": commit_id,
        "push_to_github": push_to_github,
    }
    if dispatch_token is None:
        return parameters
    if not deployment.declares("dispatch_token"):
        raise HTTPException(
            status_code=503,
            detail=(
                "The agent candidate apply deployment does not accept a dispatch token; the "
                "worker must be restarted with the current code to register it. Nothing was "
                "applied."
            ),
        )
    return {**parameters, "dispatch_token": dispatch_token}


def agent_apply_idempotency_key(commit_id: str, dispatch_token: str | None) -> str | None:
    """The key Prefect deduplicates an apply attempt's flow run by, or None without a token.

    A retried creation of one attempt (the client's own retries, or a dispatch whose answer
    was lost) then returns the run already created instead of starting a second one.
    """
    if dispatch_token is None:
        return None
    return f"agent-candidate-apply:{commit_id}:{dispatch_token}"
