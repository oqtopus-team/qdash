"""The approved plan of a session: its hash, identity, binding, and QDash's record of it.

A session runs one approved plan. The first checkpoint binds its identity (``plan_binding``)
and every later checkpoint is reconciled against that binding and against the run_task
actions QDash itself recorded for the plan (``PlanHistory``).
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import TYPE_CHECKING, TypedDict, cast

from qdash.datamodel.agent_session import AgentActionType
from qdash.dbmodel.agent_session import AgentActionDocument

if TYPE_CHECKING:
    from qdash.api.schemas.agent_session import CreateAgentInterventionRequest
    from qdash.datamodel.agent_session import AgentPlanCheckpoint
    from qdash.dbmodel.agent_session import AgentSessionDocument


class PlanIdentity(TypedDict):
    """The fields that identify one approved plan and its bounds."""

    idempotency_prefix: str
    plan_hash: str
    qid: str
    source_execution_id: str | None
    max_node_executions: int
    max_node_visits: int | None
    max_pre_dispatch_retries: int
    commit_on_success: bool
    planner: str


class PlanBinding(TypedDict):
    """``AgentSessionDocument.plan_binding``: the plan and the history it has recorded."""

    identity: PlanIdentity
    node_path: list[str]
    planner_history_lengths: dict[str, int]
    intervention_id: str


def intervention_request_hash(body: CreateAgentInterventionRequest) -> str:
    """Hash of what a retry of an intervention request must repeat to reuse its key."""
    # A request without the autonomous flag hashes as it did before the flag existed, so a
    # retry of an older request still matches its record. The reported model is provenance,
    # not part of the request: a retry keeps the first record's model.
    exclude = {"model"} if body.autonomous else {"autonomous", "model"}
    payload = json.dumps(
        body.model_dump(mode="json", exclude=exclude), sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def plan_hash(checkpoint: AgentPlanCheckpoint) -> str:
    """Hash of the approved plan nodes, so a resumed run can prove it runs the same plan."""
    payload = json.dumps(
        [node.model_dump(mode="json") for node in checkpoint.nodes],
        sort_keys=True,
        separators=(",", ":"),
    )
    return f"sha256:{hashlib.sha256(payload.encode()).hexdigest()}"


# The action key suffix the plan runner uses for node ``index``, visit ``visit``
# (agent_runner._run_plan): ``{prefix}-node-{index}[-visit-{visit}]-action``.
_PLAN_ACTION_SUFFIX = re.compile(r"(\d+)(?:-visit-(\d+))?-action")


def plan_identity(checkpoint: AgentPlanCheckpoint) -> PlanIdentity:
    """The fields that identify one approved plan and its bounds; they never change."""
    return {
        "idempotency_prefix": checkpoint.idempotency_prefix,
        "plan_hash": plan_hash(checkpoint),
        "qid": checkpoint.qid,
        "source_execution_id": checkpoint.source_execution_id,
        "max_node_executions": checkpoint.max_node_executions,
        "max_node_visits": checkpoint.max_node_visits,
        "max_pre_dispatch_retries": checkpoint.max_pre_dispatch_retries,
        "commit_on_success": checkpoint.commit_on_success,
        "planner": checkpoint.planner,
    }


def plan_binding(checkpoint: AgentPlanCheckpoint, intervention_id: str) -> PlanBinding:
    """The session's record of its plan and the history its next checkpoint must extend."""
    return {
        "identity": plan_identity(checkpoint),
        "node_path": list(checkpoint.node_path),
        "planner_history_lengths": {
            node_id: len(history) for node_id, history in checkpoint.planner_history.items()
        },
        "intervention_id": intervention_id,
    }


class PlanHistory:
    """What QDash itself recorded of one plan: its run_task actions, by node and visit."""

    def __init__(self, checkpoint: AgentPlanCheckpoint, actions: list[AgentActionDocument]) -> None:
        """Attribute every run_task action of the session to a node visit of the plan."""
        self.visits: dict[str, int] = {}
        self.actions: dict[str, tuple[AgentActionDocument, int]] = {}
        self.errors: list[str] = []
        prefix = f"{checkpoint.idempotency_prefix}-node-"
        for action in actions:
            if action.action_type != AgentActionType.RUN_TASK:
                continue
            match = (
                _PLAN_ACTION_SUFFIX.fullmatch(action.idempotency_key[len(prefix) :])
                if action.idempotency_key.startswith(prefix)
                else None
            )
            if match is None:
                self.errors.append(
                    f"Action {action.action_id} ran outside plan {checkpoint.idempotency_prefix}"
                )
                continue
            index = int(match.group(1))
            visit = int(match.group(2) or 0)
            if index >= len(checkpoint.nodes):
                self.errors.append(f"Action {action.action_id} names plan node index {index}")
                continue
            node = checkpoint.nodes[index]
            if (
                action.task_name != node.task_name
                or action.qids != [checkpoint.qid]
                or not set(node.parameter_overrides) <= set(action.parameter_overrides)
            ):
                self.errors.append(
                    f"Action {action.action_id} does not match plan node {node.id} "
                    f"({node.task_name} on {checkpoint.qid})"
                )
                continue
            self.visits[node.id] = max(self.visits.get(node.id, 0), visit + 1)
            self.actions[action.action_id] = (action, index)

    @classmethod
    def load(cls, session: AgentSessionDocument, checkpoint: AgentPlanCheckpoint) -> PlanHistory:
        """Read the session's actions from QDash."""
        actions = cast(
            "list[AgentActionDocument]",
            AgentActionDocument.find(
                {
                    "project_id": session.project_id,
                    "session_id": session.session_id,
                    "action_type": AgentActionType.RUN_TASK.value,
                }
            ).run(),
        )
        return cls(checkpoint, actions)

    def node_visits(self, checkpoint: AgentPlanCheckpoint) -> dict[str, int]:
        """Visits per node: the larger of what the runner and QDash recorded."""
        return {
            node.id: max(checkpoint.visit_counts.get(node.id, 0), self.visits.get(node.id, 0))
            for node in checkpoint.nodes
        }

    def node_executions(self, checkpoint: AgentPlanCheckpoint) -> int:
        """Node executions so far: the larger of the runner's path and QDash's visits."""
        return max(len(checkpoint.node_path), sum(self.visits.values()))
