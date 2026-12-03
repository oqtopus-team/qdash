"""Dispatch a committed candidate to the worker-side backend apply flow.

``pass_execution_gate`` is looked up here at call time, which is where tests stand in a
racing pause.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast
from uuid import uuid4

from fastapi import HTTPException, status
from pymongo import ReturnDocument

from qdash.api.services.agent_apply_reconciliation import settle_failed_apply_dispatch
from qdash.api.services.agent_parameter_update import check_apply, update_authority
from qdash.api.services.agent_session import records
from qdash.api.services.agent_session.mappers import (
    backend_apply_request_hash,
    candidate_commit_response,
)
from qdash.api.services.agent_session_gate import (
    load_agent_session,
    operation_refusal,
    pass_execution_gate,
    release_abandoned_reservations,
)
from qdash.common.utils.datetime import now
from qdash.dbmodel.agent_parameter_state import (
    acquire_backend_apply_lock,
    release_backend_apply_lock,
)
from qdash.dbmodel.agent_session import AgentCandidateCommitDocument

if TYPE_CHECKING:
    from qdash.api.schemas.agent_session import (
        AgentCandidateCommitResponse,
        ApplyAgentCandidateRequest,
    )
    from qdash.api.services.agent_parameter_update import CandidatesOf
    from qdash.api.services.flow import FlowService

# Restored from the reservation's previous state when an unconfirmed apply is released.
_RESTORED_FIELDS = (
    "backend_status",
    "backend_apply_idempotency_key",
    "backend_apply_request_hash",
    "backend_push_to_github",
    "backend_requested_at",
    "backend_operation_id",
    "backend_error",
    "backend_authority",
    "backend_requested_by",
)


def _commit_document(
    project_id: str, session_id: str, commit_id: str
) -> AgentCandidateCommitDocument:
    commit = cast(
        "AgentCandidateCommitDocument | None",
        AgentCandidateCommitDocument.find_one(
            {"project_id": project_id, "session_id": session_id, "commit_id": commit_id}
        ).run(),
    )
    if commit is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Agent candidate commit '{commit_id}' not found",
        )
    return commit


async def apply_candidate_to_backend(
    *,
    project_id: str,
    session_id: str,
    commit_id: str,
    body: ApplyAgentCandidateRequest,
    flow_service: FlowService,
    username: str,
    candidates_of: CandidatesOf,
) -> AgentCandidateCommitResponse:
    """Dispatch a committed candidate to the worker-side backend apply flow."""
    request_hash = backend_apply_request_hash(body)
    session = load_agent_session(project_id, session_id)
    release_abandoned_reservations(project_id, session_id)
    operation_refusal(session)
    if body.expected_state_version != session.state_version:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "Agent session state version mismatch: "
                f"expected {body.expected_state_version}, current {session.state_version}"
            ),
        )

    commit = _commit_document(project_id, session_id, commit_id)
    if commit.status != "committed":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Candidate commit is not committed: {commit.status}",
        )
    if commit.backend_apply_idempotency_key is not None:
        if (
            commit.backend_apply_idempotency_key == body.idempotency_key
            and commit.backend_apply_request_hash == request_hash
        ):
            return candidate_commit_response(commit)
        if commit.backend_status != "failed":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Candidate backend apply was already requested with different content",
            )
    if body.autonomous:
        check_apply(
            session=session,
            updates=update_authority(session, username),
            commit=commit,
            session_run_tasks=records.session_run_tasks(project_id, session_id),
            candidates_of=candidates_of,
            evaluations_of=records.evaluations_of,
        )

    timestamp = now()
    token = str(uuid4())
    previous = AgentCandidateCommitDocument.get_motor_collection().find_one_and_update(
        {
            "project_id": project_id,
            "session_id": session_id,
            "commit_id": commit_id,
            "status": "committed",
            # An autonomous apply never retries a failed one; that needs a person.
            "backend_status": {
                "$in": ["not_started"] if body.autonomous else ["not_started", "failed"]
            },
        },
        {
            "$set": {
                "backend_status": "dispatching",
                "backend_apply_idempotency_key": body.idempotency_key,
                "backend_apply_request_hash": request_hash,
                "backend_push_to_github": body.push_to_github,
                "backend_requested_at": timestamp,
                "backend_operation_id": None,
                "backend_error": "",
                "backend_dispatch_token": token,
                "backend_dispatch_confirmed": False,
                "backend_authority": "session_policy" if body.autonomous else "reviewed",
                "backend_requested_by": username or None,
            }
        },
        return_document=ReturnDocument.BEFORE,
    )
    if previous is None:
        latest = AgentCandidateCommitDocument.find_one(
            {"project_id": project_id, "session_id": session_id, "commit_id": commit_id}
        ).run()
        if latest is None:
            raise HTTPException(status_code=404, detail="Agent candidate commit not found")
        if (
            latest.backend_apply_idempotency_key == body.idempotency_key
            and latest.backend_apply_request_hash == request_hash
        ):
            return candidate_commit_response(latest)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Candidate backend apply is already in progress",
        )

    apply_chip = commit.chip_id or session.chip_id
    reservation = {"commit_id": commit_id, "backend_dispatch_token": token}
    commits = AgentCandidateCommitDocument.get_motor_collection()

    def restore() -> None:
        """Return an unconfirmed reservation to the previous apply state."""
        commits.update_one(
            {**reservation, "backend_dispatch_confirmed": False},
            {
                "$set": {field: previous.get(field) for field in _RESTORED_FIELDS}
                | {"backend_dispatch_token": None, "backend_dispatch_confirmed": None},
            },
        )

    # One agent apply writes a chip's parameter files at a time, from this reservation
    # until the worker settles it (see qdash.dbmodel.agent_parameter_state).
    holder = acquire_backend_apply_lock(
        project_id=project_id,
        chip_id=apply_chip,
        session_id=session_id,
        commit_id=commit_id,
        token=token,
    )
    if holder is not None:
        restore()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"The backend apply of commit {holder} on chip {apply_chip} has not "
                "settled; wait for it before another apply on the chip"
            ),
        )
    if not pass_execution_gate(project_id, session_id):
        # Paused or ended after the reservation: restore the previous apply state.
        restore()
        release_backend_apply_lock(apply_chip, commit_id, token)
        current = load_agent_session(project_id, session_id)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Agent session is not active: {current.status.value}",
        )
    confirmed = commits.find_one_and_update(
        {**reservation, "backend_status": "dispatching", "backend_dispatch_confirmed": False},
        {"$set": {"backend_dispatch_confirmed": True}},
        return_document=ReturnDocument.AFTER,
    )
    if confirmed is None:
        release_backend_apply_lock(apply_chip, commit_id, token)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The backend apply reservation was released as abandoned; retry",
        )

    try:
        operation = await flow_service.execute_agent_candidate_apply(
            project_id=project_id,
            session_id=session_id,
            commit_id=commit_id,
            push_to_github=body.push_to_github,
            dispatch_token=token,
        )
    except Exception as exc:
        settle_failed_apply_dispatch(project_id, commit_id, token, apply_chip, exc)
        raise

    commits.update_one(
        # The worker records its own run when it starts; that record is never overwritten.
        {**reservation, "project_id": project_id, "backend_operation_id": None},
        {"$set": {"backend_operation_id": operation.execution_id}},
    )
    commits.update_one(
        {**reservation, "project_id": project_id, "backend_status": "dispatching"},
        {"$set": {"backend_status": "queued"}},
    )
    queued = AgentCandidateCommitDocument.find_one(
        {"project_id": project_id, "session_id": session_id, "commit_id": commit_id}
    ).run()
    if queued is None:
        raise HTTPException(status_code=500, detail="Candidate apply audit record disappeared")
    return candidate_commit_response(queued)
