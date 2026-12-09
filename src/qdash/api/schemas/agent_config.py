"""Schema of the Agent configuration the UI reads."""

from pydantic import BaseModel, Field

from qdash.agent.config import ModelConfig, TaskChatConfig


class AgentConfigResponse(BaseModel):
    """The fields of ``AgentConfig``, with only the models the runtime holds a credential for.

    ``model`` is the default chat model, or null when none of ``chat_models`` is available,
    which ``AgentConfig.model`` cannot express.
    """

    enabled: bool
    response_language: str
    thinking_language: str
    chat_models: list[ModelConfig] = Field(default_factory=list)
    evaluation_models: list[ModelConfig] = Field(default_factory=list)
    task_chat: TaskChatConfig
    model: ModelConfig | None
