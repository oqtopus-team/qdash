"""Application service for policy-governed local agent sessions.

Every operation that changes hardware, backend, or calibration state honors the session's
execution barrier (``agent_session_gate``): it reserves its own record, passes a gate update
that matches only an active session, then confirms the reservation before it starts.

``AgentSessionService`` is the facade the routers and other services hold. Each operation
lives in a module of this package and receives what it needs from the facade explicitly.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from qdash.api.services.agent_intervention import AgentInterventionService
from qdash.api.services.agent_session import (
    actions,
    backend_apply,
    candidates,
    dispatch,
    lifecycle,
)
from qdash.api.services.agent_session_notifications import AgentSessionNotificationService

if TYPE_CHECKING:
    from collections.abc import Callable

    from qdash.api.schemas.agent_session import (
        AgentActionResponse,
        AgentCandidateCommitResponse,
        AgentCandidateResponse,
        AgentCandidateSetCommitResponse,
        AgentSessionResponse,
        ApplyAgentCandidateRequest,
        CandidateGateResponse,
        CommitAgentCandidateRequest,
        CommitAgentCandidateSetRequest,
        CreateAgentSessionRequest,
        EvaluateCandidateGateRequest,
        ExecuteAgentActionRequest,
        ListAgentActionsResponse,
        ListAgentCandidatesResponse,
        ListAgentSessionsResponse,
        StopAgentSessionRequest,
        StopAgentSessionResponse,
        SubmitAgentActionRequest,
    )
    from qdash.api.services.agent_candidate_commit import AgentCandidateCommitService
    from qdash.api.services.flow import FlowService
    from qdash.api.services.task_file_service import TaskFileService
    from qdash.datamodel.agent_session import AgentSessionStatus
    from qdash.dbmodel.agent_session import AgentSessionDocument
    from qdash.dbmodel.task_result_history import TaskResultHistoryDocument


class AgentSessionService:
    """Authorize and audit actions proposed by user-operated local agents."""

    def __init__(self, intervention_service: AgentInterventionService | None = None) -> None:
        """Initialize with the service that records human interventions."""
        self._interventions = intervention_service

    @property
    def interventions(self) -> AgentInterventionService:
        """The intervention service, created on first use."""
        if self._interventions is None:
            self._interventions = AgentInterventionService()
        return self._interventions

    @property
    def candidate_commits(self) -> AgentCandidateCommitService:
        """Candidate commits, read through this service's session and candidate views."""
        # Imported here: agent_candidate_commit reads this package's records at import time.
        from qdash.api.services.agent_candidate_commit import AgentCandidateCommitService

        return AgentCandidateCommitService(self)

    @property
    def notifications(self) -> AgentSessionNotificationService:
        """The session start and end messages, on the interventions' Slack channel."""
        return AgentSessionNotificationService(self.interventions.notifier)

    def candidates_reader(
        self, project_id: str, session_id: str
    ) -> Callable[[str], list[AgentCandidateResponse]]:
        """Read an action's gated candidates through ``list_action_candidates``."""
        return candidates.candidates_reader(project_id, session_id, self.list_action_candidates)

    def create_session(
        self,
        *,
        project_id: str,
        username: str,
        body: CreateAgentSessionRequest,
    ) -> AgentSessionResponse:
        """Create an immutable authorization scope for one local agent."""
        return lifecycle.create_session(
            project_id=project_id,
            username=username,
            body=body,
            notifications_enabled=self.notifications.enabled,
        )

    def get_session(self, *, project_id: str, session_id: str) -> AgentSessionResponse:
        """Get the authoritative state for an agent session."""
        return lifecycle.get_session(project_id=project_id, session_id=session_id)

    def list_sessions(
        self,
        *,
        project_id: str,
        chip_id: str | None = None,
        created_by: str | None = None,
        statuses: list[AgentSessionStatus] | None = None,
        limit: int = 20,
    ) -> ListAgentSessionsResponse:
        """List a project's sessions, newest first, with expiry and pending pauses applied."""
        return lifecycle.list_sessions(
            project_id=project_id,
            chip_id=chip_id,
            created_by=created_by,
            statuses=statuses,
            limit=limit,
        )

    def stop_session(
        self,
        *,
        project_id: str,
        session_id: str,
        username: str,
        body: StopAgentSessionRequest,
    ) -> StopAgentSessionResponse:
        """End an active or paused session's authority on a person's request."""
        return lifecycle.stop_session(
            project_id=project_id,
            session_id=session_id,
            username=username,
            body=body,
            interventions=self.interventions,
        )

    def evaluate_candidate_gate(
        self,
        *,
        project_id: str,
        session_id: str,
        body: EvaluateCandidateGateRequest,
    ) -> CandidateGateResponse:
        """Evaluate a candidate against immutable session bounds without writing state."""
        return candidates.evaluate_candidate_gate(
            project_id=project_id, session_id=session_id, body=body
        )

    def submit_action(
        self,
        *,
        project_id: str,
        session_id: str,
        body: SubmitAgentActionRequest,
        username: str = "",
    ) -> AgentActionResponse:
        """Validate, serialize, and audit an action proposal without executing it."""
        return actions.submit_action(
            project_id=project_id,
            session_id=session_id,
            body=body,
            username=username,
            interventions=self.interventions,
            candidates_of=self.candidates_reader(project_id, session_id),
        )

    @classmethod
    def gate_task_result(
        cls,
        session: AgentSessionDocument,
        action_id: str,
        task_result: TaskResultHistoryDocument,
    ) -> list[AgentCandidateResponse]:
        """Gate each numeric output of a task result against the session's immutable policy."""
        return candidates.gate_task_result(session, action_id, task_result)

    def list_action_candidates(
        self,
        *,
        project_id: str,
        session_id: str,
        action_id: str,
    ) -> ListAgentCandidatesResponse:
        """Read numeric candidates from the authoritative result of one agent action."""
        return candidates.list_action_candidates(
            project_id=project_id, session_id=session_id, action_id=action_id
        )

    def commit_action_candidate(
        self,
        *,
        project_id: str,
        session_id: str,
        action_id: str,
        parameter_name: str,
        username: str,
        body: CommitAgentCandidateRequest,
    ) -> AgentCandidateCommitResponse:
        """Commit a revalidated task-result candidate with fail-closed auditing."""
        return self.candidate_commits.commit_action_candidate(
            project_id=project_id,
            session_id=session_id,
            action_id=action_id,
            parameter_name=parameter_name,
            username=username,
            body=body,
        )

    def commit_candidate_set(
        self,
        *,
        project_id: str,
        session_id: str,
        username: str,
        body: CommitAgentCandidateSetRequest,
    ) -> AgentCandidateSetCommitResponse:
        """Commit one revalidated same-qubit candidate set in a single Qubit save."""
        return self.candidate_commits.commit_candidate_set(
            project_id=project_id, session_id=session_id, username=username, body=body
        )

    def get_candidate_set_commit(
        self,
        *,
        project_id: str,
        session_id: str,
        commit_id: str,
    ) -> AgentCandidateSetCommitResponse:
        """Return one audited candidate-set commit."""
        return candidates.get_candidate_set_commit(
            project_id=project_id, session_id=session_id, commit_id=commit_id
        )

    def get_candidate_commit(
        self,
        *,
        project_id: str,
        session_id: str,
        commit_id: str,
    ) -> AgentCandidateCommitResponse:
        """Return one candidate commit and its worker-side apply state."""
        return candidates.get_candidate_commit(
            project_id=project_id, session_id=session_id, commit_id=commit_id
        )

    async def apply_candidate_to_backend(
        self,
        *,
        project_id: str,
        session_id: str,
        commit_id: str,
        body: ApplyAgentCandidateRequest,
        flow_service: FlowService,
        username: str = "",
    ) -> AgentCandidateCommitResponse:
        """Dispatch a committed candidate to the worker-side backend apply flow."""
        return await backend_apply.apply_candidate_to_backend(
            project_id=project_id,
            session_id=session_id,
            commit_id=commit_id,
            body=body,
            flow_service=flow_service,
            username=username,
            candidates_of=self.candidates_reader(project_id, session_id),
        )

    def list_actions(
        self,
        *,
        project_id: str,
        session_id: str,
    ) -> ListAgentActionsResponse:
        """List the ordered audit trail for one agent session."""
        return actions.list_actions(project_id=project_id, session_id=session_id)

    def get_action(
        self, *, project_id: str, session_id: str, action_id: str
    ) -> AgentActionResponse:
        """Get one action and its current dispatch status."""
        return actions.get_action(project_id=project_id, session_id=session_id, action_id=action_id)

    async def execute_action(
        self,
        *,
        project_id: str,
        session_id: str,
        action_id: str,
        body: ExecuteAgentActionRequest,
        flow_service: FlowService,
        task_file_service: TaskFileService,
        username: str = "",
    ) -> AgentActionResponse:
        """Dispatch one authorized run-task action to the system workflow."""
        return await dispatch.execute_action(
            project_id=project_id,
            session_id=session_id,
            action_id=action_id,
            body=body,
            flow_service=flow_service,
            task_file_service=task_file_service,
            username=username,
        )
