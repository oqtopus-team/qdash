"""Resolve a standalone binary that every QDash release attaches.

``qdash server start`` runs ``qdash-mcp`` (:mod:`qdash.runtime.binaries.mcp`) and
``qdash-agent-runtime`` (:mod:`qdash.runtime.binaries.agent_runtime`), each described by a
:class:`ReleaseBinary`. The binary comes from, in order:

1. The path the user names, with an option or a variable.
2. The cache, ``$XDG_CACHE_HOME/qdash/<cache name>/<version>/<target>/`` (``~/.cache`` by
   default), so later starts work offline.
3. A download from the QDash GitHub release of the same version. The archive must match the
   SHA-256 in the release's checksum file; a mismatch is discarded and never extracted.

The version is that of the binary's version variable, else that of the installed ``qdash-app``.
Only a release ``X.Y.Z`` has a binary: a source checkout or a beta raises
:class:`UnreleasedVersionError`. The download, the archive checks, and the cancellation are those
of :mod:`qdash.runtime.binaries.mongod`; a file lock serialises concurrent downloads into the
same cache entry.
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

from qdash.runtime import version
from qdash.runtime.binaries import caddy, mongod
from qdash.runtime.child_env import os_env
from qdash.runtime.instance import SupervisorError

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from qdash.runtime.binaries.mongod import Cancelled, Fetch

DOWNLOAD_BASE_URL = "https://github.com/oqtopus-team/qdash/releases/download"

TARGETS = ("linux-amd64", "linux-arm64", "darwin-amd64", "darwin-arm64")
"""The builds ``.github/workflows/release.yaml`` attaches to a release."""

_SYSTEMS = {"linux": "linux", "darwin": "darwin"}
_ARCHES = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}
_RELEASE_VERSION = re.compile(r"v?(\d+\.\d+\.\d+)")
_UNVERSIONED = "0.0.0"
"""The version of a build without a QDash tag (``fallback-version`` in ``pyproject.toml``)."""
_SHA256 = re.compile(r"[0-9a-f]{64}")


class ReleaseBinaryError(SupervisorError):
    """A binary could not be resolved, downloaded, verified, or run."""


class UnsupportedPlatformError(ReleaseBinaryError):
    """No build is released for this operating system and architecture."""


class UnreleasedVersionError(ReleaseBinaryError):
    """The installed QDash is not a release, so no release holds its binary."""


class DownloadCancelledError(ReleaseBinaryError):
    """The user interrupted a download; nothing was cached."""


class InvalidBinaryPathError(ReleaseBinaryError):
    """The binary the user named cannot be run; ``reason`` does not repeat the path."""

    def __init__(self, message: str, reason: str) -> None:
        super().__init__(message)
        self.reason = reason


class ChecksumMismatchError(ReleaseBinaryError):
    """A downloaded archive does not match the SHA-256 its release publishes."""


class UnsafeArchiveError(ReleaseBinaryError):
    """An archive member would be written outside the extraction directory."""


@dataclass(frozen=True)
class Release:
    """The archive of ``binary`` in one QDash release for one platform."""

    binary: str
    version: str
    target: str

    @property
    def filename(self) -> str:
        """The archive's file name."""
        return f"{self.binary}_{self.version}_{self.target}.tar.gz"

    @property
    def url(self) -> str:
        """The archive's URL in the QDash GitHub release."""
        return f"{DOWNLOAD_BASE_URL}/v{self.version}/{self.filename}"

    @property
    def checksums_filename(self) -> str:
        """The name of the file with the SHA-256 of every archive of the binary."""
        return f"{self.binary}_{self.version}_checksums.txt"

    @property
    def checksums_url(self) -> str:
        """The checksum file's URL in the QDash GitHub release."""
        return f"{DOWNLOAD_BASE_URL}/v{self.version}/{self.checksums_filename}"


@dataclass(frozen=True)
class ResolvedBinary:
    """The binary to run and where it came from: ``override``, ``cache``, or ``download``."""

    path: Path
    source: str


@dataclass(frozen=True)
class ReleaseBinary:
    """A binary of the QDash release, and the settings and options that choose it."""

    name: str
    cache_name: str
    path_env: str
    version_env: str
    path_option: str
    off_option: str
    build_script: str
    without: str
    """What a start with ``off_option`` lacks, to complete "to serve without"."""

    @property
    def guidance(self) -> str:
        """The ways on when there is no binary to download."""
        return (
            "Build it in a source checkout with `mise run build-client-ts && "
            f"mise exec -- bun {self.build_script}` and pass "
            f"{self.path_option} (or set {self.path_env}), or start with {self.off_option} to "
            f"serve without {self.without}."
        )

    def release_target(self, system: str | None = None, machine: str | None = None) -> str:
        """The entry of :data:`TARGETS` for a platform, this host's by default."""
        system = platform.system() if system is None else system
        machine = platform.machine() if machine is None else machine
        target = f"{_SYSTEMS.get(system.lower())}-{_ARCHES.get(machine.lower())}"
        if target not in TARGETS:
            msg = (
                f"QDash releases no {self.name} build for {system or 'this OS'} "
                f"({machine or 'unknown machine'}). {self.guidance}"
            )
            raise UnsupportedPlatformError(msg)
        return target

    def release_version(self, environ: Mapping[str, str] | None = None) -> str:
        """The release to download, ``X.Y.Z``: ``version_env``, else the installed QDash's.

        Raises :class:`ReleaseBinaryError` for a variable that names no release, without
        repeating its value, and :class:`UnreleasedVersionError` when the installed QDash is
        not a release.
        """
        env = os.environ if environ is None else environ
        given = env.get(self.version_env, "").strip()
        if given:
            match = _RELEASE_VERSION.fullmatch(given)
            if match is None:
                msg = f"{self.version_env} must be a QDash release such as 1.12.0"
                raise ReleaseBinaryError(msg)
            return str(match.group(1))
        installed = version.qdash_version()
        match = _RELEASE_VERSION.fullmatch(installed)
        if match is None or match.group(1) == _UNVERSIONED:
            msg = (
                f"QDash {installed} is not a release, so there is no {self.name} binary to "
                f"download for it. {self.guidance}"
            )
            raise UnreleasedVersionError(msg)
        return str(match.group(1))

    def unreleased_problem(
        self, override: str | None = None, environ: Mapping[str, str] | None = None
    ) -> UnreleasedVersionError | None:
        """Why there is no binary to run, or None; nothing is resolved or downloaded.

        Only a QDash build without a release has none, and only while neither ``path_option``
        (``override``), ``path_env``, nor ``version_env`` names one. ``qdash server start`` and
        ``qdash server config`` both decide by this.
        """
        env = os.environ if environ is None else environ
        if override is not None or any(
            env.get(name, "").strip() for name in (self.path_env, self.version_env)
        ):
            return None
        try:
            self.release_version(env)
        except UnreleasedVersionError as exc:
            return exc
        return None

    def cache_root(self, environ: Mapping[str, str] | None = None) -> Path:
        """``$XDG_CACHE_HOME/qdash/<cache_name>``, with ``~/.cache`` when the variable is unset."""
        return mongod.cache_root(environ).with_name(self.cache_name)

    def download(self, url: str, destination: Path, cancelled: Cancelled) -> None:
        """:func:`qdash.runtime.binaries.mongod.download`, raising :class:`ReleaseBinaryError`."""
        options = f"{self.path_option} or {self.off_option}"
        try:
            mongod.download(url, destination, cancelled, path_option=options)
        except mongod.DownloadCancelledError as exc:
            raise DownloadCancelledError(str(exc)) from exc
        except mongod.MongodError as exc:
            raise ReleaseBinaryError(str(exc)) from exc

    def published_sha256(self, checksums: Path, filename: str) -> str:
        """The SHA-256 of ``filename`` in a ``sha256sum`` file; an error without one."""
        for line in checksums.read_text(encoding="utf-8", errors="replace").splitlines():
            digest, _, name = line.partition(" ")
            if name.strip().removeprefix("*") == filename and _SHA256.fullmatch(digest):
                return digest
        msg = f"{checksums.name} lists no SHA-256 for {filename}. {self.guidance}"
        raise ReleaseBinaryError(msg)

    def install_release(
        self, release: Release, entry: Path, *, fetch: Fetch, cancelled: Cancelled
    ) -> Path:
        """Download, verify, and extract ``release`` into the cache directory ``entry``.

        The archive is extracted into a staging directory that is renamed into place, so an
        interrupted install leaves no half-filled cache entry.
        """
        entry.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".download-", dir=entry.parent) as scratch:
            checksums = Path(scratch) / release.checksums_filename
            fetch(release.checksums_url, checksums, cancelled)
            expected = self.published_sha256(checksums, release.filename)
            archive = Path(scratch) / release.filename
            fetch(release.url, archive, cancelled)
            actual = mongod.sha256_file(archive)
            if actual != expected:
                msg = (
                    f"{release.filename} does not match its published SHA-256 (expected "
                    f"{expected}, got {actual}); the download was discarded. Retry, or pass "
                    f"{self.path_option} or {self.off_option}."
                )
                raise ChecksumMismatchError(msg)
            staging = Path(scratch) / "extracted"
            try:
                mongod.extract_archive(archive, staging)
            except mongod.UnsafeArchiveError as exc:
                raise UnsafeArchiveError(str(exc)) from exc
            binary = staging / self.name
            # A link is refused: the cache must hold the verified binary itself.
            if binary.is_symlink() or not binary.is_file():
                msg = f"{release.filename} holds no {self.name} binary"
                raise ReleaseBinaryError(msg)
            binary.chmod(binary.stat().st_mode | stat.S_IXUSR)
            staging.rename(entry)
        return entry / self.name

    def resolve(
        self,
        override: str | None = None,
        *,
        environ: Mapping[str, str] | None = None,
        target: str | None = None,
        fetch: Fetch | None = None,
        on_download: Callable[[Release], None] | None = None,
        cancelled: Cancelled = lambda: False,
    ) -> ResolvedBinary:
        """The binary to run: the override, else the cache, else a verified download.

        ``target`` is one of :data:`TARGETS`, this host's by default; ``fetch`` is
        :meth:`download` by default. ``cancelled`` (Ctrl-C in ``qdash server start``) aborts a
        download or a wait for another process's download with :class:`DownloadCancelledError`.
        """
        env = os.environ if environ is None else environ
        if override is not None:
            return ResolvedBinary(check_executable(override, self.path_option), "override")
        named = env.get(self.path_env, "").strip()
        if named:
            return ResolvedBinary(check_executable(named, self.path_env), "override")

        from filelock import FileLock, Timeout

        release = Release(self.name, self.release_version(env), target or self.release_target())
        entry = self.cache_root(env) / release.version / release.target
        # A linked directory is refused: it may lead to an unverified binary.
        if entry.parent.is_symlink():
            msg = f"{entry.parent} is a symbolic link, not a cache directory; remove it and retry"
            raise ReleaseBinaryError(msg)
        entry.parent.mkdir(parents=True, exist_ok=True)
        lock = FileLock(str(entry.parent / f"{release.target}.lock"))
        while True:
            if cancelled():
                msg = f"cancelled while waiting for another download of {self.name}"
                raise DownloadCancelledError(msg)
            try:
                lock.acquire(timeout=0.25)
                break
            except Timeout:
                continue
        try:
            cached = entry / self.name
            if entry.is_symlink():
                entry.unlink()
            # So is a linked binary, as in install_release.
            if not cached.is_symlink() and cached.is_file() and os.access(cached, os.X_OK):
                return ResolvedBinary(cached, "cache")
            if entry.exists():
                shutil.rmtree(entry)
            if on_download is not None:
                on_download(release)
            installed = self.install_release(
                release, entry, fetch=fetch or self.download, cancelled=cancelled
            )
            return ResolvedBinary(installed, "download")
        finally:
            lock.release()


def check_executable(value: str, origin: str) -> Path:
    """The absolute path of the binary that ``origin``, an option or a variable, names.

    Raises :class:`InvalidBinaryPathError` when it is not an executable file. It runs nothing.
    """
    try:
        return caddy.check_executable(value, origin)
    except caddy.InvalidCaddyPathError as exc:
        raise InvalidBinaryPathError(str(exc), exc.reason) from exc


def binary_version(path: Path) -> str:
    """The version ``<binary> --version`` prints: ``1.12.0``, or ``dev`` for a local build.

    The binary gets :func:`qdash.runtime.child_env.os_env` only, so no credential.
    """
    try:
        result = subprocess.run(  # noqa: S603 - a resolved binary's path, fixed arguments
            [str(path), "--version"],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
            env=os_env(os.environ),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        msg = f"could not run {path}: {exc}"
        raise ReleaseBinaryError(msg) from exc
    words = result.stdout.split()
    if result.returncode != 0 or not words:
        msg = f"{path} --version exited with status {result.returncode} and printed no version"
        raise ReleaseBinaryError(msg)
    return words[0].removeprefix("v")
