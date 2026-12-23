"""Bridge between QDash's Agent chat and the Pi Agent Runtime.

``config`` holds where the runtime is and the credentials sent to it, ``payload``
the bodies a chat turn sends, ``catalog`` what the runtime offers a chat,
``runtime`` session state and turn control, ``context`` a chat's model context
(its size, a manual compaction, and a handoff), ``streaming`` the SSE relay of a
turn, and ``planner`` one-off turns in throwaway conversations.
"""

from qdash.api.services.agent.pi_chat.catalog import (
    available_chat_models,
    available_evaluation_models,
    skills,
    system_prompt,
)
from qdash.api.services.agent.pi_chat.config import (
    RUNTIME_URL,
    QDashAuth,
    runtime_headers,
    thinking_level,
)
from qdash.api.services.agent.pi_chat.context import (
    compact_runtime_context,
    default_chat_model,
    runtime_context,
    runtime_handoff,
)
from qdash.api.services.agent.pi_chat.payload import (
    approval_payload,
    request_payload,
    turn_start_payload,
    user_instructions,
)
from qdash.api.services.agent.pi_chat.planner import complete_once, thread_reply
from qdash.api.services.agent.pi_chat.runtime import (
    RUNTIME_TURN_UNKNOWN,
    SteerRefusedError,
    abort_runtime_turn,
    active_runtime_turn,
    delete_runtime_session_state,
    ensure_agent_session,
    fork_runtime_branch,
    remove_runtime_store,
    runtime_target,
    steer_runtime_status,
    steer_runtime_turn,
)
from qdash.api.services.agent.pi_chat.streaming import (
    TURN_BOUNDARY_UNKNOWN,
    TURN_NOT_FOUND,
    EvaluationRecorder,
    parse_sse,
    stream,
    stream_payload,
)

__all__ = [
    "RUNTIME_TURN_UNKNOWN",
    "RUNTIME_URL",
    "TURN_BOUNDARY_UNKNOWN",
    "TURN_NOT_FOUND",
    "EvaluationRecorder",
    "QDashAuth",
    "SteerRefusedError",
    "abort_runtime_turn",
    "active_runtime_turn",
    "approval_payload",
    "available_chat_models",
    "available_evaluation_models",
    "compact_runtime_context",
    "complete_once",
    "default_chat_model",
    "delete_runtime_session_state",
    "ensure_agent_session",
    "fork_runtime_branch",
    "parse_sse",
    "remove_runtime_store",
    "request_payload",
    "runtime_context",
    "runtime_handoff",
    "runtime_headers",
    "runtime_target",
    "skills",
    "steer_runtime_status",
    "steer_runtime_turn",
    "stream",
    "stream_payload",
    "system_prompt",
    "thinking_level",
    "thread_reply",
    "turn_start_payload",
    "user_instructions",
]
