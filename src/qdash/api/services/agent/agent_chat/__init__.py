"""Persisted agent chat sessions and where their runtime state lives.

A chat session names where its runtime state lives: the store (one SQLite file
and one workspace per owner and store session) and its conversation there. A
chat that was never branched uses its own session ID and the root. A branch
uses the store of the chat it was branched from and the conversation the
runtime forked. Only this package sets those fields; no client request can.

A store is removed with the last session that uses it. Two lifecycles keep that
count honest when a request fails halfway: pending branches (``branching``) and
tombstones of deleted chats (``removal``). Removing a store runs under a
teardown lease and names the store's generation (``store``).
"""

from qdash.api.services.agent.agent_chat.branching import (
    BRANCH_LEASE,
    BranchRefusedError,
    ForkedBranch,
    ForkRuntime,
    ForkSettledError,
)
from qdash.api.services.agent.agent_chat.merge import merge_saved_messages
from qdash.api.services.agent.agent_chat.removal import ReleaseStore, StopChat, StopOutcome
from qdash.api.services.agent.agent_chat.runtime_target import (
    ChatUnavailableError,
    RuntimeTarget,
    resolve_runtime_target,
    runtime_target,
)
from qdash.api.services.agent.agent_chat.service import AgentChatSessionService
from qdash.api.services.agent.agent_chat.store import (
    RECLAIM_LIMIT,
    TEARDOWN_LEASE,
    store_generation,
    store_in_use,
    store_of,
)
from qdash.api.services.agent.agent_chat.turns import (
    ClaimOutcome,
    RecordedTurn,
    TurnWrite,
    claim_turn,
    recorded_turn,
    request_turn_stop,
    turn_stop_requested,
    write_turn,
)

__all__ = [
    "BRANCH_LEASE",
    "RECLAIM_LIMIT",
    "TEARDOWN_LEASE",
    "AgentChatSessionService",
    "BranchRefusedError",
    "ChatUnavailableError",
    "ClaimOutcome",
    "ForkRuntime",
    "ForkSettledError",
    "ForkedBranch",
    "RecordedTurn",
    "ReleaseStore",
    "RuntimeTarget",
    "StopChat",
    "StopOutcome",
    "TurnWrite",
    "claim_turn",
    "merge_saved_messages",
    "recorded_turn",
    "request_turn_stop",
    "resolve_runtime_target",
    "runtime_target",
    "store_generation",
    "store_in_use",
    "store_of",
    "turn_stop_requested",
    "write_turn",
]
