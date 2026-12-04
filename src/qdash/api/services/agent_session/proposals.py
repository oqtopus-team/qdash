"""Policy and history checks an action proposal must pass before it is authorized."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from fastapi import HTTPException, status

from qdash.api.services.agent_parameter_update import downstream_refusal
from qdash.api.services.agent_session import records
from qdash.api.services.agent_session.mappers import measurement_key
from qdash.api.services.agent_session.records import FINISHED_RUN_STATUSES
from qdash.api.services.agent_session_gate import given
from qdash.datamodel.agent_session import AgentActionDecision, AgentActionType
from qdash.dbmodel.agent_session import AgentActionDocument

if TYPE_CHECKING:
    from qdash.api.schemas.agent_session import SubmitAgentActionRequest
    from qdash.api.services.agent_parameter_update import CandidatesOf
    from qdash.dbmodel.agent_session import AgentSessionDocument


def policy_rejection(session: AgentSessionDocument, body: SubmitAgentActionRequest) -> str | None:
    """Why the session policy rejects the proposal, or None when it allows it."""
    if body.action_type not in session.policy.allowed_actions:
        return f"Action '{body.action_type.value}' is not allowed by the session policy"
    if body.action_type in (AgentActionType.REQUEST_HUMAN, AgentActionType.COMPLETE_SESSION):
        # Asking for a person or ending the session never needs measurement budget: a
        # session that used its last action can still be finished.
        return None
    if session.action_count >= session.policy.max_actions:
        return "Session action limit has been reached"
    if body.task_name not in session.policy.allowed_tasks:
        return f"Task '{body.task_name}' is not allowed by the session policy"

    disallowed_qids = sorted(set(body.qids) - set(session.policy.qids))
    if disallowed_qids:
        return f"Targets are outside the session scope: {', '.join(disallowed_qids)}"
    # Only a run_task reaches here: requests for a person and completions returned above.
    by_qubit = session.policy.allowed_tasks_by_qubit
    if by_qubit is not None:
        refused = [qid for qid in body.qids if body.task_name not in by_qubit.get(qid, [])]
        if refused:
            return (
                f"Task '{body.task_name}' is not allowed on {', '.join(refused)} by the "
                "session policy's allowed_tasks_by_qubit"
            )

    for name, value in body.parameter_overrides.items():
        bounds = session.policy.allowed_overrides.get(name)
        if bounds is None:
            return f"Parameter override '{name}' is not allowed"
        if not bounds.contains(value):
            return f"Parameter override '{name}' is outside the allowed bounds"
    return None


def qubit_round_rejection(
    project_id: str, session: AgentSessionDocument, body: SubmitAgentActionRequest
) -> str | None:
    """Why a run_task would exceed the session's per-qubit cap, across all its tasks.

    Counts the session's authorized run_task actions on each target qubit. The caller
    authorizes with a compare-and-set on the state version, so every action counted up to
    that version is read here.
    """
    cap = session.policy.max_rounds_per_qubit
    if cap is None or body.action_type != AgentActionType.RUN_TASK:
        return None
    actions = cast(
        "list[AgentActionDocument]",
        AgentActionDocument.find(
            {
                "project_id": project_id,
                "session_id": session.session_id,
                "action_type": AgentActionType.RUN_TASK.value,
                "decision": AgentActionDecision.AUTHORIZED.value,
            }
        ).run(),
    )
    for qid in dict.fromkeys(body.qids):
        used = sum(1 for action in actions if qid in action.qids)
        if used >= cap:
            return (
                f"Qubit {qid} already has {used} authorized run_task actions, the "
                "session's max_rounds_per_qubit"
            )
    return None


def checked_qubit_rounds(
    project_id: str, session: AgentSessionDocument, body: SubmitAgentActionRequest
) -> str | None:
    """The per-qubit rejection of a reviewed proposal; an autonomous one over the cap is refused.

    Like every refused autonomous step, the refusal (409) is not recorded and uses no budget.
    """
    rejection = qubit_round_rejection(project_id, session, body)
    if rejection is not None and body.autonomous:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=rejection)
    return rejection


def autonomous_step_refusal(
    project_id: str,
    session: AgentSessionDocument,
    body: SubmitAgentActionRequest,
    candidates_of: CandidatesOf,
) -> None:
    """Refuse an autonomous run_task the session's history does not allow now.

    The caller loaded ``session`` (which writes a pending action record first) and
    authorizes only with a compare-and-set on its state version, so the history read
    here holds every action counted up to that version, and a submission that lands in
    between makes the compare-and-set fail. Dispatch progress does not change the state
    version; ``execute_action`` checks the running measurements again when it dispatches.
    """
    actions = records.session_run_tasks(project_id, session.session_id)
    qid = body.qids[0] if body.qids else None
    key = measurement_key(body.task_name, qid, body.parameter_overrides)
    running = [
        action.action_id
        for action in actions
        if action.execution_status != "not_started"
        and action.execution_status not in FINISHED_RUN_STATUSES
    ]
    if running:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Action {', '.join(running)} of the session is still running; wait for "
                "its result before an autonomous step"
            ),
        )
    same = [
        action
        for action in actions
        if measurement_key(
            action.task_name,
            action.qids[0] if action.qids else None,
            action.parameter_overrides,
        )
        == key
    ]
    unstarted = [action for action in same if action.execution_status == "not_started"]
    if unstarted:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Action {unstarted[0].action_id} already proposes this measurement and "
                "was never dispatched; dispatch it instead of proposing it again"
            ),
        )
    rounds = sum(
        1 for action in actions if action.task_name == body.task_name and qid in action.qids
    )
    if rounds >= session.policy.max_rounds_per_target:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"{body.task_name} on {qid} already ran {rounds} times, the session's "
                "max_rounds_per_target"
            ),
        )
    finished = [action for action in same if action.execution_status in FINISHED_RUN_STATUSES]
    if finished and body.repeat_of_action_id not in {action.action_id for action in finished}:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Action {finished[-1].action_id} already ran this exact measurement; "
                "repeat it only with repeat_of_action_id naming a finished identical action"
            ),
        )
    if body.repeat_of_action_id is not None and not finished:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"repeat_of_action_id {body.repeat_of_action_id} is not a finished "
                "identical measurement of this session"
            ),
        )
    if given(body.task_name) and given(qid):
        waiting = downstream_refusal(
            session=session,
            actions=actions,
            task_name=body.task_name,
            qid=qid,
            candidates_of=candidates_of,
            evaluations_of=records.evaluations_of,
        )
        if given(waiting):
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=waiting)
