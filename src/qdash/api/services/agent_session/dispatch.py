"""Dispatch an authorized run_task action through the session's execution barrier.

``pass_execution_gate`` is looked up here at call time, which is where tests stand in a
racing pause or stop.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast
from uuid import uuid4

from fastapi import HTTPException, status
from pymongo import ReturnDocument

from qdash.api.services.agent_session.mappers import action_response, typed_overrides
from qdash.api.services.agent_session.records import (
    FINISHED_RUN_STATUSES,
    refresh_action_execution,
    session_run_tasks,
)
from qdash.api.services.agent_session_gate import (
    autonomous_session_refusal,
    given,
    load_agent_session,
    operation_refusal,
    pass_execution_gate,
    release_abandoned_reservations,
)
from qdash.api.services.catalog_task_run import resolve_catalog_task, run_catalog_task
from qdash.api.services.run_ledger import RunLedger
from qdash.common.utils.datetime import now
from qdash.datamodel.agent_session import AgentActionDecision, AgentActionType
from qdash.datamodel.calibration_session import CalibrationAdmission
from qdash.dbmodel.agent_session import AgentActionDocument

if TYPE_CHECKING:
    from qdash.api.schemas.agent_session import AgentActionResponse, ExecuteAgentActionRequest
    from qdash.api.services.flow import FlowService
    from qdash.api.services.task_file_service import TaskFileService
    from qdash.dbmodel.agent_session import AgentSessionDocument


def _dispatchable_action(project_id: str, session_id: str, action_id: str) -> AgentActionDocument:
    """The action to dispatch, refused unless it is an authorized run_task."""
    action = cast(
        "AgentActionDocument | None",
        AgentActionDocument.find_one(
            {"project_id": project_id, "session_id": session_id, "action_id": action_id}
        ).run(),
    )
    if action is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"Agent action {action_id} not found"
        )
    if action.decision != AgentActionDecision.AUTHORIZED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only authorized agent actions can be executed",
        )
    if action.action_type != AgentActionType.RUN_TASK:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only run_task actions can be dispatched",
        )
    return action


def _admitted_parent(session: AgentSessionDocument) -> str | None:
    """The calibration session the agent session was admitted to, or None."""
    if (
        given(session.calibration_session_id)
        and session.calibration_admission == CalibrationAdmission.ADMITTED
    ):
        return session.calibration_session_id
    return None


async def execute_action(
    *,
    project_id: str,
    session_id: str,
    action_id: str,
    body: ExecuteAgentActionRequest,
    flow_service: FlowService,
    task_file_service: TaskFileService,
    username: str = "",
) -> AgentActionResponse:
    """Dispatch one authorized run-task action to the system workflow.

    The action runs the way the Task Workbench runs a task: inputs from the
    current calibration state, the session's readout_duration from the task,
    and the same override checks. Outputs stay staged for the candidate gate.

    The action is reserved (``dispatching``, unconfirmed), then the session gate is
    passed, then the reservation is confirmed and the run is dispatched. A pause that
    wins the session first makes the gate refuse, and the reservation is released.

    An autonomous dispatch (``body.autonomous``) also needs the signed-in user to have
    created the ``auto`` session, and no other measurement of the session may be
    dispatching or running. That check reads the other actions after this one is
    reserved, so of two concurrent dispatches at least one sees the other and is refused.
    """
    release_abandoned_reservations(project_id, session_id)
    action = _dispatchable_action(project_id, session_id, action_id)
    if action.execution_status != "not_started":
        return action_response(action)
    if action.task_name is None or len(action.qids) != 1:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The initial agent dispatcher supports exactly one target qid",
        )

    session = load_agent_session(project_id, session_id)
    if body.autonomous:
        autonomous_session_refusal(session, username)
    operation_refusal(session)
    if body.reconfigure and not session.policy.allow_reconfigure:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Hardware reconfiguration is not allowed by the agent session policy",
        )

    task, backend_name = resolve_catalog_task(task_file_service, action.task_name, None)
    input_overrides = typed_overrides(task, action.parameter_overrides)

    token = str(uuid4())
    actions = AgentActionDocument.get_motor_collection()
    reserved = actions.find_one_and_update(
        {
            "project_id": project_id,
            "session_id": session_id,
            "action_id": action_id,
            "execution_status": "not_started",
        },
        {
            "$set": {
                "execution_status": "dispatching",
                "dispatch_token": token,
                "dispatch_confirmed": False,
                "dispatch_reserved_at": now(),
            }
        },
        return_document=ReturnDocument.AFTER,
    )
    if reserved is None:
        latest = AgentActionDocument.find_one(
            {"project_id": project_id, "session_id": session_id, "action_id": action_id}
        ).run()
        if latest is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Agent action not found"
            )
        return action_response(latest)

    reservation = {"action_id": action_id, "dispatch_token": token}

    def release() -> None:
        # Nothing was dispatched; the action stays authorized for a later dispatch.
        actions.update_one(
            {**reservation, "dispatch_confirmed": False},
            {
                "$set": {
                    "execution_status": "not_started",
                    "dispatch_token": None,
                    "dispatch_confirmed": None,
                    "dispatch_reserved_at": None,
                }
            },
        )

    if not pass_execution_gate(project_id, session_id):
        # Paused or ended after the reservation.
        release()
        current = load_agent_session(project_id, session_id)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Agent session is not active: {current.status.value}",
        )
    if body.autonomous:
        running = [
            other.action_id
            for other in session_run_tasks(project_id, session_id)
            if other.action_id != action_id
            and other.execution_status != "not_started"
            and other.execution_status not in FINISHED_RUN_STATUSES
        ]
        if running:
            release()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Action {', '.join(running)} of the session is being dispatched or "
                    "is still running; an autonomous step waits for its result"
                ),
            )
    confirmed = actions.find_one_and_update(
        {**reservation, "execution_status": "dispatching", "dispatch_confirmed": False},
        {"$set": {"dispatch_confirmed": True}},
        return_document=ReturnDocument.AFTER,
    )
    if confirmed is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The dispatch reservation was released as abandoned; retry the action",
        )

    run_claim = None
    try:
        identity = None
        admitted_parent = _admitted_parent(session)
        if admitted_parent is not None or session.records_runs:
            # The run of this dispatch, recorded before the launch so the worker stamps it:
            # in the calibration session the agent session was admitted to, or in none.
            # The agent session's gates above admitted it; the run only records it.
            run_claim, identity = RunLedger.begin_agent_action_run(
                project_id=project_id,
                calibration_session_id=admitted_parent,
                chip_id=session.chip_id,
                agent_session_id=session_id,
                action_id=action_id,
                requested_by=session.created_by,
                run_name=f"{action.task_name} on {action.qids[0]}",
            )
        operation = await run_catalog_task(
            flow_service=flow_service,
            task=task,
            backend_name=backend_name,
            chip_id=session.chip_id,
            qid=action.qids[0],
            username=session.created_by,
            project_id=project_id,
            input_overrides=input_overrides,
            run_overrides={},
            update_calibration_parameters=False,
            update_params=body.update_params,
            reconfigure=body.reconfigure,
            execution_name=f"agent:{action.task_name}",
            tags=[f"agent-session:{session_id}"],
            calibration_run=identity,
            # A session created alone before agent actions recorded runs keeps its
            # executions to itself: no run is recorded for them.
            ungrouped=identity is None,
        )
    except Exception as exc:
        if run_claim is not None:
            RunLedger.settle_agent_action_run(run_claim, error=exc)
        actions.update_one(
            reservation,
            {
                "$set": {
                    "execution_status": "failed",
                    "metadata.execution_error": str(exc),
                }
            },
        )
        raise

    if run_claim is not None:
        RunLedger.settle_agent_action_run(run_claim, dispatched=operation)
    queued: dict[str, Any] = {
        "execution_status": "queued",
        "operation_id": operation.flow_run_id,
    }
    if given(body.source_execution_id):
        # Provenance only: the run reads the current calibration state.
        queued["metadata.source_execution_id"] = body.source_execution_id
    actions.update_one(reservation, {"$set": queued})
    dispatched = AgentActionDocument.find_one({"action_id": action_id}).run()
    if dispatched is None:
        raise HTTPException(status_code=500, detail="Agent action record disappeared")
    return action_response(refresh_action_execution(dispatched))
