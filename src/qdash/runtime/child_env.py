"""What the release binaries inherit from the environment ``qdash server start`` runs in.

:func:`os_env` and :func:`agent_env` are allowlists: a variable no rule names, such as ``GITHUB_TOKEN``,
``QDASH_TOKEN``, or ``QDASH_ADMIN_PASSWORD``, never reaches the process.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

_OS_NAMES = frozenset(
    {
        "PATH", "HOME", "USER", "LOGNAME", "TMPDIR", "TEMP", "TMP", "LANG", "LANGUAGE", "TZ",
        "TERM", "NO_COLOR",
        # Where the dynamic loader finds libraries, also on NixOS (nix-ld).
        "LD_LIBRARY_PATH", "NIX_LD", "NIX_LD_LIBRARY_PATH",
    }
)  # fmt: skip

_PROXY_NAMES = frozenset({"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"})
"""Matched in any case: tools read ``https_proxy`` as well as ``HTTPS_PROXY``."""

PROVIDER_NAMES = frozenset(
    {
        "AI_GATEWAY_API_KEY", "ANT_LING_API_KEY", "BASETEN_API_KEY", "CEREBRAS_API_KEY",
        "COPILOT_GITHUB_TOKEN", "DEEPSEEK_API_KEY", "FIREWORKS_API_KEY", "GCLOUD_PROJECT",
        "GROQ_API_KEY", "HF_TOKEN", "KIMI_API_KEY", "META_API_KEY", "MINIMAX_API_KEY",
        "MINIMAX_CN_API_KEY", "MISTRAL_API_KEY", "MOONSHOT_API_KEY", "NVIDIA_API_KEY",
        "OPENCODE_API_KEY", "RADIUS_API_KEY", "TOGETHER_API_KEY", "TYPESAFE_API_KEY",
        "XAI_API_KEY", "XIAOMI_API_KEY", "ZAI_API_KEY", "ZAI_CODING_CN_API_KEY",
        "CLOUDFLARE_API_KEY", "CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_GATEWAY_ID",
    }
)  # fmt: skip
"""The providers of Pi's catalog that :data:`PROVIDER_PREFIXES` does not cover."""

PROVIDER_PREFIXES = (
    "OPENAI_", "AZURE_", "ANTHROPIC_", "GEMINI_", "GOOGLE_", "VERTEX_", "AWS_", "OPENROUTER_",
    "CLASSIFIER_", "CF_ACCESS_", "QWEN_TOKEN_PLAN_", "XIAOMI_TOKEN_PLAN_",
)  # fmt: skip
"""``OPENAI_`` covers ``OPENAI_COMPATIBLE_*``."""

_AGENT_NAMES = frozenset(
    {
        "NODE_EXTRA_CA_CERTS", "NODE_USE_SYSTEM_CA",
        # Read by agent-runtime/src and its bundled extensions, and not in the registry.
        "AGENT_CONFIG_PATH", "COPILOT_CONFIG_PATH", "QDASH_COPILOT_PROFILE", "CHAT_CONFIG_PATH",
        "EVALUATION_CONFIG_PATH", "MODEL_STREAM_TIMEOUT_MS", "CHAT_PING_MS", "CHAT_TIMEOUT_MS",
        "CHAT_WRAP_UP_MS", "MAX_REQUEST_BODY_BYTES", "STORED_STOP_SETTLE_MS", "QCALEVAL_MODEL",
    }
)  # fmt: skip

_AGENT_PREFIXES = (
    "SSL_", "AGENT_RUNTIME_", "AGENT_SANDBOX_", "QDASH_AGENT_", "SANDBOX_", "PI_",
)  # fmt: skip


def is_provider_env(name: str) -> bool:
    """Whether ``name`` is a credential, an address, or a setting of a model provider.

    The managed Agent Runtime inherits these, and ``--ephemeral --demo`` drops the same ones
    (:func:`qdash.runtime.local_env.instance_environ`).
    """
    return name in PROVIDER_NAMES or name.startswith(PROVIDER_PREFIXES)


def os_env(environ: Mapping[str, str]) -> dict[str, str]:
    """What any program needs of the operating system: paths, locale, and terminal."""
    return {
        name: value
        for name, value in environ.items()
        if name in _OS_NAMES or name.startswith("LC_")
    }


def agent_env(environ: Mapping[str, str]) -> dict[str, str]:
    """What ``qdash-agent-runtime`` may inherit.

    That is :func:`os_env`, the network settings, the variables the environment registry gives
    the Agent Runtime, its other settings, and those of the model providers. The credential of a
    model entry must have such a name: another one in ``api_key_env`` is not passed on.
    """
    from qdash.common.env_registry import ENV_REGISTRY

    names = _AGENT_NAMES | {spec.name for spec in ENV_REGISTRY if "agent-runtime" in spec.owners}
    return os_env(environ) | {
        name: value
        for name, value in environ.items()
        if name in names
        or name.upper() in _PROXY_NAMES
        or name.startswith(_AGENT_PREFIXES)
        or is_provider_env(name)
    }
