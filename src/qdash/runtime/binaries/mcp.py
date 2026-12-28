"""Resolve the ``qdash-mcp`` binary for the local runtime.

``qdash server start`` serves the remote MCP endpoint, ``/mcp``, with the standalone
``qdash-mcp`` executable that every QDash release attaches (compiled by
``packages/qdash-mcp/scripts/build-binary.ts``), unless its Agent Runtime serves it
(:mod:`qdash.runtime.local.mcp`). The binary is ``--mcp-path`` or ``QDASH_MCP_PATH``, else that
of the release ``QDASH_MCP_VERSION`` or the installed ``qdash-app`` names, cached under
``$XDG_CACHE_HOME/qdash/mcp/``, as :mod:`qdash.runtime.binaries.release_binary` resolves it.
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
from qdash.runtime.binaries.release_binary import InvalidBinaryPathError as InvalidMcpPathError
from qdash.runtime.binaries.release_binary import ReleaseBinaryError as McpError
from qdash.runtime.binaries.release_binary import ResolvedBinary as ResolvedMcp
from qdash.runtime.binaries.release_binary import binary_version as mcp_version

__all__ = [
    "BINARY",
    "MCP_PATH_ENV",
    "MCP_VERSION_ENV",
    "TARGETS",
    "ChecksumMismatchError",
    "DownloadCancelledError",
    "InvalidMcpPathError",
    "McpError",
    "Release",
    "ResolvedMcp",
    "UnreleasedVersionError",
    "UnsafeArchiveError",
    "UnsupportedPlatformError",
    "cache_root",
    "check_executable",
    "download",
    "mcp_version",
    "published_sha256",
    "release_target",
    "release_version",
    "resolve_mcp",
    "unreleased_problem",
]

MCP_PATH_ENV = "QDASH_MCP_PATH"
MCP_VERSION_ENV = "QDASH_MCP_VERSION"

BINARY = ReleaseBinary(
    name="qdash-mcp",
    cache_name="mcp",
    path_env=MCP_PATH_ENV,
    version_env=MCP_VERSION_ENV,
    path_option="--mcp-path",
    off_option="--no-mcp",
    build_script="packages/qdash-mcp/scripts/build-binary.ts",
    without="/mcp",
)

release_target = BINARY.release_target
release_version = BINARY.release_version
unreleased_problem = BINARY.unreleased_problem
cache_root = BINARY.cache_root
download = BINARY.download
published_sha256 = BINARY.published_sha256
resolve_mcp = BINARY.resolve
