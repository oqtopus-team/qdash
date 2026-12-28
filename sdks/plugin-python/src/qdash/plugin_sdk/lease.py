"""An exclusive claim on shared lab resources, across threads and, optionally, processes.

Instruments behind one controller are usually shared, and only one session may drive them at
a time. A :class:`ResourceLease` claims one or more resource keys, such as a controller
address and each instrument it drives:

- For each key it always takes a process-local lock, so backends in one worker never overlap.
- With a ``lock_dir`` on a filesystem every user shares, it also takes an exclusive ``flock``
  on a lock file there, so processes on other hosts wait too. The operating system drops a
  ``flock`` when its process dies, so a crashed worker never leaves a resource locked.

Keys are taken in sorted order and released in reverse, so two leases that share any key wait
for each other and never deadlock. A claim not granted within ``timeout_s`` raises
:class:`ResourceBusyError`, naming the holder the lock file records::

    lease = ResourceLease(["cluster-a", "cluster-a/module-3"], timeout_s=30, lock_dir=lock_dir)
    with lease:
        run_experiment()

The module uses only the standard library; ``lock_dir`` needs POSIX file locks (``fcntl``).
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import socket
import stat
import threading
import time
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable
    from types import TracebackType
    from typing import Self

__all__ = ["ResourceBusyError", "ResourceLease"]

_UNSAFE_FILE_CHARS: Final = re.compile(r"[^A-Za-z0-9._-]+")
# Each readable part of a lock file name; with the 64-character digest the name stays short.
_READABLE_PART_LENGTH: Final = 64
_REGISTRY_LOCK: Final = threading.Lock()
_PROCESS_LOCKS: dict[tuple[str, str], threading.Lock] = {}


class ResourceBusyError(TimeoutError):
    """A resource stayed claimed by someone else for longer than the lease timeout."""

    def __init__(self, key: str, waited_s: float, *, holder: str | None, what: str) -> None:
        """Describe who held ``key`` and how long the lease waited for ``what``."""
        held_by = "" if holder is None else f"; held by {holder}"
        super().__init__(
            f"Resource {key} stayed busy for {waited_s:.1f} s while waiting for {what}{held_by}"
        )
        self.key = key
        self.waited_s = waited_s
        self.holder = holder


def _process_lock(namespace: str, key: str) -> threading.Lock:
    with _REGISTRY_LOCK:
        return _PROCESS_LOCKS.setdefault((namespace, key), threading.Lock())


class _LockFile:
    """An open lock file whose ``flock`` this process holds until :meth:`close`."""

    __slots__ = ("_fd",)

    def __init__(self, fd: int) -> None:
        self._fd = fd

    def close(self) -> None:
        """Clear the recorded holder and drop the ``flock``; call it exactly once."""
        # Closing the descriptor drops the flock; clear the holder first so a waiting user
        # does not report a stale one.
        try:
            with suppress(OSError):
                os.ftruncate(self._fd, 0)
        finally:
            os.close(self._fd)


class ResourceLease:
    """One exclusive claim on every key it names, released by :meth:`release`.

    A claim that fails part way releases the keys it already took. A lease is not reentrant:
    acquire it once, release it once. Any thread may release it, so a helper thread that
    outlives a timed-out call can release the lease once its cleanup is done. A lease may be
    acquired again after it was released.

    Args:
        keys: One key or several; duplicates are dropped.
        timeout_s: How long :meth:`acquire` waits in total for every key.
        poll_interval_s: How often a busy lock file is tried again.
        lock_dir: A directory for the cross-process lock files, or ``None`` for
            process-local locks only.
        namespace: Prefix of the lock file names, and scope of the process-local locks, so
            two plugins that use the same key do not share a lock by accident.
        clock: Monotonic clock, replaceable in tests.
        sleep: Sleep function, replaceable in tests.

    Raises:
        ValueError: If there is no key, a key or ``namespace`` is empty, or a timeout or poll
            interval is not a finite non-negative (timeout) or positive (poll) number.
    """

    def __init__(
        self,
        keys: str | Iterable[str],
        *,
        timeout_s: float = 60.0,
        poll_interval_s: float = 0.1,
        lock_dir: str | Path | None = None,
        namespace: str = "qdash",
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """Prepare a claim on ``keys``; nothing is locked until :meth:`acquire`."""
        names = (keys,) if isinstance(keys, str) else tuple(keys)
        if not all(names):
            raise ValueError("Resource lease keys must not be empty")
        self.keys: tuple[str, ...] = tuple(sorted(set(names)))
        if not self.keys:
            raise ValueError("A resource lease needs at least one key")
        if not namespace:
            raise ValueError("A resource lease needs a non-empty namespace")
        if not _is_finite_number(timeout_s) or timeout_s < 0:
            raise ValueError(f"timeout_s must be a finite non-negative number: {timeout_s!r}")
        if not _is_finite_number(poll_interval_s) or poll_interval_s <= 0:
            raise ValueError(
                f"poll_interval_s must be a finite positive number: {poll_interval_s!r}"
            )
        self.namespace = namespace
        self.timeout_s = float(timeout_s)
        self.poll_interval_s = float(poll_interval_s)
        self.lock_dir = None if lock_dir is None else Path(lock_dir)
        self._clock = clock
        self._sleep = sleep
        self._state = threading.Lock()
        # The keys taken so far, in acquisition order: the process lock and the lock file.
        self._taken: list[tuple[threading.Lock, _LockFile | None]] = []
        self._held = False

    @property
    def lock_paths(self) -> tuple[Path, ...]:
        """The lock files of the keys, in acquisition order, or nothing without a ``lock_dir``."""
        if self.lock_dir is None:
            return ()
        return tuple(self.lock_file_path(key) for key in self.keys)

    def lock_file_path(self, key: str) -> Path:
        """Return the lock file of ``key`` under ``lock_dir``.

        The name starts with a readable, sanitized (and shortened) namespace and key, and
        ends with the SHA-256 digest of the exact ``(namespace, key)`` pair, so two keys that
        sanitize alike, such as ``rack/a`` and ``rack_a``, never share a lock file. The name
        stays well under the usual 255-byte file name limit.

        Raises:
            ValueError: If the lease has no ``lock_dir``.
        """
        if self.lock_dir is None:
            raise ValueError("This resource lease has no lock_dir")
        framed = f"{len(self.namespace)}:{self.namespace}\0{key}".encode()
        digest = hashlib.sha256(framed).hexdigest()
        safe_namespace = _UNSAFE_FILE_CHARS.sub("_", self.namespace)[:_READABLE_PART_LENGTH]
        safe_key = _UNSAFE_FILE_CHARS.sub("_", key)[:_READABLE_PART_LENGTH]
        return self.lock_dir / f"{safe_namespace}-{safe_key}-{digest}.lock"

    @property
    def held(self) -> bool:
        """Whether this lease currently holds every key."""
        return self._held

    def acquire(self) -> None:
        """Claim every key, waiting at most ``timeout_s`` in total.

        Raises:
            ResourceBusyError: If a key stays claimed for the whole timeout.
            RuntimeError: If this lease is already held.
            OSError: If a lock file cannot be created, is a symbolic link, not a regular
                file, or hard-linked, or cannot be locked for another reason.
        """
        with self._state:
            if self._held:
                raise RuntimeError(f"The lease on {', '.join(self.keys)} is already held")
            start = self._clock()
            try:
                for key in self.keys:
                    self._take(key, start)
            except BaseException:
                self._release_taken()
                raise
            self._held = True

    def _remaining(self, start: float) -> float:
        return max(0.0, self.timeout_s - (self._clock() - start))

    def _take(self, key: str, start: float) -> None:
        thread_lock = _process_lock(self.namespace, key)
        if not thread_lock.acquire(timeout=self._remaining(start)):
            raise ResourceBusyError(
                key,
                self._clock() - start,
                holder="another lease in this process",
                what="the process lock",
            )
        lock_file: _LockFile | None = None
        try:
            if self.lock_dir is not None:
                lock_file = self._lock_file(key, self.lock_file_path(key), start)
            self._taken.append((thread_lock, lock_file))
        except BaseException:
            # An interrupt can arrive just after the append; acquire() then releases the entry,
            # and releasing it here too would free a lock someone else may hold by then.
            if not any(taken is thread_lock for taken, _ in self._taken):
                try:
                    if lock_file is not None:
                        lock_file.close()
                finally:
                    thread_lock.release()
            raise

    def _lock_file(self, key: str, path: Path, start: float) -> _LockFile:
        try:
            import fcntl
        except ImportError as e:
            raise OSError(
                "A resource lease with a lock_dir needs POSIX file locks (fcntl), which this "
                "platform does not provide"
            ) from e
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = _open_lock_file(path)
        try:
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    waited = self._clock() - start
                    if waited >= self.timeout_s:
                        raise ResourceBusyError(
                            key,
                            waited,
                            holder=_read_holder(fd),
                            what=f"the lock file {path}",
                        ) from None
                    self._sleep(min(self.poll_interval_s, self.timeout_s - waited))
            # Only the holder writes the file, so a waiting process never truncates it.
            _write_holder(fd, key)
            lock_file = _LockFile(fd)
        except BaseException:
            os.close(fd)
            raise
        return lock_file

    def _release_taken(self) -> None:
        """Release the keys taken so far, last first; the caller holds ``_state``.

        A cleanup that raises, as when interrupted, does not keep the other keys claimed: they
        are released too, and the first error propagates.
        """
        try:
            while self._taken:
                thread_lock, lock_file = self._taken.pop()
                try:
                    if lock_file is not None:
                        lock_file.close()
                finally:
                    thread_lock.release()
        except BaseException:
            with suppress(BaseException):
                self._release_taken()
            raise

    def release(self) -> None:
        """Release every key; releasing a lease that is not held does nothing."""
        with self._state:
            if not self._held:
                return
            self._held = False
            self._release_taken()

    def __enter__(self) -> Self:
        """Acquire the lease."""
        self.acquire()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        """Release the lease."""
        self.release()


def _is_finite_number(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(value)


def _open_lock_file(path: Path) -> int:
    """Open or create the lock file at ``path``, refusing anything but a regular file.

    The lock directory is shared with other users, so the file at a predictable name may have
    been replaced. Writing the holder truncates the file, so a symbolic link is never followed
    (``O_NOFOLLOW``) and the opened object must be a regular file with exactly one link, so
    a hard link to another file is refused too. ``O_NONBLOCK`` keeps a FIFO
    planted at the path from blocking the open; it has no effect on a regular file. The file
    is not truncated on open, so a process that waits for the lock leaves the holder intact.

    Raises:
        OSError: If ``path`` is a symbolic link, not a regular file, or hard-linked, or
            cannot be opened.
    """
    flags = (
        os.O_RDWR
        | os.O_CREAT
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    try:
        fd = os.open(path, flags, 0o666)
    except OSError as e:
        if path.is_symlink():
            raise OSError(e.errno, f"Refusing the lock file {path}: it is a symbolic link") from e
        raise
    try:
        status = os.fstat(fd)
    except BaseException:
        os.close(fd)
        raise
    if not stat.S_ISREG(status.st_mode):
        os.close(fd)
        raise OSError(f"Refusing the lock file {path}: it is not a regular file")
    if status.st_nlink != 1:
        # A hard link to another file passes O_NOFOLLOW and S_ISREG; writing the holder
        # and truncating on release would then change that file.
        os.close(fd)
        raise OSError(
            f"Refusing the lock file {path}: it has {status.st_nlink} hard links, not one"
        )
    return fd


def _write_holder(fd: int, key: str) -> None:
    holder: dict[str, Any] = {
        "key": key,
        "host": socket.gethostname(),
        "pid": os.getpid(),
        "thread": threading.current_thread().name,
        "since": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    os.ftruncate(fd, 0)
    os.lseek(fd, 0, os.SEEK_SET)
    os.write(fd, json.dumps(holder).encode())


def _read_holder(fd: int) -> str | None:
    """Describe the holder recorded in the open lock file ``fd``, or ``None``.

    Reads through the descriptor already checked to be a regular file, never the path,
    which another user may have replaced since.
    """
    try:
        holder = json.loads(os.pread(fd, 4096, 0).decode("utf-8") or "null")
    except (OSError, ValueError):
        return None
    if not isinstance(holder, dict):
        return None
    return f"pid {holder.get('pid')} on {holder.get('host')} since {holder.get('since')}"
