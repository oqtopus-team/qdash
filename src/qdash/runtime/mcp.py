"""Resolve the ``qdash-mcp`` binary for the local runtime.

``qdash server start`` serves the remote MCP endpoint, ``/mcp``, with the standalone
``qdash-mcp`` executable that every QDash release attaches (``packages/qdash-mcp``, compiled by
``task build-mcp-binary``). The binary comes from, in order:

1. ``--mcp-path`` or ``QDASH_MCP_PATH``: a ``qdash-mcp`` the user installed or built.
2. The cache, ``$XDG_CACHE_HOME/qdash/mcp/<version>/<target>/`` (``~/.cache`` by default), so
   later starts work offline.
3. A download from the QDash GitHub release of the same version. The archive must match the
   SHA-256 in the release's checksum file; a mismatch is discarded and never extracted.

The version is ``QDASH_MCP_VERSION``, else that of the installed ``qdash-app``. Only a release
``X.Y.Z`` has a binary: a source checkout or a beta raises :class:`UnreleasedVersionError`. The
download, the archive checks, and the cancellation are those of :mod:`qdash.runtime.mongod`; a
file lock serialises concurrent downloads into the same cache entry.
"""

from __future__ import annotations

import os
import platform
import re
import shutil
import stat
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from qdash.runtime import caddy, mongod
from qdash.runtime.instance import SupervisorError

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from qdash.runtime.mongod import Cancelled, Fetch

MCP_PATH_ENV = "QDASH_MCP_PATH"
MCP_VERSION_ENV = "QDASH_MCP_VERSION"
DOWNLOAD_BASE_URL = "https://github.com/oqtopus-team/qdash/releases/download"
BINARY = "qdash-mcp"

TARGETS = ("linux-amd64", "linux-arm64", "darwin-amd64", "darwin-arm64")
"""The builds ``.github/workflows/release.yaml`` attaches to a release."""

_SYSTEMS = {"linux": "linux", "darwin": "darwin"}
_ARCHES = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}
_RELEASE_VERSION = re.compile(r"v?(\d+\.\d+\.\d+)")
_UNVERSIONED = "0.0.0"
"""The version of a build without a QDash tag (``fallback-version`` in ``pyproject.toml``)."""
_SHA256 = re.compile(r"[0-9a-f]{64}")
_GUIDANCE = (
    "Build it in a source checkout with `task build-mcp-binary` and pass --mcp-path (or set "
    f"{MCP_PATH_ENV}), or start with --no-mcp to serve without /mcp."
)


class McpError(SupervisorError):
    """``qdash-mcp`` could not be resolved, downloaded, verified, or run."""


class UnsupportedPlatformError(McpError):
    """No ``qdash-mcp`` build is released for this operating system and architecture."""


class UnreleasedVersionError(McpError):
    """The installed QDash is not a release, so no release holds its ``qdash-mcp``."""


class DownloadCancelledError(McpError):
    """The user interrupted a download; nothing was cached."""


class InvalidMcpPathError(McpError):
    """The ``qdash-mcp`` the user named cannot be run; ``reason`` does not repeat the path."""

    def __init__(self, message: str, reason: str) -> None:
        super().__init__(message)
        self.reason = reason


class ChecksumMismatchError(McpError):
    """A downloaded archive does not match the SHA-256 its release publishes."""


class UnsafeArchiveError(McpError):
    """An archive member would be written outside the extraction directory."""


@dataclass(frozen=True)
class Release:
    """The ``qdash-mcp`` archive of one QDash release for one platform."""

    version: str
    target: str

    @property
    def filename(self) -> str:
        """The archive's file name."""
        return f"{BINARY}_{self.version}_{self.target}.tar.gz"

    @property
    def url(self) -> str:
        """The archive's URL in the QDash GitHub release."""
        return f"{DOWNLOAD_BASE_URL}/v{self.version}/{self.filename}"

    @property
    def checksums_filename(self) -> str:
        """The name of the file with the SHA-256 of every archive of the release."""
        return f"{BINARY}_{self.version}_checksums.txt"

    @property
    def checksums_url(self) -> str:
        """The checksum file's URL in the QDash GitHub release."""
        return f"{DOWNLOAD_BASE_URL}/v{self.version}/{self.checksums_filename}"


@dataclass(frozen=True)
class ResolvedMcp:
    """The ``qdash-mcp`` to run and where it came from: ``override``, ``cache``, or ``download``."""

    path: Path
    source: str


def release_target(system: str | None = None, machine: str | None = None) -> str:
    """The entry of :data:`TARGETS` for a platform, this host's by default."""
    system = platform.system() if system is None else system
    machine = platform.machine() if machine is None else machine
    target = f"{_SYSTEMS.get(system.lower())}-{_ARCHES.get(machine.lower())}"
    if target not in TARGETS:
        msg = (
            f"QDash releases no {BINARY} build for {system or 'this OS'} "
            f"({machine or 'unknown machine'}). {_GUIDANCE}"
        )
        raise UnsupportedPlatformError(msg)
    return target


def release_version(environ: Mapping[str, str] | None = None) -> str:
    """The release to download, ``X.Y.Z``: ``QDASH_MCP_VERSION``, else the installed QDash's.

    Raises :class:`McpError` for a variable that names no release, without repeating its value,
    and :class:`UnreleasedVersionError` when the installed QDash is not a release.
    """
    from qdash.runtime.cli import qdash_version

    env = os.environ if environ is None else environ
    given = env.get(MCP_VERSION_ENV, "").strip()
    if given:
        match = _RELEASE_VERSION.fullmatch(given)
        if match is None:
            msg = f"{MCP_VERSION_ENV} must be a QDash release such as 1.12.0"
            raise McpError(msg)
        return str(match.group(1))
    installed = qdash_version()
    match = _RELEASE_VERSION.fullmatch(installed)
    if match is None or match.group(1) == _UNVERSIONED:
        msg = (
            f"QDash {installed} is not a release, so there is no {BINARY} binary to download "
            f"for it. {_GUIDANCE}"
        )
        raise UnreleasedVersionError(msg)
    return str(match.group(1))


def unreleased_problem(
    override: str | None = None, environ: Mapping[str, str] | None = None
) -> UnreleasedVersionError | None:
    """Why there is no ``qdash-mcp`` to run, or None; nothing is resolved or downloaded.

    Only a QDash build without a release has none, and only while neither ``--mcp-path``
    (``override``), ``QDASH_MCP_PATH``, nor ``QDASH_MCP_VERSION`` names one. ``qdash server
    start`` and ``qdash server config`` both decide by this.
    """
    env = os.environ if environ is None else environ
    if override is not None or any(
        env.get(name, "").strip() for name in (MCP_PATH_ENV, MCP_VERSION_ENV)
    ):
        return None
    try:
        release_version(env)
    except UnreleasedVersionError as exc:
        return exc
    return None


def cache_root(environ: Mapping[str, str] | None = None) -> Path:
    """``$XDG_CACHE_HOME/qdash/mcp``, with ``~/.cache`` when the variable is unset."""
    return mongod.cache_root(environ).with_name("mcp")


def download(url: str, destination: Path, cancelled: Cancelled) -> None:
    """:func:`qdash.runtime.mongod.download`, raising :class:`McpError`."""
    try:
        mongod.download(url, destination, cancelled, path_option="--mcp-path or --no-mcp")
    except mongod.DownloadCancelledError as exc:
        raise DownloadCancelledError(str(exc)) from exc
    except mongod.MongodError as exc:
        raise McpError(str(exc)) from exc


def check_executable(value: str, origin: str) -> Path:
    """The absolute path of the ``qdash-mcp`` that ``origin``, an option or a variable, names.

    Raises :class:`InvalidMcpPathError` when it is not an executable file. It runs nothing.
    """
    try:
        return caddy.check_executable(value, origin)
    except caddy.InvalidCaddyPathError as exc:
        raise InvalidMcpPathError(str(exc), exc.reason) from exc


def published_sha256(checksums: Path, filename: str) -> str:
    """The SHA-256 of ``filename`` in a ``sha256sum`` file; :class:`McpError` without one."""
    for line in checksums.read_text(encoding="utf-8", errors="replace").splitlines():
        digest, _, name = line.partition(" ")
        if name.strip().removeprefix("*") == filename and _SHA256.fullmatch(digest):
            return digest
    msg = f"{checksums.name} lists no SHA-256 for {filename}. {_GUIDANCE}"
    raise McpError(msg)


def install_release(release: Release, entry: Path, *, fetch: Fetch, cancelled: Cancelled) -> Path:
    """Download, verify, and extract ``release`` into the cache directory ``entry``.

    The archive is extracted into a staging directory that is renamed into place, so an
    interrupted install leaves no half-filled cache entry.
    """
    entry.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".download-", dir=entry.parent) as scratch:
        checksums = Path(scratch) / release.checksums_filename
        fetch(release.checksums_url, checksums, cancelled)
        expected = published_sha256(checksums, release.filename)
        archive = Path(scratch) / release.filename
        fetch(release.url, archive, cancelled)
        actual = mongod.sha256_file(archive)
        if actual != expected:
            msg = (
                f"{release.filename} does not match its published SHA-256 (expected "
                f"{expected}, got {actual}); the download was discarded. Retry, or pass "
                "--mcp-path or --no-mcp."
            )
            raise ChecksumMismatchError(msg)
        staging = Path(scratch) / "extracted"
        try:
            mongod.extract_archive(archive, staging)
        except mongod.UnsafeArchiveError as exc:
            raise UnsafeArchiveError(str(exc)) from exc
        binary = staging / BINARY
        # A link is refused: the cache must hold the verified binary itself.
        if binary.is_symlink() or not binary.is_file():
            msg = f"{release.filename} holds no {BINARY} binary"
            raise McpError(msg)
        binary.chmod(binary.stat().st_mode | stat.S_IXUSR)
        staging.rename(entry)
    return entry / BINARY


def resolve_mcp(
    override: str | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    target: str | None = None,
    fetch: Fetch = download,
    on_download: Callable[[Release], None] | None = None,
    cancelled: Cancelled = lambda: False,
) -> ResolvedMcp:
    """The ``qdash-mcp`` to run: the override, else the cache, else a verified download.

    ``target`` is one of :data:`TARGETS`, this host's by default. ``cancelled`` (Ctrl-C in
    ``qdash server start``) aborts a download or a wait for another process's download with
    :class:`DownloadCancelledError`.
    """
    env = os.environ if environ is None else environ
    if override is not None:
        return ResolvedMcp(check_executable(override, "--mcp-path"), "override")
    named = env.get(MCP_PATH_ENV, "").strip()
    if named:
        return ResolvedMcp(check_executable(named, MCP_PATH_ENV), "override")

    from filelock import FileLock, Timeout

    release = Release(release_version(env), target or release_target())
    entry = cache_root(env) / release.version / release.target
    entry.parent.mkdir(parents=True, exist_ok=True)
    lock = FileLock(str(entry.parent / f"{release.target}.lock"))
    while True:
        if cancelled():
            msg = f"cancelled while waiting for another download of {BINARY}"
            raise DownloadCancelledError(msg)
        try:
            lock.acquire(timeout=0.25)
            break
        except Timeout:
            continue
    try:
        cached = entry / BINARY
        # A link is refused, as in install_release: it may lead to an unverified binary.
        if not cached.is_symlink() and cached.is_file() and os.access(cached, os.X_OK):
            return ResolvedMcp(cached, "cache")
        if entry.exists():
            shutil.rmtree(entry)
        if on_download is not None:
            on_download(release)
        installed = install_release(release, entry, fetch=fetch, cancelled=cancelled)
        return ResolvedMcp(installed, "download")
    finally:
        lock.release()


def mcp_version(path: Path) -> str:
    """The version ``qdash-mcp --version`` prints: ``1.12.0``, or ``dev`` for a local build."""
    try:
        result = subprocess.run(  # noqa: S603 - a resolved qdash-mcp path, fixed arguments
            [str(path), "--version"], capture_output=True, text=True, timeout=60, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        msg = f"could not run {path}: {exc}"
        raise McpError(msg) from exc
    words = result.stdout.split()
    if result.returncode != 0 or not words:
        msg = f"{path} --version exited with status {result.returncode} and printed no version"
        raise McpError(msg)
    return words[0].removeprefix("v")
