"""Worker-thread conformance check for backends, re-exported by ``qdash.plugin_sdk.testing``."""

from __future__ import annotations

import asyncio
import threading
import time
from contextlib import suppress
from typing import TYPE_CHECKING, Final

from qdash.plugin_sdk._testing_resources import check as _check
from qdash.plugin_sdk._testing_resources import fail as _fail
from qdash.plugin_sdk.backend import BaseBackend

if TYPE_CHECKING:
    from collections.abc import Callable

_THREAD_NAME_PREFIX: Final = "qdash-conformance-worker"
_DEFAULT_TIMEOUT_SECONDS: Final = 120.0
_WORKER_THREAD_HINT: Final = (
    "QDash builds and connects backends on worker threads, for example under "
    "parallel_by_mux, so a backend must not call main-thread-only APIs such as "
    "signal.signal(); guard them with threading.current_thread() is "
    "threading.main_thread(), or move them out of construction and connect()"
)
# Everything that ends one worker: SystemExit, an interrupt, or a cancellation raised on a
# worker ends only that thread, so it is recorded as a failed check instead of escaping it.
_WORKER_FAILURES: Final = (Exception, SystemExit, KeyboardInterrupt, asyncio.CancelledError)


def _drive_on_worker(
    backend_factory: Callable[[], BaseBackend],
    expected_name: str | None,
    exercise: Callable[[BaseBackend], object] | None,
    start: threading.Barrier,
) -> None:
    """Build, connect, use, and disconnect one backend on the calling worker thread."""
    worker = threading.current_thread().name
    _check(
        worker != threading.main_thread().name,
        "The worker-thread check must not run on the main thread",
    )
    # Start every worker together so the backends really connect concurrently.
    with suppress(threading.BrokenBarrierError):
        start.wait()
    step = "construction"
    backend: BaseBackend | None = None
    try:
        backend = backend_factory()
        _check(
            isinstance(backend, BaseBackend),
            f"The backend factory returned {type(backend).__name__} on worker thread "
            f"{worker!r}, not a BaseBackend",
        )
        owner = f"Backend {backend.name!r} ({type(backend).__name__})"
        if expected_name is not None:
            _check(
                backend.name == expected_name,
                f"{owner} is registered as backend {expected_name!r}; QDash matches tasks "
                "and results by name, so the two must agree",
            )
        step = "connect()"
        backend.connect()
        _check(
            backend.is_connected is True,
            f"{owner} reports is_connected {backend.is_connected!r} after connect() on "
            f"worker thread {worker!r}",
        )
        step = "version()"
        backend.version()
        step = "get_instance()"
        backend.get_instance()
        if exercise is not None:
            step = "exercise"
            exercise(backend)
        step = "disconnect()"
        backend.disconnect()
        _check(
            not backend.is_connected,
            f"{owner} reports is_connected True after disconnect() on worker thread {worker!r}",
        )
    except AssertionError:
        _release(backend)
        raise
    except _WORKER_FAILURES as err:
        _release(backend)
        _fail(f"Backend {step} raised {err!r} on worker thread {worker!r}. {_WORKER_THREAD_HINT}")
    except BaseException:
        # Anything else still propagates, but never leaves a backend connected.
        _release(backend)
        raise


def _release(backend: BaseBackend | None) -> None:
    """Disconnect a backend a failed check left connected; the check's error wins."""
    if backend is not None:
        with suppress(Exception):
            backend.disconnect()


def assert_backend_thread_safe(
    backend_factory: Callable[[], BaseBackend],
    *,
    workers: int = 2,
    expected_name: str | None = None,
    exercise: Callable[[BaseBackend], object] | None = None,
    timeout: float = _DEFAULT_TIMEOUT_SECONDS,
) -> None:
    """Assert that backends build and connect concurrently on worker threads.

    QDash does not always drive a backend from the main thread: ``parallel_by_mux`` and
    other parallel executions build, connect, and use one backend per worker thread at the
    same time. A library that registers a signal handler on construction or connection,
    as some hardware platforms do, then fails with ``ValueError: signal only works in main
    thread`` in a live run. This check finds that up front.

    ``workers`` threads, none of them the main thread, each build a backend with
    ``backend_factory``, connect it, call ``version()`` and ``get_instance()``, run
    ``exercise`` on it when given, and disconnect it. Every backend that returns is left
    disconnected. The workers are daemon threads: Python cannot kill a thread, so a worker
    still blocked after ``timeout`` keeps running, and its backend is never disconnected,
    but it does not keep the process from exiting.

    Args:
        backend_factory: Builds a backend the way the plugin's adapter does. It is called
            once on each worker thread.
        workers: How many worker threads drive a backend concurrently; at least 1.
        expected_name: The backend name the plugin's ``BackendSpec`` declares.
        exercise: Called with each connected backend on its worker thread, for example to
            run a calibration step the plugin expects to work in parallel.
        timeout: Seconds to wait for the workers before the check fails.

    Raises:
        AssertionError: A worker fails to build, connect, use, or disconnect its backend,
            raises any exception, ``SystemExit``, ``KeyboardInterrupt``, and
            ``asyncio.CancelledError`` included, or does not finish within ``timeout``.
    """
    _check(isinstance(workers, int) and workers >= 1, f"workers must be >= 1, got {workers!r}")
    start = threading.Barrier(workers, timeout=timeout)
    failures: dict[int, str] = {}
    # Only a worker that returned normally passed; one that ended any other way failed.
    completed: set[int] = set()
    lock = threading.Lock()

    def run(index: int) -> None:
        try:
            _drive_on_worker(backend_factory, expected_name, exercise, start)
        # The thread boundary reports every failure; any other abnormal exit leaves the
        # worker out of ``completed`` and is reported below.
        except _WORKER_FAILURES as err:
            with lock:
                failures[index] = str(err) or repr(err)
        else:
            with lock:
                completed.add(index)

    # Daemon threads, unlike a ThreadPoolExecutor's, are not joined at interpreter exit, so
    # a worker blocked forever cannot hang the test process after the check fails.
    threads = [
        threading.Thread(
            target=run, args=(index,), name=f"{_THREAD_NAME_PREFIX}-{index}", daemon=True
        )
        for index in range(workers)
    ]
    for thread in threads:
        thread.start()
    deadline = time.monotonic() + timeout
    for thread in threads:
        thread.join(max(0.0, deadline - time.monotonic()))
    errors: list[str] = []
    for index, thread in enumerate(threads):
        if thread.is_alive():
            errors.append(
                f"Worker thread {thread.name!r} did not finish within {timeout} seconds; the "
                "backend may block when built or connected off the main thread. The thread "
                "cannot be stopped, so its backend was not disconnected"
            )
        else:
            with lock:
                failure = failures.get(index)
                passed = index in completed
            if failure is not None:
                errors.append(failure)
            elif not passed:
                errors.append(
                    f"Worker thread {thread.name!r} ended without finishing the check or "
                    "reporting an error"
                )
    if errors:
        _fail("\n".join(dict.fromkeys(errors)))
