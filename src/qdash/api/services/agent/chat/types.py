"""Typed shapes of the chat transcript and of the Pi Agent Runtime bridge.

These ``TypedDict`` types describe JSON that leaves the API exactly as written: the
trace steps and answer payloads stored in a chat session (camelCase keys, as the
page stores them; see ``TraceStep`` in ``ui/src/types/agentChat.ts``) and the bodies
sent to and read back from the runtime. They only type existing dicts; key order
and omitted optional keys stay as the code that builds them writes them.

JSON the API has not validated (SSE event data, runtime replies, UI block payloads)
is typed ``JsonObject`` and checked field by field where it is read.
"""

from __future__ import annotations

from typing import Any, Literal, NotRequired, Required, TypedDict

JsonObject = dict[str, Any]
"""A JSON object whose fields the code has not validated yet."""

# ---------------------------------------------------------------------------
# Trace steps
# ---------------------------------------------------------------------------

ToolStatus = Literal["drafting", "running", "done", "error", "cancelled"]
ClassificationOutcome = Literal["classified", "ambiguous", "failed"]


class ToolEvaluationDict(TypedDict):
    """What an evaluation tool sent its model (``ToolEvaluation``)."""

    prompt: str
    model: NotRequired[str]
    fallback: NotRequired[Literal[True]]
    runId: NotRequired[str]
    evaluationId: NotRequired[str]


class RankedCategoryDict(TypedDict):
    category: str
    probability: float


class ToolClassificationDict(TypedDict):
    """What the classifier decided (``ToolClassification``)."""

    classifier: str
    outcome: ClassificationOutcome
    category: NotRequired[str]
    probability: NotRequired[float]
    margin: NotRequired[float]
    probabilities: NotRequired[list[RankedCategoryDict]]
    reason: NotRequired[str]


class ThinkingStepDict(TypedDict):
    kind: Literal["thinking"]
    text: str
    startedAt: int
    endedAt: NotRequired[int]


class TextStepDict(TypedDict):
    kind: Literal["text"]
    text: str


class ToolCallDict(TypedDict):
    """The fields a ``tool_start`` event sets on a call, drafted before or not."""

    id: str
    tool: str
    label: str
    status: ToolStatus
    # Whatever JSON the model passed, or its truncated text once stored.
    args: NotRequired[Any]


class CodemodeCallDict(TypedDict):
    """One tool call a Code Mode script made (``CodemodeCall``)."""

    name: str
    status: str
    durationMs: NotRequired[int]
    error: NotRequired[str]


class ToolStepDict(ToolCallDict):
    kind: Literal["tool"]
    startedAt: int
    endedAt: NotRequired[int]
    interrupted: NotRequired[Literal[True]]
    # Arguments written so far by JSON path, and the call's index in the model's message.
    draft: NotRequired[dict[str, str]]
    draftIndex: NotRequired[int | None]
    output: NotRequired[str]
    exitCode: NotRequired[float]
    figures: NotRequired[list[str]]
    evaluation: NotRequired[ToolEvaluationDict]
    classification: NotRequired[ToolClassificationDict]
    codemodeCalls: NotRequired[list[CodemodeCallDict]]
    # The script's true counts, present only when ``codemodeCalls`` was capped.
    codemodeCallsTotal: NotRequired[int]
    codemodeCallsFailed: NotRequired[int]


Step = ThinkingStepDict | TextStepDict | ToolStepDict


class TraceDict(TypedDict):
    """The steps stored with an answer (``ChatTrace``)."""

    steps: list[Step]
    durationMs: int


# ---------------------------------------------------------------------------
# Stored answers
# ---------------------------------------------------------------------------


class TextBlockDict(TypedDict):
    type: Literal["text"]
    content: str
    chart: None


# A ``ui`` block is relayed as the runtime sent it.
ContentBlock = TextBlockDict | JsonObject


class BlocksResultDict(TypedDict):
    """An answer's blocks when the result carried none of its own (``resultToBlocks``)."""

    blocks: list[ContentBlock]
    assessment: None


class UnfinishedAnswerDict(TypedDict):
    """The answer so far of a turn that did not finish, with how it stands."""

    blocks: list[ContentBlock]
    assessment: None
    stopped: NotRequired[Literal[True]]
    in_progress: NotRequired[Literal[True]]
    interrupted: NotRequired[Literal[True]]


# ---------------------------------------------------------------------------
# Runtime bridge
# ---------------------------------------------------------------------------

SteerStatus = Literal["queued", "applied", "withdrawn", "rejected", "not_found"]


class RuntimeTargetPayload(TypedDict):
    """The runtime request fields naming where a chat lives."""

    store_session_id: str
    store_conversation_id: NotRequired[str]
    store_generation: NotRequired[str]


class RuntimeModelRef(TypedDict):
    provider: str
    name: str


class ImageAttachmentDict(TypedDict):
    """A Pi ``ImageContent`` attachment."""

    data: str
    mimeType: str


class ChatTurnStartDict(TypedDict):
    index: int
    digest: str


class ApprovalPayload(TypedDict, total=False):
    approval: JsonObject


# The body of one ``POST /chat`` turn to the runtime. Functional syntax, because one
# of its keys (``continue``) is a Python keyword.
RuntimeChatPayload = TypedDict(
    "RuntimeChatPayload",
    {
        "owner_id": Required[str],
        "conversation_id": Required[str | None],
        "request_id": Required[str | None],
        "message": Required[str],
        "model": Required[RuntimeModelRef],
        "thinking_level": Required[str | None],
        "store_session_id": str,
        "store_conversation_id": str,
        "store_generation": str,
        "user_instructions": str,
        "page_context": JsonObject,
        "images": list[ImageAttachmentDict],
        "approval": JsonObject,
        # Continue the run that ended without an answer; watch a running turn again.
        "continue": Literal[True],
        "reattach": Literal[True],
        "turn_start": ChatTurnStartDict,
        # Offer no QDash write tool this turn (a read-only post-run triage).
        "read_only": Literal[True],
        "initial_message": str,
        "initial_context": str,
        "initial_images": list[ImageAttachmentDict],
    },
    total=False,
)


class SteerRequestPayload(TypedDict):
    """The body of ``POST /chat/steer`` and ``/chat/steer/status``."""

    owner_id: str
    conversation_id: str
    request_id: str
    turn_request_id: NotRequired[str]
    message: NotRequired[str]
    store_session_id: str
    store_conversation_id: NotRequired[str]
    store_generation: NotRequired[str]


class SteerResultDict(TypedDict):
    """Where a steer stands, as ``ChatSteerResponse`` reports it."""

    status: SteerStatus
    reason: str | None
    entry_id: str | None


class IdleRuntimeTurnDict(TypedDict):
    """The runtime answered that no turn of the chat runs."""

    running: Literal[False]


class UnavailableRuntimeTurnDict(TypedDict):
    """The runtime could not say whether a turn runs; one may still run."""

    running: Literal[False]
    unavailable: Literal[True]


class OtherProjectRuntimeTurnDict(TypedDict):
    """A turn runs, sent from another project, so it is not named."""

    running: Literal[True]
    other_project: Literal[True]


class RunningRuntimeTurnDict(TypedDict):
    running: Literal[True]
    turn_request_id: str
    continuing: bool
    turn_start: ChatTurnStartDict | None
    started_at: int | None


ActiveRuntimeTurnDict = (
    IdleRuntimeTurnDict
    | UnavailableRuntimeTurnDict
    | OtherProjectRuntimeTurnDict
    | RunningRuntimeTurnDict
)
