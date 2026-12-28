"""Resolve the ``qdash-agent-runtime`` binary for the local runtime.

``qdash server start`` runs the standalone Agent Runtime, the AI features and ``/mcp``, that every
QDash release attaches (``agent-runtime``, compiled by ``mise run build-agent-runtime-binary``); see
:mod:`qdash.runtime.local.agent_runtime`. The binary is ``--agent-path`` or
``QDASH_AGENT_RUNTIME_PATH``, else that of the release ``QDASH_AGENT_RUNTIME_VERSION`` or the
installed ``qdash-app`` names, cached under ``$XDG_CACHE_HOME/qdash/agent-runtime/``, as
:mod:`qdash.runtime.binaries.release_binary` resolves it.
"""

from __future__ import annotations

from qdash.runtime.binaries.release_binary import (
    TARGETS,
    ChecksumMismatchError,
    DownloadCancelledError,
    Release,
    ReleaseBinary,
    UnreleasedVersionError,
    UnsafeArchiveError,
    UnsupportedPlatformError,
    check_executable,
)
from qdash.runtime.binaries.release_binary import (
    InvalidBinaryPathError as InvalidAgentRuntimePathError,
)
from qdash.runtime.binaries.release_binary import ReleaseBinaryError as AgentRuntimeError
from qdash.runtime.binaries.release_binary import ResolvedBinary as ResolvedAgentRuntime
from qdash.runtime.binaries.release_binary import binary_version as agent_runtime_version

__all__ = [
    "AGENT_RUNTIME_PATH_ENV",
    "AGENT_RUNTIME_VERSION_ENV",
    "BINARY",
    "TARGETS",
    "AgentRuntimeError",
    "ChecksumMismatchError",
    "DownloadCancelledError",
    "InvalidAgentRuntimePathError",
    "Release",
    "ResolvedAgentRuntime",
    "UnreleasedVersionError",
    "UnsafeArchiveError",
    "UnsupportedPlatformError",
    "agent_runtime_version",
    "cache_root",
    "check_executable",
    "download",
    "published_sha256",
    "release_target",
    "release_version",
    "resolve_agent_runtime",
    "unreleased_problem",
]

AGENT_RUNTIME_PATH_ENV = "QDASH_AGENT_RUNTIME_PATH"
AGENT_RUNTIME_VERSION_ENV = "QDASH_AGENT_RUNTIME_VERSION"

BINARY = ReleaseBinary(
    name="qdash-agent-runtime",
    cache_name="agent-runtime",
    path_env=AGENT_RUNTIME_PATH_ENV,
    version_env=AGENT_RUNTIME_VERSION_ENV,
    path_option="--agent-path",
    off_option="--no-agent",
    build_task="build-agent-runtime-binary",
    without="the AI features",
)

release_target = BINARY.release_target
release_version = BINARY.release_version
unreleased_problem = BINARY.unreleased_problem
cache_root = BINARY.cache_root
download = BINARY.download
published_sha256 = BINARY.published_sha256
resolve_agent_runtime = BINARY.resolve
