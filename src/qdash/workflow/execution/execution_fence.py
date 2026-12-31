"""Execution fences: a hardware task starts at most once, whatever replays it.

A fence is a file in a private directory. A worker claims it with ``O_CREAT | O_EXCL``
before it touches the hardware, so a second start of the same task (a scheduler that
replays it, a retry of a lost result) fails before it measures, atomically across the
worker processes of one host. The parallel step runners and the multiprocess batch runner use
it alike.

A fence's cancel marker, next to it, tells a task that already started to stop: before it
measures, and before it begins writing its results. A fence that is gone (its driver's
scope ended) cancels its task too.

The multiprocess batch runner holds its fences from the driver's side (:class:`ExecutionFence`):
the driver creates each before it sends the batch and keeps it open, and the worker that
runs the batch locks it (``flock``) for as long as it runs (:func:`hold_execution_fence`).
So the driver can tell whether the batch never started, still runs, or ended, whatever
became of the Dask client or the fence directory: the kernel releases the lock of a worker
that dies.
"""

from __future__ import annotations

import fcntl
import os
import shutil
import tempfile
import threading
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Generator

__all__ = [
    "ExecutionCancelledError",
    "ExecutionFence",
    "HardwareTaskReplayError",
    "cancel_execution",
    "claim_execution_fence",
    "execution_cancelled",
    "execution_fence_dir",
    "hold_execution_fence",
]

_STARTED = b"started"
_REVOKED = b"revoked"


class HardwareTaskReplayError(RuntimeError):
    """A hardware task was started again after an earlier start of it.

    Its first run may have died mid-measurement, so the hardware state is
    unknown and the task must not drive it again; ``abort_batch_retry`` stops the
    run instead of recording the chunk as failed.
    """

    abort_batch_retry = True


def claim_execution_fence(fence_path: str) -> None:
    """Atomically mark the hardware task of ``fence_path`` as started.

    Raises:
        HardwareTaskReplayError: It already started (the fence was claimed before).
    """
    try:
        descriptor = os.open(fence_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError as err:
        msg = (
            f"Refusing to replay hardware task {Path(fence_path).name}: it already "
            "started, and its earlier run may have left the hardware in an unknown state"
        )
        raise HardwareTaskReplayError(msg) from err
    os.close(descriptor)


class ExecutionCancelledError(RuntimeError):
    """A task's fence is gone: its driver's scope ended, so it must not start."""


def cancel_execution(fence_path: str) -> None:
    """Mark the task of ``fence_path`` cancelled (see :func:`execution_cancelled`). A fence
    directory that is already gone cancels the task as well."""
    with suppress(FileNotFoundError):
        Path(f"{fence_path}.cancelled").touch(mode=0o600)


def execution_cancelled(fence_path: str) -> bool:
    """Whether the task of ``fence_path`` was cancelled, or its fence is gone (the scope
    that made it ended): it must neither measure nor begin writing its results."""
    return Path(f"{fence_path}.cancelled").exists() or not Path(fence_path).exists()


class ExecutionFence:
    """A batch's fence as its driver holds it: created before the batch is sent, and kept
    open until its outcome is known, so the driver can watch the worker that runs it.

    Raises:
        FileExistsError: The fence exists already.
    """

    def __init__(self, path: str) -> None:
        self.path = path
        # Set first, so a fence that failed to open closes nothing when collected.
        self._lock = threading.Lock()
        """Serializes revoking, probing and closing: none acts on a closed descriptor."""
        self._fd: int | None = None
        self._fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)

    def _descriptor(self) -> int:
        if self._fd is None:
            raise RuntimeError(f"fence {self.path} is closed")
        return self._fd

    def revoke(self) -> bool:
        """Keep the batch from ever starting: ``True`` when it had not started (a worker
        that takes it now refuses it). One that started is cancelled instead (``False``):
        it measures nothing more, and writes only what it already began writing."""
        with self._lock:
            return self._revoke(self._descriptor())

    def _revoke(self, fd: int) -> bool:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            cancel_execution(self.path)
            return False
        try:
            content = os.pread(fd, 64, 0)
            if not content:
                os.pwrite(fd, _REVOKED, 0)
            if not content or content.startswith(_REVOKED):
                return True
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
        cancel_execution(self.path)
        return False

    def running(self) -> bool:
        """Whether a worker runs the batch now: it locked the fence and neither ended nor
        died (the kernel releases a dead process's lock)."""
        with self._lock:
            fd = self._descriptor()
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            fcntl.flock(fd, fcntl.LOCK_UN)
            return False

    def close(self) -> None:
        with self._lock:
            if self._fd is not None:
                os.close(self._fd)
                self._fd = None

    def __del__(self) -> None:
        # A fence nobody closed still never leaks its descriptor.
        self.close()


@contextmanager
def hold_execution_fence(fence_path: str) -> Generator[None]:
    """Start the task of ``fence_path`` in this process, holding its fence locked until the
    block ends (or the process dies).

    Raises:
        ExecutionCancelledError: The fence is gone: its driver's scope ended.
        HardwareTaskReplayError: The task started before, was revoked, or runs elsewhere.
    """
    try:
        fd = os.open(fence_path, os.O_RDWR)
    except FileNotFoundError as err:
        msg = f"Not starting hardware task {Path(fence_path).name}: its fence is gone"
        raise ExecutionCancelledError(msg) from err
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as err:
            msg = f"Refusing to replay hardware task {Path(fence_path).name}: it runs elsewhere"
            raise HardwareTaskReplayError(msg) from err
        content = os.pread(fd, 64, 0)
        if content.startswith(_REVOKED):
            msg = f"Not starting hardware task {Path(fence_path).name}: it was revoked"
            raise HardwareTaskReplayError(msg)
        if content:
            msg = (
                f"Refusing to replay hardware task {Path(fence_path).name}: it already "
                "started, and its earlier run may have left the hardware in an unknown state"
            )
            raise HardwareTaskReplayError(msg)
        os.pwrite(fd, _STARTED + f" {os.getpid()}".encode(), 0)
        yield
    finally:
        os.close(fd)


@contextmanager
def execution_fence_dir() -> Generator[str]:
    """A private directory for fences, removed with every fence in it on exit."""
    directory = tempfile.mkdtemp(prefix="qdash-hardware-fence-")
    try:
        yield directory
    finally:
        shutil.rmtree(directory, ignore_errors=True)
