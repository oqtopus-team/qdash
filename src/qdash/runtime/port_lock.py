"""Reserve the ports of a local instance across every home of this user on the host.

``instance_lock`` keeps two supervisors off one home; :class:`PortLock` keeps two homes off one
port. Caddy binds with ``SO_REUSEPORT``, so a second Caddy of the same user would start on a
taken port without an error and take over its requests. A check that the port is free cannot
prevent that: two instances may both check before either listens. The lock is therefore taken
before the check and held until the instance has stopped. The system drops it with the process.

The lock files are in ``/tmp/qdash-port-locks-<uid>``. The path is fixed on purpose: ports belong
to the host, so no variable that may differ between two instances, such as ``HOME``,
``XDG_CACHE_HOME``, or ``TMPDIR``, may move it. Because everyone can write to ``/tmp``, the
directory is used only when it is a real directory of this user that nobody else can enter.
"""

from __future__ import annotations

import contextlib
import os
import stat
from pathlib import Path
from typing import TYPE_CHECKING

from qdash.runtime.instance import SupervisorError

if TYPE_CHECKING:
    from filelock import BaseFileLock

LOCKS_PARENT = Path("/tmp")  # noqa: S108 - check_private_directory guards what is used in it
PROBE_GRACE_SECONDS = 1.0
"""How long :meth:`PortLock.acquire` waits: longer than :func:`port_reserved` holds a lock."""


class PortReservedError(SupervisorError):
    """Another running or starting instance has reserved the port."""


class LockDirectoryError(SupervisorError):
    """The lock directory cannot be created, or is not private to this user."""


def locks_dir() -> Path:
    """The lock directory of this user, the same for every process of theirs on the host."""
    return LOCKS_PARENT / f"qdash-port-locks-{os.geteuid()}"


def check_private_directory(directory: Path) -> None:
    """Raise :class:`LockDirectoryError` unless ``directory`` is this user's own, mode 0700.

    ``lstat`` does not follow a link. Once the check passes, the sticky bit of ``/tmp`` keeps
    other users from replacing the directory, and its mode keeps them from its files.
    """
    status = directory.lstat()
    if not stat.S_ISDIR(status.st_mode):
        problem = "is not a directory"
    elif status.st_uid != os.geteuid():
        problem = "belongs to another user"
    elif stat.S_IMODE(status.st_mode) != 0o700:
        problem = "does not have mode 0700"
    else:
        return
    msg = f"{directory} {problem}, so QDash cannot reserve ports there; remove it"
    raise LockDirectoryError(msg)


def _create_private_directory(directory: Path) -> None:
    with contextlib.suppress(FileExistsError):
        directory.mkdir(mode=0o700)
    check_private_directory(directory)


def _file_lock(directory: Path, port: int) -> BaseFileLock:
    from filelock import FileLock

    return FileLock(str(directory / f"port-{port}.lock"), thread_local=False)


class PortLock:
    """The reservation of one port; a context manager that holds it for the block.

    ``directory`` replaces :func:`locks_dir`, for tests.
    """

    def __init__(self, port: int, directory: Path | None = None) -> None:
        self.port = port
        self._directory = locks_dir() if directory is None else directory
        self._lock = _file_lock(self._directory, port)

    def acquire(self) -> None:
        """Reserve the port; does nothing when this object already holds it.

        Raises :class:`PortReservedError` when another instance holds it.
        """
        from filelock import Timeout

        if self._lock.is_locked:
            return
        try:
            _create_private_directory(self._directory)
            self._lock.acquire(timeout=PROBE_GRACE_SECONDS)
        except Timeout as exc:
            msg = (
                f"port {self.port} is already in use by another qdash server that is running or "
                "starting; stop it or choose another port"
            )
            raise PortReservedError(msg) from exc
        except (OSError, NotImplementedError) as exc:
            msg = f"could not reserve port {self.port} in {self._directory}: {exc}"
            raise LockDirectoryError(msg) from exc

    def release(self) -> None:
        """Give the port back; does nothing when this object does not hold it."""
        self._lock.release()

    def __enter__(self) -> PortLock:
        self.acquire()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.release()


def port_reserved(port: int, directory: Path | None = None) -> bool:
    """Whether another instance holds the reservation of ``port``, listening on it or not yet.

    An unusable lock directory counts as no reservation: :meth:`PortLock.acquire` reports it.
    """
    from filelock import Timeout

    directory = locks_dir() if directory is None else directory
    try:
        check_private_directory(directory)
        if not (directory / f"port-{port}.lock").exists():
            return False
        lock = _file_lock(directory, port)
        lock.acquire(timeout=0)
    except Timeout:
        return True
    except (LockDirectoryError, OSError, NotImplementedError):
        return False
    lock.release()
    return False
