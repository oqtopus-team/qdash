"""Run as an isolated worker that borrows its owner's Execution."""

from __future__ import annotations

import contextlib
import gc
from typing import TYPE_CHECKING

from qdash.workflow.service._internal.memory_logging import (
    log_memory_usage,
    optional_run_logger,
)
from qdash.workflow.service._internal.runtime.runtime import ExecutionRuntime

if TYPE_CHECKING:
    from collections.abc import Generator

    from qdash.workflow.service._internal.settings import WorkerSpec


@contextlib.contextmanager
def borrowed_session(spec: WorkerSpec, qids: list[str]) -> Generator[ExecutionRuntime, None, None]:
    """Run as an isolated worker of ``spec``'s owner for ``qids``.

    The worker inherits every measurement setting and the MUX mapping of its
    owner and borrows the owner's Execution and reservation. Leaving the block only releases the
    worker's backend: the owner records the terminal status, updates chip
    history, pushes to GitHub and releases the reservation.

    Memory usage is logged (best effort) after the session initializes, before
    it releases its backend, and after garbage collection, so worker RSS growth
    across rounds is visible in the run logs.
    """
    session = ExecutionRuntime(
        spec.settings,
        lease=spec.lease,
        mux_mapping=spec.mux_mapping.to_mapping(),
    )
    session._initialize(qids)
    logger = optional_run_logger()
    log_memory_usage(logger, "worker_session_initialized", qids=len(qids))
    try:
        yield session
    finally:
        log_memory_usage(logger, "worker_session_before_release", qids=len(qids))
        session.release_borrowed()
        # A worker process serves many MUX rounds; collect the round's cyclic
        # garbage (figures, sweep arrays) so its RSS does not drift upward.
        gc.collect()
        log_memory_usage(logger, "worker_session_after_gc", qids=len(qids))
