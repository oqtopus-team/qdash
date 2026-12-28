"""Resolve the official MongoDB Community ``mongod`` binary for the local runtime.

``qdash server start`` runs a real ``mongod``, never a MongoDB-compatible substitute. The
binary comes from, in order:

1. ``--mongod-path`` or ``QDASH_MONGOD_PATH``: a ``mongod`` the user installed.
2. The cache, ``$XDG_CACHE_HOME/qdash/mongod/<version>/<target>/`` (``~/.cache`` by default),
   so later starts work offline.
3. A download of the pinned :data:`MONGODB_VERSION` from ``fastdl.mongodb.org``, the
   upstream server. The archive must match the SHA-256 that MongoDB's release manifest
   (``https://downloads.mongodb.org/full.json``) publishes for it, which is pinned in
   :data:`RELEASES`; a mismatch is discarded and never extracted.

The pinned release follows ``MONGO_VERSION`` in ``.env.example``, the version the Compose
stack runs, so data moves between the two without a major upgrade. Extraction refuses
absolute paths, ``..`` components, links that leave the target directory, and special
files. A file lock serialises concurrent downloads into the same cache entry.

Only the Linux distributions MongoDB builds for and macOS are supported; on another
platform the resolver fails and names ``--mongod-path`` and ``--external`` as the ways on.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import platform
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, Self

if TYPE_CHECKING:
    from collections.abc import Mapping
    from types import TracebackType

MONGODB_VERSION = "9.0.8"
"""The MongoDB Community Server release the local runtime downloads; see ``.env.example``."""

MONGOD_PATH_ENV = "QDASH_MONGOD_PATH"
DOWNLOAD_BASE_URL = "https://fastdl.mongodb.org"
DOWNLOAD_TIMEOUT_SECONDS = 600.0


@dataclass(frozen=True)
class Release:
    """One official archive: its directory on the download server, file name, and SHA-256."""

    directory: str
    filename: str
    sha256: str

    @property
    def url(self) -> str:
        """The archive's URL on the upstream download server."""
        return f"{DOWNLOAD_BASE_URL}/{self.directory}/{self.filename}"


def _linux(target: str, sha256: str) -> Release:
    return Release("linux", f"mongodb-linux-{target}-{MONGODB_VERSION}.tgz", sha256)


# From https://downloads.mongodb.org/full.json, the "base" and "targeted" editions of 9.0.8.
RELEASES: dict[str, Release] = {
    "macos-arm64": Release(
        "osx",
        f"mongodb-macos-arm64-{MONGODB_VERSION}.tgz",
        "8e057ec463a52cfdea4b1b8f5d5108a622d9116dfff76332854b3627db772833",
    ),
    "macos-x86_64": Release(
        "osx",
        f"mongodb-macos-x86_64-{MONGODB_VERSION}.tgz",
        "8e8d7d147ff5cca0ece5acd2097b2ac21cbe096df75a737f756cf4bf99a71d4c",
    ),
    "x86_64-ubuntu2204": _linux(
        "x86_64-ubuntu2204", "fdc5b3cb7b8fa653b6199854eef4a987bc0f0b7a8c5d7dd38d41e3200a39748c"
    ),
    "aarch64-ubuntu2204": _linux(
        "aarch64-ubuntu2204", "345a1ee1312828d6f2c9af6138c608eade9d32e1443092d16dad31c428840cf5"
    ),
    "x86_64-ubuntu2404": _linux(
        "x86_64-ubuntu2404", "834da9b0eb7cd5dcd95f69a56f3a249505307e12026f7b0951d5e502dde4b26a"
    ),
    "aarch64-ubuntu2404": _linux(
        "aarch64-ubuntu2404", "7e3c23757d0cc13c44a8b8cd579956f9dfb36fbf279d774a1bae9f92ea479097"
    ),
    "x86_64-ubuntu2604": _linux(
        "x86_64-ubuntu2604", "9d5016b377f40b7f9562cccf0956b3f3375be62fef1edbecc7680939ea2976bf"
    ),
    "aarch64-ubuntu2604": _linux(
        "aarch64-ubuntu2604", "d344853634f9ef9819fee5ac5478a95ac59f512e02aa7edc51f217020f85cd6e"
    ),
    "x86_64-debian12": _linux(
        "x86_64-debian12", "a78b3e96379fb447c6045af84b1e6853540048fb1878db20f410720ccc0caa27"
    ),
    "x86_64-debian13": _linux(
        "x86_64-debian13", "667faae2f310eabb79846507a15bcb8a2888f6a1324bd77eea8b85ddfe7692a5"
    ),
    "x86_64-rhel8": _linux(
        "x86_64-rhel8", "ddec4ed25f8be7d9d4423d6c63587117a9a6b4ce103df06e9ff45200a1d0ebfe"
    ),
    "aarch64-rhel8": _linux(
        "aarch64-rhel8", "f00ea30d6a9cd66131573e3da05cd3faaf832d73ee4f9abaf9fb681aa243b64c"
    ),
    "x86_64-rhel93": _linux(
        "x86_64-rhel93", "7b3f6580635a77fe586e366f9ee19b1f3b16d52d3c1e5eb9d0966193039dc5b1"
    ),
    "aarch64-rhel93": _linux(
        "aarch64-rhel93", "1a937d2d611eef04bf31578591d77d8061b46f4bd741af30a946d7a807f2a63f"
    ),
    "x86_64-rhel10": _linux(
        "x86_64-rhel10", "bffdd73fb244d3d6f7f93df3d5536c49191f418d694d13b60b83f8d0bba26cf7"
    ),
    "aarch64-rhel10": _linux(
        "aarch64-rhel10", "85e2dd40154f9107feb54d0fb7da0ecdb8e70c0c0a6202214840d005477ba55b"
    ),
    "x86_64-amazon2023": _linux(
        "x86_64-amazon2023", "de2f3150ae3b7a75cc763786f7463f56dcdcb2706e1f2a1bccbf717673447965"
    ),
    "aarch64-amazon2023": _linux(
        "aarch64-amazon2023", "b7f7d82767b22a1efa284a7b92131c957eb7668cf3c6361da2d0e2d563ae66a6"
    ),
    "x86_64-suse15": _linux(
        "x86_64-suse15", "cd0392ebd5d355c6daa9e0a2f94ae08a3cc92ab9af92013ab8596f5a03244fe7"
    ),
    "x86_64-suse16": _linux(
        "x86_64-suse16", "341109535af7e5cde087b95d0ba2a7866d38116994af93afb12b410afe344b7a"
    ),
}

_ARCH_ALIASES = {"x86_64": "x86_64", "amd64": "x86_64", "aarch64": "aarch64", "arm64": "aarch64"}
_RHEL_LIKE = ("rhel", "rocky", "almalinux", "centos", "ol")
_GUIDANCE = (
    "Install MongoDB Community Server yourself and pass --mongod-path (or set "
    f"{MONGOD_PATH_ENV}), or run your own MongoDB and Prefect and start with --external."
)


class MongodError(RuntimeError):
    """``mongod`` could not be resolved, downloaded, verified, or started."""


class UnsupportedPlatformError(MongodError):
    """No official MongoDB build is pinned for this operating system and architecture."""


class DownloadCancelledError(MongodError):
    """The user interrupted a download; nothing was cached."""


class ChecksumMismatchError(MongodError):
    """A downloaded archive does not match its published SHA-256."""


class UnsafeArchiveError(MongodError):
    """An archive member would be written outside the extraction directory."""


class MongoVersionMismatchError(MongodError):
    """The data directory was written by another MongoDB major or minor release."""


@dataclass(frozen=True)
class HostPlatform:
    """The facts :func:`release_target` needs: the OS, the machine, and Linux os-release."""

    system: str
    machine: str
    os_release: Mapping[str, str]


def read_os_release(path: Path = Path("/etc/os-release")) -> dict[str, str]:
    """The ``KEY=value`` pairs of ``/etc/os-release``; empty when it cannot be read."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return {}
    values: dict[str, str] = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip() and not key.startswith("#"):
            values[key.strip()] = value.strip().strip("'\"")
    return values


def current_platform() -> HostPlatform:
    """This host's platform facts."""
    system = platform.system()
    os_release = read_os_release() if system == "Linux" else {}
    return HostPlatform(system=system, machine=platform.machine(), os_release=os_release)


def _linux_distribution(os_release: Mapping[str, str]) -> str | None:
    distro = os_release.get("ID", "").lower()
    version = os_release.get("VERSION_ID", "")
    major = version.split(".", 1)[0]
    if distro == "ubuntu" and version in {"22.04", "24.04", "26.04"}:
        return "ubuntu" + version.replace(".", "")
    if distro == "debian" and major in {"12", "13"}:
        return f"debian{major}"
    if distro in _RHEL_LIKE:
        return {"8": "rhel8", "9": "rhel93", "10": "rhel10"}.get(major)
    if distro == "amzn" and major == "2023":
        return "amazon2023"
    if distro in {"sles", "opensuse-leap"} and major in {"15", "16"}:
        return f"suse{major}"
    return None


def release_target(host: HostPlatform) -> str:
    """The key of :data:`RELEASES` for ``host``; raise :class:`UnsupportedPlatformError`."""
    arch = _ARCH_ALIASES.get(host.machine.lower())
    if host.system == "Darwin" and arch is not None:
        target = f"macos-{'arm64' if arch == 'aarch64' else 'x86_64'}"
    elif host.system == "Linux" and arch is not None:
        distribution = _linux_distribution(host.os_release)
        name = host.os_release.get("PRETTY_NAME") or host.os_release.get("ID") or "unknown"
        if distribution is None:
            msg = (
                f"No official MongoDB {MONGODB_VERSION} build is pinned for {name} "
                f"({host.machine}). {_GUIDANCE}"
            )
            raise UnsupportedPlatformError(msg)
        target = f"{arch}-{distribution}"
    else:
        msg = (
            f"The QDash local runtime does not support {host.system or 'this OS'} "
            f"({host.machine or 'unknown machine'}); it runs on Linux and macOS. {_GUIDANCE}"
        )
        raise UnsupportedPlatformError(msg)
    if target not in RELEASES:
        msg = f"MongoDB publishes no {MONGODB_VERSION} build for {target}. {_GUIDANCE}"
        raise UnsupportedPlatformError(msg)
    return target


def cache_root(environ: Mapping[str, str] | None = None) -> Path:
    """``$XDG_CACHE_HOME/qdash/mongod``, with ``~/.cache`` when the variable is unset."""
    env = os.environ if environ is None else environ
    base = env.get("XDG_CACHE_HOME", "").strip()
    root = Path(base).expanduser() if base else Path.home() / ".cache"
    return root / "qdash" / "mongod"


def sha256_file(path: Path) -> str:
    """The hex SHA-256 of ``path``."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _member_parts(name: str) -> tuple[str, ...]:
    path = PurePosixPath(name)
    if path.is_absolute() or name.startswith(("/", "\\")) or ".." in path.parts:
        msg = f"archive member {name!r} escapes the extraction directory"
        raise UnsafeArchiveError(msg)
    return tuple(part for part in path.parts if part not in {"", "."})


def validate_archive(archive: tarfile.TarFile) -> None:
    """Raise :class:`UnsafeArchiveError` for a member that could leave the target directory.

    Regular files and directories are allowed; a symbolic link only when it stays inside;
    hard links, devices, and FIFOs never.
    """
    for member in archive.getmembers():
        parts = _member_parts(member.name)
        if member.isfile() or member.isdir():
            continue
        if member.issym():
            target = PurePosixPath(member.linkname)
            resolved = [*parts[:-1], *target.parts]
            depth = 0
            for part in resolved:
                depth += -1 if part == ".." else 0 if part in {"", "."} else 1
                if depth < 0 or target.is_absolute():
                    msg = f"archive link {member.name!r} points outside the archive"
                    raise UnsafeArchiveError(msg)
            continue
        msg = f"archive member {member.name!r} is not a regular file or directory"
        raise UnsafeArchiveError(msg)


def extract_archive(archive_path: Path, destination: Path) -> None:
    """Validate, then extract ``archive_path`` into the new directory ``destination``."""
    with tarfile.open(archive_path, "r:gz") as archive:
        validate_archive(archive)
        destination.mkdir(parents=True)
        if hasattr(tarfile, "data_filter"):
            archive.extractall(destination, filter="data")
        else:  # pragma: no cover - Python builds without the PEP 706 filters
            archive.extractall(destination)  # noqa: S202 - validated above


def find_mongod(root: Path) -> Path | None:
    """The ``bin/mongod`` executable under an extracted archive, or None."""
    for candidate in sorted(root.glob("*/bin/mongod")) + sorted(root.glob("bin/mongod")):
        if candidate.is_file():
            return candidate
    return None


Cancelled = Callable[[], bool]
"""Asked between download chunks and while waiting for the cache lock; True aborts."""
Fetch = Callable[[str, Path, Cancelled], None]


def _never() -> bool:
    return False


CANCEL_POLL_SECONDS = 0.1
CANCEL_JOIN_SECONDS = 2.0
"""How long a cancelled download waits for its aborted transfer thread to finish."""


def _abort_reply(replies: list[Any]) -> None:
    """Unblock a read stalled on ``replies``: shut the socket down, then close the reply."""
    import socket

    for reply in replies:
        with contextlib.suppress(Exception):
            stream = reply.extensions.get("network_stream")
            sock = stream.get_extra_info("socket") if stream is not None else None
            if sock is not None:
                sock.shutdown(socket.SHUT_RDWR)
        with contextlib.suppress(Exception):
            reply.close()


class _CaptureError:
    """Keep whatever the ``with`` body raises, ``BaseException`` included, in ``error``.

    The download thread runs under it, so the waiting thread raises the error itself instead
    of taking the finished transfer for a success.
    """

    def __init__(self) -> None:
        self.error: BaseException | None = None

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> bool:
        self.error = exc
        return True


def download(
    url: str,
    destination: Path,
    cancelled: Cancelled = _never,
    *,
    path_option: str = "--mongod-path",
) -> None:
    """Stream ``url`` into ``destination`` over HTTPS; stop promptly when ``cancelled()``.

    ``path_option`` is the option a failed download suggests instead;
    :mod:`qdash.runtime.binaries.caddy` downloads through this function too.

    The transfer runs in a worker thread while this thread polls ``cancelled``. A server
    that stalls mid-response would otherwise block a socket read for the whole timeout, so
    a cancellation shuts the connection down and raises :class:`DownloadCancelledError` at
    once; the caller's scratch directory, with any partial archive, is then removed.
    """
    import httpx

    replies: list[Any] = []
    captured = _CaptureError()
    done = threading.Event()

    def transfer() -> None:
        try:
            with (
                captured,
                httpx.stream(
                    "GET", url, follow_redirects=True, timeout=DOWNLOAD_TIMEOUT_SECONDS
                ) as reply,
            ):
                replies.append(reply)
                reply.raise_for_status()
                with destination.open("wb") as handle:
                    for chunk in reply.iter_bytes():
                        if cancelled():
                            return
                        handle.write(chunk)
        finally:
            done.set()

    worker = threading.Thread(target=transfer, name="qdash-download", daemon=True)
    worker.start()
    while not done.wait(CANCEL_POLL_SECONDS):
        if cancelled():
            break
    if cancelled():
        _abort_reply(replies)
        worker.join(timeout=CANCEL_JOIN_SECONDS)
        msg = f"the download of {url} was cancelled"
        raise DownloadCancelledError(msg)
    error = captured.error
    if error is not None:
        if isinstance(error, httpx.HTTPError):
            msg = (
                f"could not download {url}: {type(error).__name__}: {error}. "
                f"Retry, or pass {path_option}."
            )
            raise MongodError(msg) from error
        raise error


@dataclass(frozen=True)
class ResolvedMongod:
    """The ``mongod`` to run and where it came from: ``override``, ``cache``, or ``download``."""

    path: Path
    source: str


def _check_executable(path: Path, origin: str) -> Path:
    resolved = path.expanduser().resolve()
    if not resolved.is_file():
        msg = f"{origin} {resolved} does not exist or is not a file"
        raise MongodError(msg)
    if not os.access(resolved, os.X_OK):
        msg = f"{origin} {resolved} is not executable"
        raise MongodError(msg)
    return resolved


def install_release(
    release: Release,
    entry: Path,
    *,
    fetch: Fetch = download,
    cancelled: Cancelled = _never,
) -> Path:
    """Download, verify, and extract ``release`` into the cache directory ``entry``.

    The archive is downloaded next to ``entry`` and extracted into a staging directory that
    is renamed into place, so an interrupted install leaves no half-filled cache entry.
    """
    entry.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".download-", dir=entry.parent) as scratch:
        archive = Path(scratch) / release.filename
        fetch(release.url, archive, cancelled)
        actual = sha256_file(archive)
        if actual != release.sha256:
            msg = (
                f"{release.filename} does not match its published SHA-256 (expected "
                f"{release.sha256}, got {actual}); the download was discarded. Retry, or "
                "pass --mongod-path."
            )
            raise ChecksumMismatchError(msg)
        staging = Path(scratch) / "extracted"
        extract_archive(archive, staging)
        if find_mongod(staging) is None:
            msg = f"{release.filename} holds no bin/mongod"
            raise MongodError(msg)
        staging.rename(entry)
    mongod = find_mongod(entry)
    if mongod is None:  # pragma: no cover - checked before the rename
        msg = f"{entry} holds no bin/mongod"
        raise MongodError(msg)
    mongod.chmod(mongod.stat().st_mode | stat.S_IXUSR)
    return mongod


def resolve_mongod(
    override: str | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    host: HostPlatform | None = None,
    fetch: Fetch = download,
    on_download: Callable[[Release], None] | None = None,
    cancelled: Cancelled = _never,
) -> ResolvedMongod:
    """The ``mongod`` to run: the override, else the cache, else a verified download.

    ``cancelled`` (Ctrl-C in ``qdash server start``) aborts a download or a wait for another
    process's download with :class:`DownloadCancelledError`.
    """
    env = os.environ if environ is None else environ
    explicit = override or env.get(MONGOD_PATH_ENV, "").strip()
    if explicit:
        origin = "--mongod-path" if override is not None and override else MONGOD_PATH_ENV
        return ResolvedMongod(_check_executable(Path(explicit), origin), "override")

    from filelock import FileLock, Timeout

    target = release_target(host or current_platform())
    release = RELEASES[target]
    entry = cache_root(env) / MONGODB_VERSION / target
    entry.parent.mkdir(parents=True, exist_ok=True)
    lock = FileLock(str(entry.parent / f"{target}.lock"))
    while True:
        if cancelled():
            msg = "cancelled while waiting for another download of mongod"
            raise DownloadCancelledError(msg)
        try:
            lock.acquire(timeout=0.25)
            break
        except Timeout:
            continue
    try:
        cached = find_mongod(entry) if entry.is_dir() else None
        if cached is not None:
            return ResolvedMongod(cached, "cache")
        if entry.exists():
            shutil.rmtree(entry)
        if on_download is not None:
            on_download(release)
        installed = install_release(release, entry, fetch=fetch, cancelled=cancelled)
        return ResolvedMongod(installed, "download")
    finally:
        lock.release()


_VERSION_PATTERN = re.compile(r"db version v(\d+)\.(\d+)\.(\d+)")


def parse_version(output: str) -> tuple[int, int, int]:
    """The ``(major, minor, patch)`` that ``mongod --version`` printed."""
    match = _VERSION_PATTERN.search(output)
    if match is None:
        msg = "could not read the version from `mongod --version`"
        raise MongodError(msg)
    major, minor, patch = (int(group) for group in match.groups())
    return major, minor, patch


def mongod_version(mongod: Path) -> tuple[int, int, int]:
    """Run ``mongod --version`` and parse it."""
    try:
        result = subprocess.run(  # noqa: S603 - a resolved mongod path, fixed arguments
            [str(mongod), "--version"], capture_output=True, text=True, timeout=60, check=False
        )
    except OSError as exc:
        msg = f"could not run {mongod}: {exc}"
        raise MongodError(msg) from exc
    if result.returncode != 0:
        msg = f"{mongod} --version exited with status {result.returncode}"
        raise MongodError(msg)
    return parse_version(result.stdout)


def format_version(version: tuple[int, int, int]) -> str:
    """``9.0.8`` for ``(9, 0, 8)``."""
    return ".".join(str(part) for part in version)


DATA_MARKER_NAME = "qdash-mongod.json"
"""Next to the dbpath: the MongoDB release that last ran on it and whether auth is set up."""


@dataclass(frozen=True)
class DataMarker:
    """What QDash knows about a local dbpath."""

    version: str
    auth_initialized: bool = False

    @property
    def feature_line(self) -> tuple[int, int]:
        """The ``(major, minor)`` release line that wrote the data files."""
        major, minor, _patch = parse_version(f"db version v{self.version}")
        return major, minor


def read_data_marker(path: Path) -> DataMarker | None:
    """The marker at ``path``, or None when there is none."""
    import json

    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        msg = f"{path} is unreadable; restore it or move the data directory aside"
        raise MongodError(msg) from exc
    version = raw.get("version") if isinstance(raw, dict) else None
    auth = raw.get("auth_initialized", False) if isinstance(raw, dict) else None
    if not isinstance(version, str) or _VERSION_PATTERN.search(f"db version v{version}") is None:
        version = None
    if version is None or not isinstance(auth, bool):
        msg = (
            f"{path} is not a valid QDash data marker (it needs a version such as "
            '"9.0.8" and a boolean auth_initialized); restore it or move the data '
            "directory aside"
        )
        raise MongodError(msg)
    return DataMarker(version=version, auth_initialized=auth)


def write_data_marker(path: Path, marker: DataMarker) -> None:
    """Write ``marker`` to ``path`` atomically."""
    import json

    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    payload = {"version": marker.version, "auth_initialized": marker.auth_initialized}
    temporary.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def check_data_compatibility(
    dbpath: Path, marker: DataMarker | None, version: tuple[int, int, int]
) -> None:
    """Refuse a dbpath another MongoDB release line wrote; MongoDB upgrades step by step.

    A patch release of the same ``major.minor`` line is fine. An unmarked dbpath must be
    empty: QDash cannot tell which release wrote existing files.
    """
    if marker is None:
        if dbpath.is_dir() and any(dbpath.iterdir()):
            msg = (
                f"{dbpath} holds MongoDB data that QDash did not create, so its release is "
                "unknown. Use an empty --home, or run that data with its own mongod and "
                "--external."
            )
            raise MongoVersionMismatchError(msg)
        return
    if marker.feature_line != version[:2]:
        msg = (
            f"{dbpath} was written by MongoDB {marker.version}, but mongod is "
            f"{format_version(version)}. QDash never upgrades a MongoDB release line silently: "
            "run the matching mongod with --mongod-path, or upgrade the data one release line "
            "at a time as MongoDB documents and update the marker afterwards."
        )
        raise MongoVersionMismatchError(msg)
