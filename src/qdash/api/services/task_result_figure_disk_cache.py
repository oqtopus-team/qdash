"""Bounded on-disk cache of resized task result figures, shared by the API worker processes.

The cache only saves work. A directory that is read-only, full, or missing costs a resize per
request, never an error, so every filesystem failure here is logged and swallowed.
"""

from __future__ import annotations

import contextlib
import errno
import logging
import os
import re
import secrets
import struct
import threading
import time
import zlib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING

from qdash.common.config.paths import (
    FIGURE_PREVIEW_CACHE_MARK,
    resolve_figure_preview_cache_dir,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

logger = logging.getLogger(__name__)

MAX_BYTES_ENV = "QDASH_FIGURE_PREVIEW_CACHE_MAX_BYTES"
DEFAULT_MAX_BYTES = 512 * 1024 * 1024

# ``resolve_served_calib_data_path`` refuses the names built from the mark, wherever they are.
_SUFFIXES = {
    "image/webp": f"{FIGURE_PREVIEW_CACHE_MARK}.webp",
    "image/png": f"{FIGURE_PREVIEW_CACHE_MARK}.png",
}
_SHARD = re.compile(r"[0-9a-f]{2}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
# The sweep removes nothing but these two names, because a configured directory may hold the
# files of other programs too.
_ENTRY = re.compile(
    rf"(?P<digest>[0-9a-f]{{64}}){re.escape(FIGURE_PREVIEW_CACHE_MARK)}\.(?:webp|png)"
)
_TEMP_PREFIX = f"{FIGURE_PREVIEW_CACHE_MARK}-tmp"
_TEMP = re.compile(
    rf"{re.escape(_TEMP_PREFIX)}\.(?P<digest>[0-9a-f]{{64}})\.[0-9]+\.[0-9]+\.[0-9a-f]{{16}}"
)
# A writer renames its temporary file at once, so an older one was left by a killed process.
_STALE_TEMP_SECONDS = 5 * 60
# An entry read again within this time keeps its modification time, to save a write per hit.
_TOUCH_INTERVAL_SECONDS = 60
_WARNING_INTERVAL_SECONDS = 10 * 60
# Bounds how long one request sweeps while others keep writing.
_MAX_SWEEP_PASSES = 5

# Magic, envelope version, and the length and CRC-32 of the image that follows. The rename that
# publishes an entry is not synced to disk, so a power failure can leave a damaged one.
_ENVELOPE = struct.Struct(">4sIII")
_ENVELOPE_MAGIC = b"QDFP"
_ENVELOPE_VERSION = 1


@dataclass(frozen=True, slots=True)
class RenderedFigure:
    """The bytes of one figure variant and the media type to serve them with."""

    content: bytes
    media_type: str


class DiskFigurePreviewCache:
    """LRU cache of files, ordered by modification time and bounded by their total size.

    An entry is ``<directory>/<first two digits>/<digest>.qdash-figprev.webp`` (or ``.png``)
    and holds the image behind a checksum header, so it is not an image file itself. Several
    processes may share the directory: entries appear by an atomic rename, and each process
    evicts after its own writes. A process does not see what the others write until its next
    sweep, so the total can pass ``max_bytes`` by a twentieth of it for each other process.
    """

    def __init__(self, directory: Path, *, max_bytes: int) -> None:
        self._directory = directory
        self._max_bytes = max_bytes
        # Evicting a little below the limit keeps the next writes from sweeping again at once.
        self._target_bytes = max_bytes * 9 // 10
        self._sweep_interval_bytes = max_bytes // 20
        self._lock = threading.Lock()
        self._sweeping = False
        # The first write sweeps, because earlier processes may have left a full directory.
        self._unswept_bytes = max_bytes
        self._estimated_bytes = 0
        self._next_warning = 0.0

    def get(self, digest: str) -> RenderedFigure | None:
        """Return a stored entry and mark it as recently used; drop it when it is damaged."""
        for media_type, suffix in _SUFFIXES.items():
            path = self._entry_path(digest, suffix)
            try:
                _refuse_link(path.parent)
            except OSError as err:
                self._warn("read", err)
                return None
            try:
                _refuse_link(path)
                with path.open("rb") as file:
                    modified = os.fstat(file.fileno()).st_mtime
                    content = _unpack(file.read())
            except FileNotFoundError:
                continue
            except OSError as err:
                self._warn("read", err)
                _unlink(path)
                continue
            if content is None:
                logger.warning("Dropping the damaged figure preview cache file %s", path)
                _unlink(path)
                continue
            if time.time() - modified > _TOUCH_INTERVAL_SECONDS:
                # Fails on a read-only cache or when another process has just evicted the entry.
                with contextlib.suppress(OSError, NotImplementedError):
                    os.utime(path, follow_symlinks=False)
            return RenderedFigure(content=content, media_type=media_type)
        return None

    def put(self, digest: str, figure: RenderedFigure) -> None:
        """Store an entry, evicting the least recently used ones when the cache is full."""
        path = self._entry_path(digest, _SUFFIXES[figure.media_type])
        data = _pack(figure.content)
        if len(data) > self._max_bytes:
            return
        try:
            self._write(path, digest, data)
        except OSError as err:
            self._warn("write", err)
            return
        if self._claim_sweep(len(data)):
            self._sweep_until_within_limit()

    def _entry_path(self, digest: str, suffix: str) -> Path:
        """Return the file of an entry.

        Raises:
            ValueError: If ``digest`` is not a lowercase hexadecimal SHA-256, which could name a
                file outside the shards.

        """
        if _DIGEST.fullmatch(digest) is None:
            msg = f"Not a figure preview digest: {digest!r}"
            raise ValueError(msg)
        return self._directory / digest[:2] / f"{digest}{suffix}"

    def _write(self, path: Path, digest: str, data: bytes) -> None:
        """Write a file that no reader ever sees half-written."""
        path.parent.mkdir(parents=True, exist_ok=True)
        _refuse_link(path.parent)
        temp = path.with_name(
            f"{_TEMP_PREFIX}.{digest}.{os.getpid()}.{threading.get_ident()}.{secrets.token_hex(8)}"
        )
        try:
            with temp.open("xb") as file:
                file.write(data)
            temp.replace(path)
        except BaseException:
            _unlink(temp)
            raise

    def _claim_sweep(self, written: int) -> bool:
        """Count a write and return whether the calling thread has to sweep now."""
        with self._lock:
            self._unswept_bytes += written
            self._estimated_bytes += written
            if self._sweeping or (
                self._unswept_bytes <= self._sweep_interval_bytes
                and self._estimated_bytes <= self._max_bytes
            ):
                return False
            self._sweeping = True
            self._unswept_bytes = 0
            self._estimated_bytes = 0
            return True

    def _sweep_until_within_limit(self) -> None:
        """Sweep as the claiming thread, again when writes during a pass filled the cache.

        A thread that writes meanwhile only adds to the estimate, so this one has to act on it.
        After the last pass the estimate stays over the limit, and the next write sweeps.
        """
        for remaining_passes in reversed(range(_MAX_SWEEP_PASSES)):
            left: int | None = None
            again = False
            try:
                left = self._sweep()
            except OSError as err:
                self._warn("sweep", err)
            finally:
                # Decide and release under one lock: a write is either counted here or finds the
                # sweep finished and claims the next one.
                with self._lock:
                    # When files cannot be removed, wait for the next interval instead of
                    # sweeping again on every write.
                    if left is not None and left <= self._max_bytes:
                        self._estimated_bytes += left
                        again = remaining_passes > 0 and self._estimated_bytes > self._max_bytes
                    if again:
                        self._unswept_bytes = 0
                        self._estimated_bytes = 0
                    else:
                        self._sweeping = False
            if not again:
                return

    def _sweep(self) -> int:
        """Remove the oldest entries of a cache over its limit; return the bytes left."""
        entries: list[tuple[int, int, str]] = []
        stale_before = time.time() - _STALE_TEMP_SECONDS
        for file, is_entry in self._own_files():
            try:
                status = file.stat(follow_symlinks=False)
            except OSError:  # such as an entry another process has just evicted
                continue
            if is_entry:
                entries.append((status.st_mtime_ns, status.st_size, file.path))
            elif status.st_mtime < stale_before:
                _unlink(file.path)

        total = sum(size for _, size, _ in entries)
        if total <= self._max_bytes:
            return total
        entries.sort()
        for _, size, path in entries:
            if total <= self._target_bytes:
                break
            if _unlink(path):
                total -= size
        return total

    def _own_files(self) -> Iterator[tuple[os.DirEntry[str], bool]]:
        """The entries (True) and temporary files (False) this cache wrote, and no other file."""
        with os.scandir(self._directory) as shards:
            for shard in shards:
                if not (_SHARD.fullmatch(shard.name) and shard.is_dir(follow_symlinks=False)):
                    continue
                try:
                    with os.scandir(shard.path) as files:
                        for file in files:
                            entry = _ENTRY.fullmatch(file.name)
                            owned = entry or _TEMP.fullmatch(file.name)
                            if (
                                owned is not None
                                and owned["digest"].startswith(shard.name)
                                and file.is_file(follow_symlinks=False)
                            ):
                                yield file, entry is not None
                except OSError as err:  # one unreadable shard must not stop the eviction
                    self._warn("sweep", err)

    def _warn(self, action: str, err: OSError) -> None:
        """Log a failure, but not once per figure while the directory stays unusable."""
        now = time.monotonic()
        with self._lock:
            if now < self._next_warning:
                return
            self._next_warning = now + _WARNING_INTERVAL_SECONDS
        logger.warning(
            "Cannot %s the figure preview cache %s; figures are resized without it: %s",
            action,
            self._directory,
            err,
        )


def _unlink(path: str | Path) -> bool:
    """Remove a file and return whether it is gone."""
    try:
        Path(path).unlink()
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return True


def _refuse_link(path: Path) -> None:
    """Raise when ``path`` is a link, which could lead reads and writes out of the cache."""
    if path.is_symlink():
        raise OSError(errno.ELOOP, "Refusing a symbolic link in the cache", str(path))


def _pack(content: bytes) -> bytes:
    header = _ENVELOPE.pack(_ENVELOPE_MAGIC, _ENVELOPE_VERSION, len(content), zlib.crc32(content))
    return header + content


def _unpack(data: bytes) -> bytes | None:
    """Return the image of an entry, or None unless every byte is as it was written."""
    if len(data) <= _ENVELOPE.size:
        return None
    magic, version, length, checksum = _ENVELOPE.unpack_from(data)
    content = data[_ENVELOPE.size :]
    if (
        magic != _ENVELOPE_MAGIC
        or version != _ENVELOPE_VERSION
        or length != len(content)
        or checksum != zlib.crc32(content)
    ):
        return None
    return content


def get_disk_preview_cache() -> DiskFigurePreviewCache | None:
    """Return the cache the environment configures now, or None when it is turned off."""
    max_bytes = _parse_max_bytes(os.environ.get(MAX_BYTES_ENV, "").strip())
    if max_bytes <= 0:
        return None
    try:
        directory = resolve_figure_preview_cache_dir()
    except (OSError, RuntimeError) as err:
        _warn_unusable_directory(str(err))
        return None
    return None if directory is None else _cache_at(directory, max_bytes)


@lru_cache(maxsize=4)
def _cache_at(directory: Path, max_bytes: int) -> DiskFigurePreviewCache:
    """Keep one instance per configuration, so its size estimate lasts between requests."""
    return DiskFigurePreviewCache(directory, max_bytes=max_bytes)


@lru_cache(maxsize=4)
def _parse_max_bytes(raw: str) -> int:
    """Read the size limit; cached so that an invalid value is reported once."""
    if not raw:
        return DEFAULT_MAX_BYTES
    try:
        return int(raw)
    except ValueError:
        logger.warning("Ignoring invalid %s=%r; using %d", MAX_BYTES_ENV, raw, DEFAULT_MAX_BYTES)
        return DEFAULT_MAX_BYTES


@lru_cache(maxsize=4)
def _warn_unusable_directory(reason: str) -> None:
    logger.warning("The figure preview disk cache is off, its directory is unusable: %s", reason)
