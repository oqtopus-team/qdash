"""Forum router for QDash API."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Annotated, Any, cast

from fastapi import APIRouter, BackgroundTasks, Query, UploadFile, status
from fastapi.responses import FileResponse, StreamingResponse

from qdash.api.dependencies.aliases import AgentFeedbackForumServiceDep, ForumServiceDep
from qdash.api.lib.auth import BearerCredentialsDep
from qdash.api.lib.project import EditorProjectContextDep, OwnerProjectContextDep, ProjectContextDep
from qdash.api.lib.request_limits import MULTIPART_OVERHEAD_BYTES
from qdash.api.lib.sse import ClosingStreamingResponse, sse_event
from qdash.api.schemas.error import Detail
from qdash.api.schemas.forum import (
    AgentFeedbackCreate,
    AgentFeedbackPolicyResponse,
    AgentFeedbackPolicyUpdate,
    AgentFeedbackResponse,
    ForumAiReplyRequest,
    ForumCategoryCreate,
    ForumCategoryResponse,
    ForumCategoryUpdate,
    ForumImageUploadResponse,
    ForumLabelCreate,
    ForumLabelResponse,
    ForumLabelUpdate,
    ForumPostCreate,
    ForumPostFilterParams,
    ForumPostPaginationParams,
    ForumPostResponse,
    ForumPostUpdate,
    ListForumCategoriesResponse,
    ListForumLabelsResponse,
    ListForumPostsResponse,
)
from qdash.api.schemas.success import SuccessResponse
from qdash.api.services.agent import pi_chat
from qdash.api.services.forum import ForumService
from qdash.api.services.forum.media import MAX_IMAGE_SIZE

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

router = APIRouter()
public_router = APIRouter()
logger = logging.getLogger(__name__)


@router.get(
    "/forum/categories",
    summary="List forum categories",
    operation_id="listForumCategories",
    response_model=ListForumCategoriesResponse,
)
def list_forum_categories(
    ctx: ProjectContextDep,
    service: ForumServiceDep,
    include_archived: Annotated[
        bool,
        Query(description="Include archived categories"),
    ] = False,
) -> ListForumCategoriesResponse:
    """List forum categories for the active project."""
    return service.list_categories(project_id=ctx.project_id, include_archived=include_archived)


@router.post(
    "/forum/categories",
    summary="Create a forum category",
    operation_id="createForumCategory",
    response_model=ForumCategoryResponse,
    status_code=201,
)
def create_forum_category(
    body: ForumCategoryCreate,
    ctx: OwnerProjectContextDep,
    service: ForumServiceDep,
) -> ForumCategoryResponse:
    """Create a forum category. Only project owners can manage categories."""
    return service.create_category(
        project_id=ctx.project_id,
        key=body.key,
        name=body.name,
        description=body.description,
        color=body.color,
        icon=body.icon,
        sort_order=body.sort_order,
    )


@router.patch(
    "/forum/categories/{category_key}",
    summary="Update a forum category",
    operation_id="updateForumCategory",
    response_model=ForumCategoryResponse,
)
def update_forum_category(
    category_key: str,
    body: ForumCategoryUpdate,
    ctx: OwnerProjectContextDep,
    service: ForumServiceDep,
) -> ForumCategoryResponse:
    """Update a forum category. Only project owners can manage categories."""
    return service.update_category(
        project_id=ctx.project_id,
        key=category_key,
        name=body.name,
        description=body.description,
        color=body.color,
        icon=body.icon,
        sort_order=body.sort_order,
        is_archived=body.is_archived,
    )


@router.delete(
    "/forum/categories/{category_key}",
    summary="Archive a forum category",
    operation_id="deleteForumCategory",
    response_model=SuccessResponse,
)
def delete_forum_category(
    category_key: str,
    ctx: OwnerProjectContextDep,
    service: ForumServiceDep,
) -> SuccessResponse:
    """Archive a forum category. Existing threads keep their category key."""
    return service.delete_category(project_id=ctx.project_id, key=category_key)


@router.get(
    "/forum/labels",
    summary="List forum labels",
    operation_id="listForumLabels",
    response_model=ListForumLabelsResponse,
)
def list_forum_labels(
    ctx: ProjectContextDep,
    service: ForumServiceDep,
) -> ListForumLabelsResponse:
    """List forum labels for the active project."""
    return service.list_labels(project_id=ctx.project_id)


@router.post(
    "/forum/labels",
    summary="Create a forum label",
    operation_id="createForumLabel",
    response_model=ForumLabelResponse,
    status_code=201,
)
def create_forum_label(
    body: ForumLabelCreate,
    ctx: EditorProjectContextDep,
    service: ForumServiceDep,
) -> ForumLabelResponse:
    """Create a forum label. Only project owners and editors can manage labels; the key is server-generated."""
    return service.create_label(
        project_id=ctx.project_id,
        name=body.name,
        description=body.description,
        color=body.color,
    )


@router.patch(
    "/forum/labels/{label_key}",
    summary="Update a forum label",
    operation_id="updateForumLabel",
    response_model=ForumLabelResponse,
)
def update_forum_label(
    label_key: str,
    body: ForumLabelUpdate,
    ctx: EditorProjectContextDep,
    service: ForumServiceDep,
) -> ForumLabelResponse:
    """Update a forum label. Only project owners and editors can manage labels."""
    return service.update_label(
        project_id=ctx.project_id,
        key=label_key,
        name=body.name,
        description=body.description,
        color=body.color,
    )


@router.delete(
    "/forum/labels/{label_key}",
    summary="Delete a forum label",
    operation_id="deleteForumLabel",
    response_model=SuccessResponse,
)
def delete_forum_label(
    label_key: str,
    ctx: EditorProjectContextDep,
    service: ForumServiceDep,
) -> SuccessResponse:
    """Delete a forum label. Only project owners and editors can manage labels."""
    return service.delete_label(project_id=ctx.project_id, key=label_key)


@router.get(
    "/forum/posts",
    summary="List forum threads",
    operation_id="listForumPosts",
    response_model=ListForumPostsResponse,
)
def list_forum_posts(
    ctx: ProjectContextDep,
    service: ForumServiceDep,
    page: Annotated[ForumPostPaginationParams, Query()],
    filters: Annotated[ForumPostFilterParams, Query()],
) -> ListForumPostsResponse:
    """List root forum threads for the active project."""
    return service.list_posts(
        project_id=ctx.project_id,
        skip=page.skip,
        limit=page.limit,
        category=filters.category,
        label=filters.label,
        chip_id=filters.chip_id,
        target_type=filters.target_type,
        target_id=filters.target_id,
        cooldown_id=filters.cooldown_id,
        task_id=filters.task_id,
        number=filters.number,
        status=filters.status,
        source=filters.source,
        q=filters.q,
    )


@router.post(
    "/forum/posts",
    summary="Create a forum thread or reply",
    operation_id="createForumPost",
    response_model=ForumPostResponse,
    status_code=201,
)
def create_forum_post(
    body: ForumPostCreate,
    background_tasks: BackgroundTasks,
    ctx: ProjectContextDep,
    service: ForumServiceDep,
) -> ForumPostResponse:
    """Create a new project forum thread or reply."""
    return service.create_post(
        project_id=ctx.project_id,
        username=ctx.user.username,
        category=body.category,
        title=body.title,
        content=body.content,
        content_blocks=body.content_blocks,
        parent_id=body.parent_id,
        labels=body.labels,
        chip_id=body.chip_id,
        target_type=body.target_type,
        target_id=body.target_id,
        cooldown_id=body.cooldown_id,
        task_id=body.task_id,
        assignee_username=body.assignee_username,
        status=body.status,
        background_tasks=background_tasks,
    )


@router.get(
    "/forum/agent-feedback/policy",
    summary="Get your agent feedback policy",
    operation_id="getAgentFeedbackPolicy",
    response_model=AgentFeedbackPolicyResponse,
)
def get_agent_feedback_policy(
    ctx: ProjectContextDep,
    service: AgentFeedbackForumServiceDep,
) -> AgentFeedbackPolicyResponse:
    """Get whether the user's own agents may post feedback in the active project."""
    return service.policy(ctx.project_id, ctx.user.user_id)


@router.put(
    "/forum/agent-feedback/policy",
    summary="Update your agent feedback policy",
    operation_id="updateAgentFeedbackPolicy",
    response_model=AgentFeedbackPolicyResponse,
    responses={
        404: {
            "model": Detail,
            "description": "The user has no membership in the project to store it on",
        }
    },
)
def update_agent_feedback_policy(
    body: AgentFeedbackPolicyUpdate,
    ctx: ProjectContextDep,
    service: AgentFeedbackForumServiceDep,
) -> AgentFeedbackPolicyResponse:
    """Set whether the user's own agents may post feedback in the active project.

    Any member may set their own mode; it does not affect other members.
    """
    return service.update_policy(ctx.project_id, ctx.user.user_id, body.mode)


@router.post(
    "/forum/agent-feedback",
    summary="Record agent feedback as a forum thread",
    operation_id="createAgentFeedback",
    response_model=AgentFeedbackResponse,
    status_code=status.HTTP_201_CREATED,
    responses={
        403: {
            "model": Detail,
            "description": "The user turned feedback off, or did not approve this report",
        },
        429: {
            "model": Detail,
            "description": "Hourly or daily feedback limit of the user exceeded",
        },
    },
)
def create_agent_feedback(
    body: AgentFeedbackCreate,
    background_tasks: BackgroundTasks,
    ctx: ProjectContextDep,
    service: AgentFeedbackForumServiceDep,
    credentials: BearerCredentialsDep,
) -> AgentFeedbackResponse:
    """Record product feedback an agent reports as a forum thread authored by QDash.

    A report of a problem that already has an unresolved thread is added to that thread instead
    (`deduplicated`), without another notification.
    """
    return service.create(
        project_id=ctx.project_id,
        user_id=ctx.user.user_id,
        username=ctx.user.username,
        request=body,
        secrets=(credentials.credentials,),
        background_tasks=background_tasks,
    )


@router.get(
    "/forum/posts/{post_id}",
    summary="Get a forum post",
    operation_id="getForumPost",
    response_model=ForumPostResponse,
)
def get_forum_post(
    post_id: str,
    ctx: ProjectContextDep,
    service: ForumServiceDep,
) -> ForumPostResponse:
    """Get a forum post by ID."""
    return service.get_post(project_id=ctx.project_id, post_id=post_id)


@router.get(
    "/forum/posts/{post_id}/replies",
    summary="List forum replies",
    operation_id="getForumPostReplies",
    response_model=list[ForumPostResponse],
)
def get_forum_post_replies(
    post_id: str,
    ctx: ProjectContextDep,
    service: ForumServiceDep,
    skip: Annotated[int, Query(ge=0, description="Number of replies to skip")] = 0,
    limit: Annotated[int, Query(ge=1, le=200, description="Max replies to return")] = 100,
) -> list[ForumPostResponse]:
    """List replies for a forum thread."""
    return service.get_replies(project_id=ctx.project_id, post_id=post_id, skip=skip, limit=limit)


@router.post(
    "/forum/upload-image",
    summary="Upload an image for a forum post",
    operation_id="uploadForumImage",
    response_model=ForumImageUploadResponse,
    responses={400: {"description": "Unsupported image type or image exceeds the 5 MB limit"}},
    # Headroom over the image limit for multipart framing keeps a slightly larger image on
    # the service's 400; anything bigger is refused with 413 before it is read into memory.
    max_body_size=MAX_IMAGE_SIZE + MULTIPART_OVERHEAD_BYTES,
)
async def upload_forum_image(
    file: UploadFile,
    ctx: ProjectContextDep,
) -> ForumImageUploadResponse:
    """Upload an image to attach to a forum post. Returns the image URL."""
    data = await file.read()
    url = await asyncio.to_thread(ForumService.upload_image, data, file.content_type or "")
    return ForumImageUploadResponse(url=url)


@public_router.get(
    "/forum/images/{filename}",
    summary="Serve a forum image",
    include_in_schema=False,
)
def get_forum_image(filename: str) -> FileResponse:
    """Serve an uploaded forum image."""
    filepath, media_type = ForumService.get_image_path(filename)
    return FileResponse(filepath, media_type=media_type)


_FORUM_REPLY_INSTRUCTION = """\
You are replying inside a QDash forum thread of a quantum calibration team.
Answer the latest post as a reply: concise markdown, grounded in the thread and in
QDash data (use your tools when the question needs data that is not in the thread).
Do not repeat the thread or restate the question."""


@router.post("/forum/posts/{post_id}/ai-reply/stream", include_in_schema=False)
async def forum_ai_reply_stream(
    post_id: str,
    body: ForumAiReplyRequest,
    ctx: ProjectContextDep,
    service: ForumServiceDep,
    credentials: BearerCredentialsDep,
) -> StreamingResponse:
    """SSE endpoint that generates an AI reply in a forum thread."""

    async def event_generator() -> AsyncGenerator[str, None]:
        """Yield SSE-formatted events as the AI reply is generated."""
        from qdash.agent.config import load_agent_config

        config = load_agent_config()
        if not config.enabled:
            yield sse_event("error", {"step": "init", "detail": "Agent is not enabled"})
            return

        yield sse_event("status", {"step": "load_forum", "message": "Forumを読み込み中..."})
        await asyncio.sleep(0)

        ai_context = await asyncio.to_thread(
            service.build_ai_reply_context, project_id=ctx.project_id, post_id=post_id
        )
        if ai_context["root_doc"] is None:
            yield sse_event("error", {"step": "load_forum", "detail": "Forum post not found"})
            return

        yield sse_event("status", {"step": "build_history", "message": "スレッド履歴を構築中..."})
        await asyncio.sleep(0)

        conversation_history: list[dict[str, str]] = cast(
            "list[dict[str, str]]", ai_context["conversation_history"]
        )
        actual_root_id: str = cast("str", ai_context["actual_root_id"])
        conversation_history = ForumService.deduplicate_last_message(
            conversation_history,
            body.user_message,
        )

        clean_message = ForumService.strip_mention(body.user_message)
        if not clean_message:
            clean_message = "この Forum スレッドについてコメントしてください"
        logger.info("Forum AI reply: original=%r, clean=%r", body.user_message, clean_message)

        yield sse_event("status", {"step": "run_chat", "message": "AIが応答中..."})
        result: dict[str, Any] | None = None
        async for event in pi_chat.thread_reply(
            username=ctx.user.username,
            auth=pi_chat.QDashAuth(credentials.credentials, ctx.project_id),
            config=config,
            scope="forum",
            instruction=_FORUM_REPLY_INSTRUCTION,
            history=conversation_history,
            user_message=clean_message,
        ):
            if isinstance(event, dict):
                result = event
            else:
                yield event
        if result is None:
            # The runtime's error event has already been forwarded.
            return

        yield sse_event("status", {"step": "save_reply", "message": "返信を保存中..."})
        await asyncio.sleep(0)

        markdown_content = ForumService.format_ai_response_as_markdown(result)
        if markdown_content is None or markdown_content == "":
            yield sse_event(
                "error",
                {"step": "save_reply", "detail": "AIが空の応答を返しました"},
            )
            return

        saved_response = await asyncio.to_thread(
            service.save_ai_reply,
            project_id=ctx.project_id,
            parent_id=actual_root_id,
            content=markdown_content,
        )

        yield sse_event("status", {"step": "complete", "message": "完了"})
        yield sse_event("result", saved_response.model_dump(mode="json"))

    return ClosingStreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )


@router.patch(
    "/forum/posts/{post_id}",
    summary="Update a forum post",
    operation_id="updateForumPost",
    response_model=ForumPostResponse,
)
def update_forum_post(
    post_id: str,
    body: ForumPostUpdate,
    background_tasks: BackgroundTasks,
    ctx: ProjectContextDep,
    service: ForumServiceDep,
) -> ForumPostResponse:
    """Update a forum post, or update root-thread metadata as a project editor."""
    # Distinguish "content_blocks omitted" (leave unchanged) from "explicitly []"
    # (clear); the default_factory makes both look like [] on the model otherwise.
    content_blocks = body.content_blocks if "content_blocks" in body.model_fields_set else None
    update_target_context = bool(
        {"chip_id", "target_type", "target_id"}.intersection(body.model_fields_set)
    )
    update_cooldown_context = "cooldown_id" in body.model_fields_set
    update_assignee_context = "assignee_username" in body.model_fields_set
    update_status_context = "status" in body.model_fields_set
    return service.update_post(
        project_id=ctx.project_id,
        post_id=post_id,
        username=ctx.user.username,
        category=body.category,
        title=body.title,
        content=body.content,
        content_blocks=content_blocks,
        labels=body.labels,
        chip_id=body.chip_id,
        target_type=body.target_type,
        target_id=body.target_id,
        cooldown_id=body.cooldown_id,
        assignee_username=body.assignee_username,
        status=body.status,
        update_cooldown_context=update_cooldown_context,
        update_target_context=update_target_context,
        update_assignee_context=update_assignee_context,
        update_status_context=update_status_context,
        role=ctx.role,
        background_tasks=background_tasks,
    )


@router.delete(
    "/forum/posts/{post_id}",
    summary="Delete a forum post",
    operation_id="deleteForumPost",
    response_model=SuccessResponse,
)
def delete_forum_post(
    post_id: str,
    ctx: ProjectContextDep,
    service: ForumServiceDep,
) -> SuccessResponse:
    """Delete a forum post. Only the author can delete."""
    return service.delete_post(
        project_id=ctx.project_id,
        post_id=post_id,
        username=ctx.user.username,
        role=ctx.role,
    )


@router.patch(
    "/forum/posts/{post_id}/close",
    summary="Close a forum thread",
    operation_id="closeForumPost",
    response_model=SuccessResponse,
)
def close_forum_post(
    post_id: str,
    background_tasks: BackgroundTasks,
    ctx: ProjectContextDep,
    service: ForumServiceDep,
) -> SuccessResponse:
    """Close a forum thread. Only the author or project owner can close."""
    return service.close_post(
        project_id=ctx.project_id,
        post_id=post_id,
        username=ctx.user.username,
        role=ctx.role,
        background_tasks=background_tasks,
    )


@router.patch(
    "/forum/posts/{post_id}/reopen",
    summary="Reopen a forum thread",
    operation_id="reopenForumPost",
    response_model=SuccessResponse,
)
def reopen_forum_post(
    post_id: str,
    background_tasks: BackgroundTasks,
    ctx: ProjectContextDep,
    service: ForumServiceDep,
) -> SuccessResponse:
    """Reopen a forum thread. Only the author or project owner can reopen."""
    return service.reopen_post(
        project_id=ctx.project_id,
        post_id=post_id,
        username=ctx.user.username,
        role=ctx.role,
        background_tasks=background_tasks,
    )
