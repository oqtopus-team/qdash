"""Resolve the official ``caddy`` binary for the local runtime.

``qdash server start`` puts the web UI, the API, and Prefect behind one Caddy, as the Docker
Compose stack does. The binary comes from, in order:

1. ``--caddy-path`` or ``QDASH_CADDY_PATH``: a ``caddy`` the user installed.
2. The cache, ``$XDG_CACHE_HOME/qdash/caddy/<version>/<target>/`` (``~/.cache`` by default),
   so later starts work offline.
3. A download of the pinned :data:`CADDY_VERSION` from Caddy's GitHub release. The archive must
   match the SHA-256 pinned in :data:`RELEASES`; a mismatch is discarded and never extracted.

The pinned release is the one ``ui/Dockerfile`` builds on, so both deployments run the same
Caddy with the same ``config/caddy`` files. The download, the archive checks, and the
cancellation are those of :mod:`qdash.runtime.binaries.mongod`; a file lock serialises concurrent
downloads into the same cache entry.
"""

from __future__ import annotations

import os
import platform
import shutil
import stat
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from qdash.runtime.binaries import mongod
from qdash.runtime.instance import SupervisorError

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from qdash.runtime.binaries.mongod import Cancelled, Fetch

CADDY_VERSION = "2.11.9"
"""The Caddy release the local runtime downloads; the tag of the image in ``ui/Dockerfile``."""

CADDY_PATH_ENV = "QDASH_CADDY_PATH"
DOWNLOAD_BASE_URL = "https://github.com/caddyserver/caddy/releases/download"


@dataclass(frozen=True)
class Release:
    """One official archive: its file name and SHA-256."""

    filename: str
    sha256: str

    @property
    def url(self) -> str:
        """The archive's URL in Caddy's GitHub release."""
        return f"{DOWNLOAD_BASE_URL}/v{CADDY_VERSION}/{self.filename}"


# Caddy publishes SHA-512 sums (caddy_2.11.9_checksums.txt). These SHA-256 digests were computed
# from archives that match those sums, and equal the asset digests GitHub's release API reports.
# Caddy names its macOS archives "mac".
RELEASES: dict[str, Release] = {
    "linux-amd64": Release(
        f"caddy_{CADDY_VERSION}_linux_amd64.tar.gz",
        "5b8cb7faf8726a2028ad96a66e54e6e81e8f361bc6175e5d22bbd997cc5177fb",
    ),
    "linux-arm64": Release(
        f"caddy_{CADDY_VERSION}_linux_arm64.tar.gz",
        "5e377cff994fc9362a6fcf695c53f226cfca3a3ef85bd3a3687cf252d6310165",
    ),
    "darwin-amd64": Release(
        f"caddy_{CADDY_VERSION}_mac_amd64.tar.gz",
        "22af256a2cc45606f6bfa8786cd89130529331319665926f4e972234a658fb30",
    ),
    "darwin-arm64": Release(
        f"caddy_{CADDY_VERSION}_mac_arm64.tar.gz",
        "d075afc620376679a77b453399bf7ada264cab3280b2833e4ed1372abc0c1c13",
    ),
}

_SYSTEMS = {"linux": "linux", "darwin": "darwin"}
_ARCHES = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}
_GUIDANCE = (
    f"Install Caddy yourself and pass --caddy-path (or set {CADDY_PATH_ENV}), start with "
    "--no-proxy to serve without Caddy, or run your own services and start with --external."
)


class CaddyError(SupervisorError):
    """``caddy`` could not be resolved, downloaded, verified, or run."""


class UnsupportedPlatformError(CaddyError):
    """No official Caddy build is pinned for this operating system and architecture."""


class DownloadCancelledError(CaddyError):
    """The user interrupted a download; nothing was cached."""


class InvalidCaddyPathError(CaddyError):
    """The ``caddy`` the user named cannot be run; ``reason`` does not repeat the path."""

    def __init__(self, origin: str, path: str, reason: str) -> None:
        super().__init__(f"{origin} {path} {reason}")
        self.reason = reason


class ChecksumMismatchError(CaddyError):
    """A downloaded archive does not match its pinned SHA-256."""


class UnsafeArchiveError(CaddyError):
    """An archive member would be written outside the extraction directory."""


@dataclass(frozen=True)
class ResolvedCaddy:
    """The ``caddy`` to run and where it came from: ``override``, ``cache``, or ``download``."""

    path: Path
    source: str


def release_target(system: str | None = None, machine: str | None = None) -> str:
    """The key of :data:`RELEASES` for a platform, this host's by default."""
    system = platform.system() if system is None else system
    machine = platform.machine() if machine is None else machine
    target = f"{_SYSTEMS.get(system.lower())}-{_ARCHES.get(machine.lower())}"
    if target not in RELEASES:
        msg = (
            f"No official Caddy {CADDY_VERSION} build is pinned for {system or 'this OS'} "
            f"({machine or 'unknown machine'}). {_GUIDANCE}"
        )
        raise UnsupportedPlatformError(msg)
    return target


def cache_root(environ: Mapping[str, str] | None = None) -> Path:
    """``$XDG_CACHE_HOME/qdash/caddy``, with ``~/.cache`` when the variable is unset."""
    return mongod.cache_root(environ).with_name("caddy")


def download(url: str, destination: Path, cancelled: Cancelled) -> None:
    """:func:`qdash.runtime.binaries.mongod.download`, raising :class:`CaddyError`."""
    try:
        mongod.download(url, destination, cancelled, path_option="--caddy-path or --no-proxy")
    except mongod.DownloadCancelledError as exc:
        raise DownloadCancelledError(str(exc)) from exc
    except mongod.MongodError as exc:
        raise CaddyError(str(exc)) from exc


def check_executable(value: str, origin: str) -> Path:
    """The absolute path of the ``caddy`` that ``origin``, an option or a variable, names.

    Raises :class:`InvalidCaddyPathError` when it is not an executable file. It runs nothing.
    """
    try:
        expanded = Path(value).expanduser()
    except RuntimeError as exc:
        reason = "starts with a home directory (~) that cannot be determined"
        raise InvalidCaddyPathError(origin, value, reason) from exc
    try:
        resolved = expanded.resolve()
        is_file = resolved.is_file()
        executable = is_file and os.access(resolved, os.X_OK)
    except (OSError, RuntimeError, ValueError) as exc:
        # RuntimeError is a symlink loop before Python 3.13; ValueError is a null byte.
        reason = f"cannot be read ({type(exc).__name__})"
        raise InvalidCaddyPathError(origin, repr(value), reason) from exc
    if not is_file:
        raise InvalidCaddyPathError(origin, str(resolved), "does not exist or is not a file")
    if not executable:
        raise InvalidCaddyPathError(origin, str(resolved), "is not executable")
    return resolved


def install_release(release: Release, entry: Path, *, fetch: Fetch, cancelled: Cancelled) -> Path:
    """Download, verify, and extract ``release`` into the cache directory ``entry``.

    The archive is extracted into a staging directory that is renamed into place, so an
    interrupted install leaves no half-filled cache entry.
    """
    entry.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".download-", dir=entry.parent) as scratch:
        archive = Path(scratch) / release.filename
        fetch(release.url, archive, cancelled)
        actual = mongod.sha256_file(archive)
        if actual != release.sha256:
            msg = (
                f"{release.filename} does not match its pinned SHA-256 (expected "
                f"{release.sha256}, got {actual}); the download was discarded. Retry, or pass "
                "--caddy-path or --no-proxy."
            )
            raise ChecksumMismatchError(msg)
        staging = Path(scratch) / "extracted"
        try:
            mongod.extract_archive(archive, staging)
        except mongod.UnsafeArchiveError as exc:
            raise UnsafeArchiveError(str(exc)) from exc
        binary = staging / "caddy"
        # A link is refused: the cache must hold the verified binary itself.
        if binary.is_symlink() or not binary.is_file():
            msg = f"{release.filename} holds no caddy binary"
            raise CaddyError(msg)
        binary.chmod(binary.stat().st_mode | stat.S_IXUSR)
        staging.rename(entry)
    return entry / "caddy"


def resolve_caddy(
    override: str | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    target: str | None = None,
    fetch: Fetch = download,
    on_download: Callable[[Release], None] | None = None,
    cancelled: Cancelled = lambda: False,
) -> ResolvedCaddy:
    """The ``caddy`` to run: the override, else the cache, else a verified download.

    ``target`` is a key of :data:`RELEASES`, this host's by default. ``cancelled`` (Ctrl-C in
    ``qdash server start``) aborts a download or a wait for another process's download with
    :class:`DownloadCancelledError`.
    """
    env = os.environ if environ is None else environ
    explicit = override or env.get(CADDY_PATH_ENV, "").strip()
    if explicit:
        origin = CADDY_PATH_ENV if override is None or not override else "--caddy-path"
        return ResolvedCaddy(check_executable(explicit, origin), "override")

    from filelock import FileLock, Timeout

    target = target or release_target()
    release = RELEASES[target]
    entry = cache_root(env) / CADDY_VERSION / target
    entry.parent.mkdir(parents=True, exist_ok=True)
    lock = FileLock(str(entry.parent / f"{target}.lock"))
    while True:
        if cancelled():
            msg = "cancelled while waiting for another download of caddy"
            raise DownloadCancelledError(msg)
        try:
            lock.acquire(timeout=0.25)
            break
        except Timeout:
            continue
    try:
        cached = entry / "caddy"
        if cached.is_file() and os.access(cached, os.X_OK):
            return ResolvedCaddy(cached, "cache")
        if entry.exists():
            shutil.rmtree(entry)
        if on_download is not None:
            on_download(release)
        installed = install_release(release, entry, fetch=fetch, cancelled=cancelled)
        return ResolvedCaddy(installed, "download")
    finally:
        lock.release()


def caddy_version(caddy: Path) -> str:
    """The version ``caddy version`` prints, such as ``2.11.9``.

    A custom build may print another word, such as ``(devel)``, which is returned as it is: a
    Caddy the user chose is not refused for its version.
    """
    try:
        result = subprocess.run(  # noqa: S603 - a resolved caddy path, fixed arguments
            [str(caddy), "version"], capture_output=True, text=True, timeout=60, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        msg = f"could not run {caddy}: {exc}"
        raise CaddyError(msg) from exc
    words = result.stdout.split()
    if result.returncode != 0 or not words:
        msg = f"{caddy} version exited with status {result.returncode} and printed no version"
        raise CaddyError(msg)
    return words[0].removeprefix("v")
