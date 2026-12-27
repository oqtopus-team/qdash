"""Launch a saved workflow or a single task as a run.

Every launch path the API offers records its run before the flow run is created, so the
worker can stamp the run (and its calibration session, if it has one) on every step
execution. The run joins the session the request names, or an automatic session when it names
none. A calibration spec launch does the same through its own router, which also
records decisions and the requested spec.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, TypeVar

from fastapi import HTTPException, status

from qdash.agent.config import load_agent_config
from qdash.api.schemas.flow import ExecuteFlowResponse
from qdash.api.services.run_ledger import run_request_hash
from qdash.api.services.run_ledger.ledger import RunLedger
from qdash.datamodel.run_triage import RunTriageConfig, RunTriageState

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from qdash.api.services.calibration_session.service import CalibrationSessionService
    from qdash.datamodel.run import RunIdentity, RunKind

# The validated request of one launch, as its ``validate`` callback returns it.
TPrepared = TypeVar("TPrepared")


async def launch_run(
    sessions: CalibrationSessionService,
    *,
    project_id: str,
    username: str,
    chip_id: str,
    kind: RunKind,
    run_name: str,
    request: dict[str, Any],
    calibration_session_id: str | None,
    idempotency_key: str | None,
    validate: Callable[[], TPrepared],
    dispatch: Callable[[TPrepared, RunIdentity | None], Awaitable[ExecuteFlowResponse]],
    preflight: Callable[[TPrepared], None] | None = None,
    session_name: str | None = None,
    triage: RunTriageConfig | None = None,
) -> ExecuteFlowResponse:
    """Record and launch one run, returning the launch response with its run and session.

    ``session_name`` names the automatic session a run without ``calibration_session_id``
    gets (a saved flow's ``@calibration_flow(session_name=...)``); a named session keeps
    its own name.

    A request whose chip QDash cannot tell before the launch (a saved flow with no
    ``chip_id`` parameter and no saved chip) cannot be recorded against one. Without
    ``calibration_session_id`` or ``idempotency_key`` it is launched without an identity, and
    the worker records its run on the chip it calibrates when it starts.
    With either, it is refused before anything is launched: neither the session nor the
    replay by key could be honored, and QDash never guesses the chip.

    ``preflight`` refuses a validated request before anything is recorded (see
    ``RunLedger.launch``); a run without a chip claims no hardware, so it is not checked.

    ``triage`` with ``enabled`` records a pending post-run Agent triage on the run. It needs
    the run recorded against a chip; otherwise the request is refused (400) before anything
    starts. It enters the request hash only when enabled, so a request without one hashes as
    it always did. A new or refused launch also needs the Agent enabled on this server; a
    retry that replays a run already recorded is answered whatever the Agent is now, since
    it starts nothing.
    """
    requested_triage = _requested_triage(triage, chip_id, run_name)
    if requested_triage is not None:
        request = {**request, "triage": requested_triage.model_dump(mode="json")}
    if not chip_id:
        if calibration_session_id is not None or idempotency_key is not None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"{run_name or 'This run'} names no chip (no chip_id parameter and no chip "
                    "saved with the flow), so QDash cannot record it in a calibration session "
                    "or replay it by idempotency key. Nothing was started. Pass "
                    "parameters.chip_id, or save the flow with a chip, to use "
                    "calibration_session_id or idempotency_key."
                ),
            )
        validated = validate()
        return await dispatch(validated, None)

    recorded = await RunLedger(sessions).launch(
        project_id=project_id,
        username=username,
        chip_id=chip_id,
        kind=kind,
        run_name=run_name,
        request_hash=run_request_hash(kind, chip_id, request),
        calibration_session_id=calibration_session_id,
        idempotency_key=idempotency_key,
        validate=validate,
        dispatch=dispatch,
        response=lambda _validated, dispatched: dispatched.model_dump(mode="json"),
        preflight=_with_agent_check(preflight) if requested_triage is not None else preflight,
        session_name=session_name,
        triage=(
            RunTriageState(config=requested_triage, triggered_by=username)
            if requested_triage is not None
            else None
        ),
    )
    return ExecuteFlowResponse.model_validate(
        {
            **recorded.response,
            "calibration_session_id": recorded.calibration_session_id,
            "calibration_run_id": recorded.run_id,
            "replayed": recorded.replayed,
        }
    )


def _requested_triage(
    triage: RunTriageConfig | None, chip_id: str, run_name: str
) -> RunTriageConfig | None:
    """The enabled triage of a launch, refused (400) when it cannot be honored."""
    if triage is None or not triage.enabled:
        return None
    if not chip_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"{run_name or 'This run'} names no chip, so QDash cannot record the run it "
                "would triage. Nothing was started. Pass parameters.chip_id, or launch "
                "without triage."
            ),
        )
    return triage


def _with_agent_check(
    preflight: Callable[[TPrepared], None] | None,
) -> Callable[[TPrepared], None]:
    """``preflight``, refusing first (400) when the Agent is disabled.

    A preflight runs only for a launch that may start something (see ``RunLedger.launch``),
    so a replay of a recorded run is never refused for the Agent's current state.
    """

    def checked(prepared: TPrepared) -> None:
        if not load_agent_config().enabled:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    "Post-run Agent triage needs the Agent, which is disabled on this server. "
                    "Nothing was started. Launch without triage, or enable the Agent."
                ),
            )
        if preflight is not None:
            preflight(prepared)

    return checked
