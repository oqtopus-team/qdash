"""Run scheduled batches inline or on worker threads, and hand back the first that finishes.

:class:`WorkerPool` is what lets a driver keep several admitted batches in flight: it submits
a batch, then waits for *any* batch to finish, so the batches that became ready meanwhile
are dispatched at once instead of waiting for the slowest one. With one worker it runs each
batch inline, in the caller's thread, with no thread or serialization overhead.

A job on a worker thread runs in a copy of the submitting thread's context, so context
variables set there (a Prefect flow run's, say) reach it as they would inline.
"""

from __future__ import annotations

import contextvars
from concurrent.futures import FIRST_COMPLETED, Executor, Future, ThreadPoolExecutor, wait
from concurrent.futures import wait as wait_all
from typing import TYPE_CHECKING, Generic, TypeVar

if TYPE_CHECKING:
    from collections.abc import Callable

__all__ = ["WorkerPool"]

T = TypeVar("T")


class WorkerPool(Generic[T]):
    """At most ``max_workers`` jobs in flight; ``max_workers == 1`` runs them inline, unless
    ``threaded``.

    More workers run on ``executor``, a ``ThreadPoolExecutor`` of ``max_workers`` threads
    unless one is given. A job raising is not an error of the pool: :meth:`wait_any`
    returns its future, whose ``result()`` re-raises it. A ``threaded`` pool never runs a
    job on the caller's thread, so an interrupt there leaves the job running and tracked.
    """

    def __init__(
        self, max_workers: int = 1, executor: Executor | None = None, *, threaded: bool = False
    ) -> None:
        if isinstance(max_workers, bool) or max_workers < 1:
            raise ValueError(f"max_workers must be at least 1, not {max_workers}")
        self.max_workers = max_workers
        threads = max_workers > 1 or threaded
        self._owned = executor is None and threads
        self._executor = (
            executor
            if executor is not None
            else ThreadPoolExecutor(max_workers=max_workers)
            if threads
            else None
        )
        self._in_flight: set[Future[T]] = set()

    @property
    def in_flight(self) -> int:
        return len(self._in_flight)

    @property
    def free(self) -> int:
        return self.max_workers - len(self._in_flight)

    def submit(self, job: Callable[[], T]) -> Future[T]:
        """Start ``job``; inline, it has already finished when this returns."""
        if self.free <= 0:
            raise RuntimeError("every worker is busy")
        future: Future[T]
        if self._executor is not None:
            future = self._executor.submit(contextvars.copy_context().run, job)
        else:
            future = Future()
            try:
                future.set_result(job())
            except BaseException as err:
                future.set_exception(err)
        self._in_flight.add(future)
        return future

    def wait_any(self) -> set[Future[T]]:
        """Block until at least one job in flight finished; returns every finished one."""
        if not self._in_flight:
            return set()
        done, _ = wait(self._in_flight, return_when=FIRST_COMPLETED)
        self._in_flight -= done
        return set(done)

    def shutdown(self, *, wait: bool = True) -> None:
        """Release the threads this pool created, after the jobs in flight finish; with
        ``wait=False`` (an interrupt), without waiting for them or starting queued ones."""
        if wait and self._in_flight:
            wait_all(self._in_flight)
        for future in self._in_flight:
            # A queued job never starts; a running one finishes, but nobody waits for it.
            future.cancel()
        self._in_flight.clear()
        if self._owned and self._executor is not None:
            self._executor.shutdown(wait=wait, cancel_futures=not wait)
