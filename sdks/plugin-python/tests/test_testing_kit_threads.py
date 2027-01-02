"""The conformance kit drives backends on worker threads, as parallel runs do."""

from __future__ import annotations

import asyncio
import signal
import subprocess
import sys
import textwrap
import threading
import time
from typing import TYPE_CHECKING

import pytest
from typing_extensions import override

from qdash.plugin_sdk import PLUGIN_SDK_API_VERSION, BackendSpec, BaseBackend, PluginSpec
from qdash.plugin_sdk.stability import TESTING_API_STABILITY
from qdash.plugin_sdk.testing import assert_backend_thread_safe, run_plugin_conformance

if TYPE_CHECKING:
    from collections.abc import Callable


class ThreadSafeBackend(BaseBackend):
    name = "threads"

    def __init__(self) -> None:
        self.instance: object | None = None
        self.connected_on: str | None = None

    @override
    def connect(self) -> None:
        self.instance = object()
        self.connected_on = threading.current_thread().name

    @override
    def disconnect(self) -> None:
        self.instance = None

    @property
    def is_connected(self) -> bool:
        return self.instance is not None

    @override
    def version(self) -> str:
        return "threads 1"

    def get_instance(self) -> object:
        return self.instance


class SignalOnConnectBackend(ThreadSafeBackend):
    """Registers a signal handler on connect, as some hardware platforms do on setup."""

    @override
    def connect(self) -> None:
        signal.signal(signal.SIGINT, signal.getsignal(signal.SIGINT))
        super().connect()


class SignalOnConstructionBackend(ThreadSafeBackend):
    def __init__(self) -> None:
        super().__init__()
        signal.signal(signal.SIGINT, signal.getsignal(signal.SIGINT))


class GuardedSignalBackend(ThreadSafeBackend):
    """Installs the handler only on the main thread, the fix the check points to."""

    @override
    def connect(self) -> None:
        if threading.current_thread() is threading.main_thread():
            signal.signal(signal.SIGINT, signal.getsignal(signal.SIGINT))
        super().connect()


def _recording(created: list[ThreadSafeBackend]) -> Callable[[], BaseBackend]:
    def factory() -> BaseBackend:
        backend = ThreadSafeBackend()
        created.append(backend)
        return backend

    return factory


def test_thread_safe_backend_connects_concurrently_off_the_main_thread() -> None:
    created: list[ThreadSafeBackend] = []

    assert_backend_thread_safe(_recording(created), workers=3, expected_name="threads")

    assert len(created) == 3
    assert all(not backend.is_connected for backend in created)
    threads = {backend.connected_on for backend in created}
    assert threading.main_thread().name not in threads
    assert len(threads) == 3


def test_main_thread_only_backend_fails_where_it_calls_signal() -> None:
    signal.signal(signal.SIGINT, signal.getsignal(signal.SIGINT))  # Works on the main thread.

    with pytest.raises(AssertionError, match=r"connect\(\) raised ValueError") as connect:
        assert_backend_thread_safe(SignalOnConnectBackend)
    with pytest.raises(AssertionError, match="construction raised ValueError") as construction:
        assert_backend_thread_safe(SignalOnConstructionBackend)

    for error in (connect, construction):
        assert "signal only works in main thread" in str(error.value)
        assert "measures MUXes in parallel" in str(error.value)


def test_guarded_signal_handler_passes() -> None:
    assert_backend_thread_safe(GuardedSignalBackend)


def test_failed_worker_check_leaves_the_backend_disconnected() -> None:
    created: list[ThreadSafeBackend] = []

    def exercise(backend: BaseBackend) -> None:
        raise RuntimeError("not reentrant")

    with pytest.raises(AssertionError, match=r"exercise raised RuntimeError\('not reentrant'\)"):
        assert_backend_thread_safe(_recording(created), exercise=exercise)

    assert created
    assert all(not backend.is_connected for backend in created)


class ExitOnConnectBackend(ThreadSafeBackend):
    @override
    def connect(self) -> None:
        super().connect()
        raise SystemExit("backend initialization failed")


def test_system_exit_on_a_worker_fails_the_check_and_disconnects() -> None:
    created: list[ThreadSafeBackend] = []

    def factory() -> BaseBackend:
        backend = ExitOnConnectBackend()
        created.append(backend)
        return backend

    with pytest.raises(
        AssertionError, match=r"connect\(\) raised SystemExit\('backend initialization failed'\)"
    ):
        assert_backend_thread_safe(factory)

    assert len(created) == 2
    assert all(not backend.is_connected for backend in created)


@pytest.mark.parametrize("interrupt", [KeyboardInterrupt, asyncio.CancelledError])
def test_an_interrupt_on_a_worker_fails_the_check_and_disconnects(
    interrupt: type[BaseException],
) -> None:
    created: list[ThreadSafeBackend] = []

    def exercise(backend: BaseBackend) -> None:
        raise interrupt

    with pytest.raises(AssertionError, match=rf"exercise raised {interrupt.__name__}\(\)"):
        assert_backend_thread_safe(_recording(created), exercise=exercise)

    assert len(created) == 2
    assert all(not backend.is_connected for backend in created)


def test_system_exit_from_the_factory_fails_the_check() -> None:
    def factory() -> BaseBackend:
        raise SystemExit(4)

    with pytest.raises(AssertionError, match=r"construction raised SystemExit\(4\)"):
        assert_backend_thread_safe(factory)


def test_exercise_runs_on_each_connected_worker_backend() -> None:
    seen: list[tuple[str, bool]] = []
    lock = threading.Lock()

    def exercise(backend: BaseBackend) -> None:
        assert isinstance(backend, ThreadSafeBackend)
        with lock:
            seen.append((threading.current_thread().name, backend.is_connected))

    assert_backend_thread_safe(ThreadSafeBackend, workers=2, exercise=exercise)

    assert len(seen) == 2
    assert all(connected for _, connected in seen)
    assert threading.main_thread().name not in {name for name, _ in seen}


def test_worker_check_compares_the_declared_name() -> None:
    with pytest.raises(AssertionError, match="registered as backend 'other'"):
        assert_backend_thread_safe(ThreadSafeBackend, expected_name="other")


def test_worker_check_rejects_a_non_positive_worker_count() -> None:
    with pytest.raises(AssertionError, match="workers must be >= 1"):
        assert_backend_thread_safe(ThreadSafeBackend, workers=0)


def _plugin(backend_name: str) -> PluginSpec:
    return PluginSpec(
        id="threads-lab",
        name="Threads Lab",
        version="0.1.0",
        sdk_api_version=PLUGIN_SDK_API_VERSION,
        backends=(BackendSpec(name=backend_name, adapter="threads_lab.backend:Backend"),),
    )


class SignalThreadsBackend(SignalOnConnectBackend):
    name = "threads"


def test_run_plugin_conformance_checks_worker_threads_by_default() -> None:
    plugin = _plugin("threads")

    with pytest.raises(AssertionError, match="signal only works in main thread"):
        run_plugin_conformance(plugin, backend_factories={"threads": SignalThreadsBackend})

    report = run_plugin_conformance(
        plugin, backend_factories={"threads": SignalThreadsBackend}, check_worker_threads=False
    )
    assert report.backends == ("threads",)
    assert run_plugin_conformance(
        plugin, backend_factories={"threads": ThreadSafeBackend}
    ).backends == ("threads",)


def test_worker_thread_check_is_an_experimental_testing_api() -> None:
    assert TESTING_API_STABILITY["assert_backend_thread_safe"] == "experimental"


HUNG_FACTORY_SCRIPT = textwrap.dedent(
    """
    import threading

    from qdash.plugin_sdk.testing import assert_backend_thread_safe

    try:
        assert_backend_thread_safe(lambda: threading.Event().wait(), timeout=0.05)
    except AssertionError as err:
        print(err)
        raise SystemExit(3) from None
    """
)


def test_hung_worker_fails_the_check_without_hanging_process_exit() -> None:
    started = time.monotonic()

    result = subprocess.run(  # noqa: S603 - fixed argv, this interpreter
        [sys.executable, "-c", HUNG_FACTORY_SCRIPT],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert result.returncode == 3, result.stderr
    assert "did not finish within 0.05 seconds" in result.stdout
    assert time.monotonic() - started < 10
