"""Serialize saves of one flow across the API processes on this host."""

from __future__ import annotations

import asyncio
import hashlib
import tempfile
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING

from filelock import FileLock, Timeout

from qdash.api.lib.errors import ExternalDependencyError

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

# How long a save waits for another save of the same flow before giving up.
_LOCK_TIMEOUT_SECONDS = 120.0
_LOCK_POLL_SECONDS = 0.05


class FlowSaveLock:
    """One lock file per flow, shared by the API worker processes of one host.

    The source lives in MongoDB, but a save also replaces the flow's Prefect deployment, so
    two saves of one flow must not interleave. Lock files hold no data and live in a private
    directory, by default under the system temporary directory.
    """

    def __init__(self, lock_dir: Path | None = None) -> None:
        self._lock_dir = lock_dir or Path(tempfile.gettempdir()) / "qdash-flow-save-locks"

    def lock_path(self, project_id: str, name: str) -> Path:
        """The lock file of one flow."""
        # Hashed so any project ID maps to one safe file name without collisions.
        digest = hashlib.sha256(f"{project_id}\0{name}".encode()).hexdigest()
        return self._lock_dir / f"{digest}.lock"

    @asynccontextmanager
    async def hold(self, project_id: str, name: str) -> AsyncGenerator[None, None]:
        """Hold the save lock of one flow.

        The lock is polled rather than awaited in a worker thread, so a cancelled request
        never leaves a thread holding it.
        """
        self._lock_dir.mkdir(parents=True, exist_ok=True)
        lock = FileLock(self.lock_path(project_id, name), timeout=0)
        deadline = time.monotonic() + _LOCK_TIMEOUT_SECONDS
        while True:
            try:
                lock.acquire(timeout=0)
                break
            except Timeout:
                if time.monotonic() >= deadline:
                    raise ExternalDependencyError(
                        f"Flow '{name}' is being saved by another request; try again"
                    ) from None
                await asyncio.sleep(_LOCK_POLL_SECONDS)
        try:
            yield
        finally:
            lock.release()
