"""The opening message of a chat about one task result.

A task chat's first turn carries the result's whole context (its parameters, task
knowledge, past cases, and figures), because the Pi runtime has no separate
system-prompt channel for it. Kept free of I/O.
"""

from __future__ import annotations

import base64
import binascii
from typing import TYPE_CHECKING

from qdash.agent.prompts.models import TaskChatPromptOptions
from qdash.agent.prompts.task_chat import build_task_chat_prompt

if TYPE_CHECKING:
    from qdash.agent.config import AgentConfig
    from qdash.agent.contracts import TaskContextBundle
    from qdash.api.services.agent.chat_types import ImageAttachmentDict


# A task chat's opening message already holds the result, its parameters,
# task knowledge and figures. Without this, local models re-fetch all of it
# through tools before answering and run out of time or context.
_ANSWERING_GUIDANCE = """\
## How to answer

Everything about this result is already above: its parameters, the task \
knowledge, past cases and the attached figures. Answer from them first. Call a \
tool only when the question needs data that is not here, such as history, \
other qubits or other executions, and keep it to a few targeted calls. Do not \
re-fetch this result, its figures or its task knowledge."""


# Leading bytes of the raster formats a figure can be, checked in order.
_IMAGE_SIGNATURES: tuple[tuple[bytes, str], ...] = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
)


def _image_media_type(data: str) -> str:
    """The media type of base64 image bytes, read from their signature; PNG when unknown.

    Measured figures and task-knowledge figures may be PNG, JPEG, or WebP, and the
    model must be told the real format.
    """
    try:
        head = base64.b64decode(data[:24], validate=True)
    except (ValueError, binascii.Error):
        return "image/png"
    for signature, media_type in _IMAGE_SIGNATURES:
        if head.startswith(signature):
            return media_type
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    return "image/png"


def collect_task_figures(bundle: TaskContextBundle) -> list[ImageAttachmentDict]:
    """Flatten a task context's figures into Pi image attachments.

    Expected reference images come first, then the measured ones. Pi's
    ``ImageContent`` carries no alt text, so the prompt states the counts and the
    order instead.
    """
    experiment = bundle.experiment_images or (
        [(bundle.image_base64, "result figure")] if bundle.image_base64 not in (None, "") else []
    )
    return [
        {"data": data, "mimeType": _image_media_type(data)}
        for data, _alt in [*bundle.expected_images, *experiment]
        if data
    ]


def task_opening_context(
    *,
    bundle: TaskContextBundle,
    config: AgentConfig,
    language_instruction: str,
) -> str:
    """The context that opens a chat about one task result, up to the user's message.

    The system prompt body and the language instruction are folded into the
    first message, because the Pi runtime has no separate system-prompt
    channel for it. The text ends where the user's message goes: the runtime
    appends that message itself, after expanding a ``/skill:<name>`` command
    the user typed, so the command still starts the text it reads.
    """
    expected_count = len(bundle.expected_images)
    experiment_count = len(collect_task_figures(bundle)) - expected_count

    body = build_task_chat_prompt(
        TaskChatPromptOptions(
            context=bundle.context,
            language_instruction=language_instruction,
            has_expected_images=expected_count > 0,
            has_experiment_image=experiment_count > 0,
        )
    )

    image_note = (
        f"\n\n## Attached figures\n\n"
        f"{expected_count} expected reference figure(s) first, "
        f"then {experiment_count} figure(s) measured in this run."
        if expected_count or experiment_count
        else ""
    )
    return f"{body}{image_note}\n\n{_ANSWERING_GUIDANCE}\n\n## Your task\n\n"


def task_opening_message(
    *,
    bundle: TaskContextBundle,
    config: AgentConfig,
    user_message: str,
    language_instruction: str,
) -> str:
    """The first message of a chat about one task result, carrying its whole context.

    The model receives this text when the user's message is not a skill
    command; the runtime assembles it from :func:`task_opening_context` and
    the message.
    """
    context = task_opening_context(
        bundle=bundle, config=config, language_instruction=language_instruction
    )
    return f"{context}{user_message}"
