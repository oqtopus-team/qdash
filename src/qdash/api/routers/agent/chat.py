"""Agent chat routes: configuration, turns (general and about a task result), and turn control."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Annotated

import httpx
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response, StreamingResponse

from qdash.agent.config import (
    AgentConfig,
    NoChatModelAvailableError,
    available_chat_models,
    available_evaluation_models,
    load_agent_config,
    select_chat_model,
)
from qdash.agent.contracts import (
    ChatActiveRequest,
    ChatActiveResponse,
    ChatRequest,
    ChatSteerRequest,
    ChatSteerResponse,
    ChatSteerStatusRequest,
    ChatStopRequest,
    ChatStopResponse,
    TaskContextBundle,
)
from qdash.agent.prompts.task_chat import build_language_instruction
from qdash.agent.runtime import AgentRuntime
from qdash.api.dependencies import get_agent_investigation_service, get_agent_runtime
from qdash.api.dependencies.aliases import EvaluationServiceDep
from qdash.api.lib.auth import BearerCredentialsDep, CurrentUserDep
from qdash.api.lib.project import (
    ProjectContext,
    get_project_context,
    get_project_id_from_header,
)
from qdash.api.lib.sse import ClosingStreamingResponse, sse_event
from qdash.api.schemas.agent_config import AgentConfigResponse
from qdash.api.services.agent import pi_chat
from qdash.api.services.agent.chat import turn_runs as chat_turn_runs
from qdash.api.services.agent.chat.runtime_target import ChatUnavailableError, RuntimeTarget
from qdash.api.services.agent.chat.turns import request_turn_stop
from qdash.api.services.agent.evaluation import ChatTurnRefusedError
from qdash.api.services.agent.investigation_service import (
    AgentInvestigationService,
    InvestigationNotFoundError,
)
from qdash.datamodel.task_knowledge import get_task_knowledge

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from qdash.api.services.agent.chat.types import JsonObject

router = APIRouter()
public_router = APIRouter()
logger = logging.getLogger(__name__)


async def _runtime_target(username: str, session_id: str) -> RuntimeTarget:
    """Where the runtime keeps the user's chat, from its stored session; never from the request."""
    try:
        return await pi_chat.runtime_target(username, session_id)
    except ChatUnavailableError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


async def _available_chat_models(config: AgentConfig) -> set[tuple[str, str]] | None:
    """The chat models the runtime has credentials for, or ``None`` when it cannot say.

    When the runtime cannot be asked, every configured model is kept: the chat then
    reports the runtime's own error instead of an empty model menu.
    """
    if not config.chat_models:
        return None
    try:
        return await pi_chat.available_chat_models()
    except Exception as exc:
        logger.warning("chat model availability unavailable: %s", exc)
        return None


async def _available_evaluation_models(config: AgentConfig) -> set[tuple[str, str]] | None:
    """The evaluation models the runtime has credentials for, or ``None`` when it cannot say.

    As for chat models, every configured model is kept when the runtime cannot be asked
    or predates evaluation model availability.
    """
    if not config.evaluation_models:
        return None
    try:
        return await pi_chat.available_evaluation_models()
    except Exception as exc:
        logger.warning("evaluation model availability unavailable: %s", exc)
        return None


async def _config_with_chat_model(config: AgentConfig, request: ChatRequest) -> AgentConfig:
    """Resolve the planner for a general chat into ``config.model``.

    A chat without a choice runs the first chat model whose credential is set, the one
    the chat menus offer as the default.
    """
    override = request.chat_model_override
    available = None if override is not None else await _available_chat_models(config)
    return config.model_copy(update={"model": select_chat_model(config, override, available)})


@router.get(
    "/config",
    summary="Get Agent configuration",
    operation_id="getAgentConfig",
)
async def get_agent_config() -> AgentConfigResponse:
    """Get Agent configuration for the metrics assistant.

    Retrieves the Agent configuration from YAML, including:
    - enabled: Whether Agent is enabled
    - chat_models: The planner models the UI offers
    - evaluation_models: The calibration evaluation models the UI offers

    Returns
    -------
    AgentConfigResponse
        Agent configuration

    """
    config = load_agent_config()
    update: dict[str, object] = {}
    available, available_evaluation = await asyncio.gather(
        _available_chat_models(config), _available_evaluation_models(config)
    )
    if available is not None:
        # Only models the runtime has a credential for are offered, in declared order;
        # the first of them is the default a chat without a choice runs.
        models = available_chat_models(config, available)
        update["chat_models"] = models
        update["model"] = models[0] if models else None
    if available_evaluation is not None:
        # The first available evaluation model is the default the evaluation dialog offers.
        update["evaluation_models"] = available_evaluation_models(config, available_evaluation)
    return AgentConfigResponse.model_validate(dict(config) | update)


@public_router.get("/expected-image", include_in_schema=False)
def get_expected_image(task_name: str, index: int) -> Response:
    """Serve a reference/expected figure of a task's knowledge by index."""
    knowledge = get_task_knowledge(task_name)
    if not knowledge or index < 0 or index >= len(knowledge.figures):
        raise HTTPException(status_code=404, detail="Image not found")
    loaded = knowledge.load_figure(knowledge.figures[index].path)
    if loaded is None:
        raise HTTPException(status_code=404, detail="Image file not found")
    data, mime = loaded
    return Response(content=data, media_type=mime)


@router.post("/chat/stop", include_in_schema=False)
async def chat_stop(
    request: ChatStopRequest,
    current_user: CurrentUserDep,
) -> ChatStopResponse:
    """Stop the turn running for a chat session.

    Closing the SSE stream alone does not cancel the runtime's turn, so the
    chat's Stop button calls this explicitly. It stops only this chat's turn,
    never one of another branch that shares its store.
    """
    try:
        target = await pi_chat.runtime_target(current_user.username, request.session_id)
    except ChatUnavailableError:
        return ChatStopResponse(stopped=False)
    # Noted before the runtime stops it, so the turn's recorded end says stopped, not failed.
    chat_turn_runs.note_stop(current_user.username, request.session_id, request.turn_request_id)
    try:
        await asyncio.to_thread(
            request_turn_stop,
            current_user.username,
            request.session_id,
            request.turn_request_id,
        )
    except Exception:
        logger.warning("Could not note the stop of session %s", request.session_id, exc_info=True)
    outcome = await pi_chat.abort_runtime_turn(
        current_user.username,
        request.session_id,
        target,
        turn_request_id=request.turn_request_id,
    )
    return ChatStopResponse(stopped=outcome == "stopped")


@router.post("/chat/active", include_in_schema=False)
async def chat_active(
    request: ChatActiveRequest,
    current_user: CurrentUserDep,
    credentials: BearerCredentialsDep,
    project_id: Annotated[str | None, Depends(get_project_id_from_header)],
) -> ChatActiveResponse:
    """Which turn runs a chat session now, so another window can follow it.

    Read-only: it never sends a message or starts a run. Only the current user's
    own chat is looked up, and the turn is named only in the project it was sent
    from; the window then reattaches with that request ID, which submits nothing.
    """
    try:
        target = await pi_chat.runtime_target(current_user.username, request.session_id)
    except ChatUnavailableError as exc:
        # A chat that is gone runs nothing; one still being created or cleaned up may.
        if exc.status_code == 404:
            return ChatActiveResponse(running=False)
        return ChatActiveResponse(running=False, unavailable=True)
    auth = pi_chat.QDashAuth(
        access_token=credentials.credentials,
        project_id=project_id or current_user.default_project_id,
    )
    result = await pi_chat.active_runtime_turn(
        current_user.username, request.session_id, auth=auth, target=target
    )
    return ChatActiveResponse.model_validate(result)


@router.post("/chat/steer", include_in_schema=False)
async def chat_steer(
    request: ChatSteerRequest,
    current_user: CurrentUserDep,
    credentials: BearerCredentialsDep,
    project_id: Annotated[str | None, Depends(get_project_id_from_header)],
) -> ChatSteerResponse:
    """Send a message to the answer being written for a chat session.

    The running turn reads it after its current step, without starting a new
    one. It reaches only the current user's own running turn, in the same
    project; ``rejected`` means nothing was running and the message should be
    sent as a new one.
    """
    auth = pi_chat.QDashAuth(
        access_token=credentials.credentials,
        project_id=project_id or current_user.default_project_id,
    )
    target = await _runtime_target(current_user.username, request.session_id)
    try:
        result = await pi_chat.steer_runtime_turn(
            current_user.username,
            request.session_id,
            request_id=request.request_id,
            turn_request_id=request.turn_request_id,
            message=request.message,
            auth=auth,
            target=target,
        )
    except pi_chat.SteerRefusedError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    except (httpx.HTTPError, RuntimeError) as exc:
        logger.warning("Could not steer Pi turn for session %s", request.session_id, exc_info=True)
        raise HTTPException(status_code=502, detail="The Agent runtime is not reachable") from exc
    return ChatSteerResponse(**result)


@router.post("/chat/steer/status", include_in_schema=False)
async def chat_steer_status(
    request: ChatSteerStatusRequest,
    current_user: CurrentUserDep,
    credentials: BearerCredentialsDep,
    project_id: Annotated[str | None, Depends(get_project_id_from_header)],
) -> ChatSteerResponse:
    """Where a message sent while an answer was written stands, without sending it.

    Read-only: it never sends the message or starts a run. The chat asks after
    its stream ended before it saw where the message landed. ``not_found`` means
    it was never admitted, and a request with the same ID will not be admitted
    later; a steer from another project is refused.
    """
    auth = pi_chat.QDashAuth(
        access_token=credentials.credentials,
        project_id=project_id or current_user.default_project_id,
    )
    target = await _runtime_target(current_user.username, request.session_id)
    try:
        result = await pi_chat.steer_runtime_status(
            current_user.username,
            request.session_id,
            request_id=request.request_id,
            auth=auth,
            target=target,
        )
    except pi_chat.SteerRefusedError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    except (httpx.HTTPError, RuntimeError) as exc:
        logger.warning("Could not read a steer for session %s", request.session_id, exc_info=True)
        raise HTTPException(status_code=502, detail="The Agent runtime is not reachable") from exc
    return ChatSteerResponse(**result)


def _figures_status(bundle: TaskContextBundle) -> str | None:
    """Status line for the figures a task chat opens with."""
    has_experiment = bool(bundle.image_base64)
    num_expected = len(bundle.expected_images)
    if has_experiment and num_expected > 0:
        return f"実験結果画像と参照画像{num_expected}枚をAIに送信中..."
    if has_experiment:
        return "実験結果画像をAIに送信中..."
    if num_expected > 0:
        return f"参照画像{num_expected}枚をAIに送信中..."
    return None


@router.post("/chat/stream", include_in_schema=False)
async def chat_stream(
    request: ChatRequest,
    current_user: CurrentUserDep,
    agent_runtime: Annotated[AgentRuntime, Depends(get_agent_runtime)],
    credentials: BearerCredentialsDep,
    project_id: Annotated[str | None, Depends(get_project_id_from_header)],
    evaluation_service: EvaluationServiceDep,
    investigation_service: Annotated[
        AgentInvestigationService, Depends(get_agent_investigation_service)
    ],
) -> StreamingResponse:
    """SSE streaming chat endpoint.

    A chat is about one task result when ``task`` is set: its first turn then
    opens with the result's context and figures. With ``investigation`` its
    first turn opens with a failed execution's logs, loaded from the user's
    project, and the source the assistant can read. Otherwise it is a general
    chat, optionally scoped by chip_id/qid.
    """
    # Refused here, before streaming, for a branch still being created or a deleted chat.
    target = (
        await _runtime_target(current_user.username, request.session_id)
        if request.session_id is not None and request.session_id != ""
        else None
    )
    investigation_message: str | None = None
    # A continue adds no message: the conversation already holds its opening context.
    # A reattach sends nothing at all.
    if request.investigation is not None and not request.continue_run and not request.reattach:
        if request.task is not None:
            raise HTTPException(
                status_code=400, detail="A chat cannot set both task and investigation"
            )
        # The logs come from the project the user may read, checked before streaming.
        ctx: ProjectContext = await asyncio.to_thread(get_project_context, current_user, project_id)
        try:
            investigation = await asyncio.to_thread(
                investigation_service.build,
                project_id=ctx.project_id,
                target=request.investigation,
                user_message=request.message,
                language_instruction=build_language_instruction(load_agent_config()),
            )
        except InvestigationNotFoundError as exc:
            raise HTTPException(
                status_code=404, detail=f"Execution {exc} not found in this project"
            ) from exc
        investigation_message = investigation.opening_message
    # A task chat reads the result, its qubit and its history from one project only, the
    # one the user may read, checked before streaming; a chip or qubit ID of another
    # project never leaks into the context.
    task_project_id: str | None = None
    if request.task is not None and not request.continue_run and not request.reattach:
        task_ctx: ProjectContext = await asyncio.to_thread(
            get_project_context, current_user, project_id
        )
        task_project_id = task_ctx.project_id

    async def event_generator(request: ChatRequest) -> AsyncGenerator[str, None]:
        config = load_agent_config()
        if not config.enabled:
            yield sse_event("error", {"step": "init", "detail": "Agent is not enabled"})
            return
        try:
            chat_config = await _config_with_chat_model(config, request)
        except NoChatModelAvailableError as exc:
            yield sse_event("error", {"step": "init", "detail": str(exc)})
            return

        task_bundle = None
        images_sent: JsonObject | None = None
        if request.task is not None and task_project_id is not None and not request.reattach:
            yield sse_event(
                "status",
                {"step": "build_context", "message": "タスク結果のコンテキストを構築中..."},
            )
            await asyncio.sleep(0)
            task_bundle = agent_runtime.build_task_context(
                project_id=task_project_id,
                task_name=request.task.task_name,
                chip_id=request.task.chip_id,
                qid=request.task.qid,
                task_id=request.task.task_id,
                image_base64=request.image_base64,
                config=chat_config,
            )
            img_msg = _figures_status(task_bundle)
            if img_msg is not None:
                yield sse_event("status", {"step": "load_images", "message": img_msg})
                await asyncio.sleep(0)
            images_sent = AgentRuntime.build_images_sent_metadata(
                task_bundle.image_base64,
                task_bundle.figure_paths,
                task_bundle.expected_images,
                request.task.task_name,
                task_bundle.experiment_images,
            )

        effective_project = project_id or current_user.default_project_id
        # The planner's own qcal_evaluate calls are kept as evaluations
        # (trigger "chat"), so every model judgement is on one ledger. The turn's
        # first request stores the project, planner model and task it was sent
        # with; every later request of the turn (a retry, or a reattach replaying
        # it) files the turn's evaluations under that record, never under what it
        # says itself. Each call is named by its result's durable entry, so a call
        # two streams of the turn both saw is stored once.
        recorder = None
        if effective_project is not None and effective_project != "":
            try:
                recorder = await asyncio.to_thread(
                    evaluation_service.chat_turn_recorder,
                    project_id=effective_project,
                    username=current_user.username,
                    session_id=request.session_id,
                    request_id=request.request_id,
                    planner_model=f"{chat_config.model.provider}/{chat_config.model.name}",
                    task_id=request.task.task_id if request.task else None,
                    reattach=request.reattach,
                )
            except ChatTurnRefusedError as exc:
                yield sse_event(
                    "error", {"step": "init", "detail": exc.detail, "code": "wrong_project"}
                )
                return
            except Exception:
                # The chat still answers; what it evaluates is not filed, as its
                # provenance could not be stored.
                logger.exception("Could not store the chat turn of session %s", request.session_id)
        async for event in pi_chat.stream(
            request,
            chat_config,
            username=current_user.username,
            auth=pi_chat.QDashAuth(
                access_token=credentials.credentials,
                project_id=effective_project,
            ),
            task=task_bundle,
            images_sent=images_sent,
            recorder=recorder,
            opening_message=investigation_message,
            target=target,
        ):
            yield event

    async def turn_running() -> bool | None:
        """Whether the runtime runs a turn of this chat now (read-only).

        None: the runtime could not say, so a turn may still run.
        """
        if request.session_id is None or request.session_id == "":
            return False
        active = await pi_chat.active_runtime_turn(
            current_user.username,
            request.session_id,
            auth=pi_chat.QDashAuth(
                access_token=credentials.credentials,
                project_id=project_id or current_user.default_project_id,
            ),
            target=target,
        )
        if "unavailable" in active:
            return None
        return active["running"]

    # The turn's stream runs in the API apart from this response: closing it, or every
    # window, never ends the turn or what the server records of it; it only ends the
    # response's subscription, at once.
    return ClosingStreamingResponse(
        chat_turn_runs.stream_turn(
            request,
            username=current_user.username,
            project_id=project_id or current_user.default_project_id,
            source=event_generator,
            turn_running=turn_running,
        ),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )
