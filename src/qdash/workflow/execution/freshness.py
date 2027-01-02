"""What an execution session must not trust: its backend session, unseen workers, and
writes it never verified.

- :class:`SessionFreshness` decides when a batch may reuse the backend's session and when
  the session must be set up again (:class:`SessionFingerprint`).
- :class:`WorkerHolds` keeps each worker process never seen to end, with its fence and
  why: it may still measure or write, so the session runs nothing until each one is seen
  to end or an operator confirms it ended.
- :class:`UnverifiedWrites` keeps, per parameter, the writes that did not succeed (or whose
  outcome was lost) and may land in the database all the same: whatever of theirs a read
  finds is held invalid, never taken for a verified value.
"""

from __future__ import annotations

import logging
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final, Literal

from qdash.workflow.execution.batch_runner import stored_parts

if TYPE_CHECKING:
    from collections.abc import Generator, Iterator, Mapping

    from qdash.plugin_sdk import BaseBackend
    from qdash.workflow.core.operation import ParamKey

__all__ = [
    "INTERRUPTED_WORKER_REASON",
    "MAX_UNVERIFIED_TASKS_PER_KEY",
    "SessionFingerprint",
    "SessionFreshness",
    "SessionReusePolicy",
    "Suspicion",
    "UnconfirmedWorkerError",
    "UnverifiedWrites",
    "WorkerHold",
    "WorkerHolds",
    "recreate_session",
]

logger = logging.getLogger(__name__)

SessionReusePolicy = Literal["none", "safe"]
"""``none`` recreates the backend session between batches; ``safe`` reuses it while its
freshness invariants hold (see :class:`SessionFreshness`)."""

INTERRUPTED_WORKER_REASON: Final = (
    "interrupted while running: the run stopped before its worker was seen to end"
)
"""Why a batch still running in a worker process when its run was interrupted is held."""

MAX_UNVERIFIED_TASKS_PER_KEY: Final = 64
"""How many writes that did not succeed are remembered per parameter (the oldest go)."""


# --- Backend session freshness -----------------------------------------------------


@dataclass(frozen=True)
class SessionFingerprint:
    """The configuration a backend session runs a batch with.

    ``revisions`` are the ``(present, revision)`` states of the ``hardware_sync_params`` of
    the run's targets: the values a session loads when it connects.
    """

    chip_id: str
    mode: str
    readout_duration: str
    targets: tuple[str, ...]
    revisions: tuple[tuple[ParamKey, tuple[bool, int]], ...]


@dataclass
class SessionFreshness:
    """Whether a batch may use the backend's current session as it is.

    The caller connects the session before the first batch, which then claims it. Under
    ``none``, every later batch gets a session of its own: it waits until no batch uses
    the current one, which is then recreated. Under ``safe``, a batch shares the session,
    also with batches still running, while it needs the same :class:`SessionFingerprint`
    and no batch on it failed or left the device in an unknown state; otherwise it waits
    for the session to be free and recreates it. After :meth:`invalidate`, the next batch
    recreates it whatever the policy, the first batch too.

    ``epoch`` counts the times the session was set up again or invalidated: a batch run in
    a worker process (see :mod:`qdash.workflow.execution.dask_executor`) carries it, and the
    worker sets its own session up again whenever it changed.
    """

    policy: SessionReusePolicy = "none"
    hardware_sync_params: tuple[str, ...] = ("control_frequency", "readout_frequency")
    active: SessionFingerprint | None = field(default=None, init=False)
    spoiled: bool = field(default=False, init=False)
    invalidated: bool = field(default=False, init=False)
    epoch: int = field(default=0, init=False)

    def admits(self, fingerprint: SessionFingerprint) -> bool:
        if self.invalidated:
            return False
        if self.active is None:
            return True
        return self.policy == "safe" and not self.spoiled and fingerprint == self.active

    def claim(self, fingerprint: SessionFingerprint) -> None:
        if self.active is None:
            self.active = fingerprint

    def recreated(self, fingerprint: SessionFingerprint) -> None:
        self.active, self.spoiled, self.invalidated = fingerprint, False, False
        self.epoch += 1

    def spoil(self) -> None:
        self.spoiled = True

    def invalidate(self) -> None:
        """The hardware was set up outside the session (by a barrier step, say)."""
        self.invalidated = True
        self.epoch += 1


def recreate_session(backend: BaseBackend, fingerprint: SessionFingerprint) -> None:
    """The default ``recreate``; a backend whose session depends on ``fingerprint`` needs
    one of its own."""
    backend.disconnect()
    backend.connect()


# --- Worker processes never seen to end ----------------------------------------------


class UnconfirmedWorkerError(RuntimeError):
    """A worker process was never seen to end: it may still measure or write, so nothing
    runs until an operator confirmed it ended (see
    :meth:`~qdash.workflow.execution.session.ExecutionSession.confirm_worker_finished`).
    ``workers`` maps each such batch to its fence path (``None``: unknown) and why it is
    held; ``action`` says what an operator does about it, where the session's own release
    does not apply."""

    def __init__(
        self, workers: Mapping[str, tuple[str | None, str]], *, action: str | None = None
    ) -> None:
        self.workers = dict(workers)
        listed = "; ".join(
            f"batch {batch_id} (fence {fence or 'unknown'}: {reason})"
            for batch_id, (fence, reason) in sorted(self.workers.items())
        )
        default = (
            "Check that each one ended (its fence is no longer held), then call "
            "confirm_worker_finished(batch_id) for each batch"
        )
        super().__init__(
            "the worker processes of these batches were never seen to end: "
            f"{listed}. {action or default}"
        )


@dataclass(frozen=True)
class WorkerHold:
    """Why a batch's worker process is held, and the fence it holds while it runs the
    batch (``None``: unknown), which tells an operator whether it still does."""

    reason: str
    fence_path: str | None = None


class WorkerHolds:
    """The worker processes of a session never seen to end, by batch.

    ``lock`` also guards whatever else the session decides together with them (sending a
    batch, the workers of an interrupted run still finishing), so no worker is recorded
    between such a decision and what it allows.
    """

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self._held: dict[str, WorkerHold] = {}

    def __bool__(self) -> bool:
        with self.lock:
            return bool(self._held)

    def batches(self) -> tuple[str, ...]:
        """The held batches, sorted."""
        with self.lock:
            return tuple(sorted(self._held))

    def details(self) -> dict[str, tuple[str | None, str]]:
        """Each held batch with its fence path (``None``: unknown) and why it is held."""
        with self.lock:
            return {batch: (hold.fence_path, hold.reason) for batch, hold in self._held.items()}

    def hold(self, batch_id: str, reason: str, fence_path: str | None = None) -> None:
        """Hold the worker of ``batch_id`` for ``reason``, replacing any hold of it."""
        with self.lock:
            self._held[batch_id] = WorkerHold(reason, fence_path)

    def hold_interrupted(self, batch_id: str, fence_path: str | None) -> None:
        """Hold the worker of ``batch_id``, still running when its run was interrupted (see
        :data:`INTERRUPTED_WORKER_REASON`), unless it is held already: a hold for a lost
        outcome is never replaced by this weaker one, which its worker's own outcome lifts
        (see :meth:`seen_to_end`)."""
        with self.lock:
            self._held.setdefault(batch_id, WorkerHold(INTERRUPTED_WORKER_REASON, fence_path))

    def seen_to_end(self, batch_id: str) -> None:
        """The worker of ``batch_id``, held because its run was interrupted while it ran,
        returned its outcome: it ended, so that hold is lifted. A hold for any other reason
        (its outcome was lost) stays until an operator confirms it."""
        with self.lock:
            hold = self._held.get(batch_id)
            if hold is not None and hold.reason == INTERRUPTED_WORKER_REASON:
                del self._held[batch_id]

    def release(self, batch_id: str, *, missing_ok: bool = False) -> None:
        """Operator action: the worker of ``batch_id`` was checked (its fence is no longer
        held, or its process is gone) and has ended.

        Raises:
            KeyError: No worker of ``batch_id`` is held and not ``missing_ok``, so nothing
                was confirmed (a typo must not look like a release).
        """
        with self.lock:
            if batch_id not in self._held:
                if missing_ok:
                    return
                held = ", ".join(sorted(self._held)) or "none"
                msg = f"no worker of batch {batch_id!r} is held (held: {held})"
                raise KeyError(msg)
            del self._held[batch_id]
        logger.warning("The worker of batch %s was confirmed ended by an operator", batch_id)

    @contextmanager
    def unless_held(self) -> Generator[bool]:
        """Whether nothing is held, decided and kept so until the block ends: no hold is
        recorded meanwhile."""
        with self.lock:
            yield not self._held


# --- Writes never verified -----------------------------------------------------------


@dataclass
class Suspicion:
    """The writes to one parameter that did not succeed and may land all the same.

    ``untagged`` is why one whose value carried no task ID was suspected: the next read
    holds whatever revision landed since. ``tasks`` are the task IDs the values of failed
    writes carry, each with why: such a value is held whenever it lands. ``lost`` is why a
    write of a batch whose outcome was lost was planned, with the ``(present, revision)``
    state when it was sent: any revision past it is held.
    """

    untagged: str | None = None
    tasks: dict[str, str] = field(default_factory=dict)
    lost: tuple[str, tuple[bool, int]] | None = None

    def __bool__(self) -> bool:
        return self.untagged is not None or bool(self.tasks) or self.lost is not None


class UnverifiedWrites:
    """Per parameter, the writes a session never verified (see :class:`Suspicion`)."""

    def __init__(self) -> None:
        self._by_key: dict[ParamKey, Suspicion] = {}

    def __iter__(self) -> Iterator[ParamKey]:
        return iter(list(self._by_key))

    def __contains__(self, key: object) -> bool:
        return key in self._by_key

    def get(self, key: ParamKey) -> Suspicion:
        """What is suspected of ``key`` (an empty :class:`Suspicion`: nothing)."""
        return self._by_key.get(key) or Suspicion()

    def _update(self, key: ParamKey) -> Suspicion:
        return self._by_key.setdefault(key, Suspicion())

    def _tidy(self, key: ParamKey) -> None:
        found = self._by_key.get(key)
        if found is not None and not found:
            del self._by_key[key]

    def suspect(self, keys: Mapping[ParamKey, str | None], *, by: str) -> None:
        """Note that an unacknowledged write that did not succeed may have reached ``keys``
        (each with the task ID its value carries). At most
        :data:`MAX_UNVERIFIED_TASKS_PER_KEY` task IDs are kept per key, the oldest going."""
        for key, task_id in keys.items():
            found = self._update(key)
            if task_id is None:
                found.untagged = by
                continue
            # Only a new task ID makes room: one known already keeps its place.
            if task_id not in found.tasks and len(found.tasks) >= MAX_UNVERIFIED_TASKS_PER_KEY:
                del found.tasks[next(iter(found.tasks))]
            found.tasks[task_id] = by

    def lose(self, key: ParamKey, by: str, baseline: tuple[bool, int]) -> None:
        """A batch whose outcome was lost was planned to write ``key``, which was in the
        ``baseline`` state when it was sent."""
        self._update(key).lost = (by, baseline)

    def wrote(self, key: ParamKey, state: tuple[bool, int]) -> None:
        """The session itself left ``key`` in ``state``: a lost write has not landed by then, or
        was overwritten, so only what comes after ``state`` can still be one."""
        found = self._by_key.get(key)
        if found is not None and found.lost is not None:
            found.lost = (found.lost[0], state)

    def verified(self, key: ParamKey) -> None:
        """``key`` was calibrated again and verified: a lost write before no longer
        matters."""
        found = self._by_key.get(key)
        if found is not None:
            found.lost = None
            self._tidy(key)

    def lost_landed(self, key: ParamKey, state: tuple[bool, int]) -> str | None:
        """Why the value read for ``key`` in ``state`` comes from a lost write (a revision
        past the one seen when it was sent), or ``None``; that write is then forgotten."""
        found = self._by_key.get(key)
        if found is None or found.lost is None:
            return None
        by, baseline = found.lost
        if not state[0] or state == baseline:
            return None
        found.lost = None
        self._tidy(key)
        return by

    def take(self, key: ParamKey, item: object) -> str | None:
        """Why the value ``item`` read for ``key`` may come from a write that did not
        succeed, or ``None``: known by the task ID it carries, else (for a write whose value
        carried none) whatever was read next. The record that matched is forgotten."""
        found = self._by_key.get(key)
        if found is None:
            return None
        task_id = stored_parts(item)[2]
        by = found.tasks.pop(task_id, None) if task_id is not None else None
        if by is None:
            by, found.untagged = found.untagged, None
        self._tidy(key)
        return by
