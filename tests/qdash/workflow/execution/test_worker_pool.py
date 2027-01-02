"""The worker pool: inline with one worker, threads otherwise, first finished first."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from qdash.workflow.execution.worker_pool import WorkerPool


def test_one_worker_runs_inline_and_reports_errors_through_the_future():
    pool: WorkerPool[int] = WorkerPool()
    caller = threading.get_ident()
    ran_on: list[int] = []
    pool.submit(lambda: ran_on.append(threading.get_ident()) or 1)
    (done,) = pool.wait_any()
    assert done.result() == 1 and ran_on == [caller]

    def broken() -> int:
        raise OSError("disk gone")

    pool.submit(broken)
    (failed,) = pool.wait_any()
    with pytest.raises(OSError, match="disk gone"):
        failed.result()
    assert pool.wait_any() == set()


def test_several_workers_return_the_first_job_that_finishes():
    pool: WorkerPool[str] = WorkerPool(max_workers=2)
    release = threading.Event()

    def slow() -> str:
        release.wait(5)
        return "slow"

    pool.submit(slow)
    pool.submit(lambda: "fast")
    assert pool.free == 0
    with pytest.raises(RuntimeError, match="busy"):
        pool.submit(lambda: "third")
    first = pool.wait_any()
    assert [f.result() for f in first] == ["fast"] and pool.in_flight == 1
    release.set()
    (second,) = pool.wait_any()
    assert second.result() == "slow"
    pool.shutdown()


@pytest.mark.parametrize("workers", [0, -1, True])
def test_a_pool_needs_a_worker(workers):
    with pytest.raises(ValueError, match="max_workers"):
        WorkerPool(max_workers=workers)


def test_an_abandoned_pool_never_starts_a_queued_job():
    executor = ThreadPoolExecutor(max_workers=1)
    pool: WorkerPool[str] = WorkerPool(max_workers=2, executor=executor)
    release = threading.Event()
    started: list[str] = []

    def blocking() -> str:
        release.wait(5)
        return "first"

    pool.submit(blocking)
    queued = pool.submit(lambda: started.append("queued") or "queued")
    pool.shutdown(wait=False)
    release.set()
    executor.shutdown(wait=True)
    assert queued.cancelled() and started == []
