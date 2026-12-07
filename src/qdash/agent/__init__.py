"""Python support package the API uses to open and relay Agent chats.

The planner runs in the Pi Agent Runtime (``agent-runtime/``) with the
pi-qdash tools. This package runs neither a model nor model-written code; it
loads data, renders prompts, and holds the contracts shared with the API.

Package layout:

- ``runtime``: ``AgentRuntime``, which loads the context and figures for a
  chat about one task result
- ``config``: configuration models and the ``config/agent/*.yaml`` loader
- ``contracts``: request/response and presentation models shared with the API
- ``prompts``: the task chat opening message and knowledge extraction prompt
- ``services``: data loaders for task results, history, neighbours, and figures
- ``formatters``: compact number and payload formatting for model-facing data
- ``blocks``: the answer format rendered as markdown for issue and forum replies
"""

from qdash.agent.blocks import blocks_to_markdown
from qdash.agent.config import AgentConfig, ModelConfig, load_agent_config
from qdash.agent.contracts import ChatRequest, TaskContext
from qdash.agent.runtime import AgentRuntime

__all__ = [
    "AgentConfig",
    "AgentRuntime",
    "ChatRequest",
    "ModelConfig",
    "TaskContext",
    "blocks_to_markdown",
    "load_agent_config",
]
