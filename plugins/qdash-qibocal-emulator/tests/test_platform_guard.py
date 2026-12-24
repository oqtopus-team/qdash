"""Qibolab platforms can be built on worker threads, one at a time."""

from __future__ import annotations

import signal
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from qdash_qibocal_emulator.backend.platform_guard import platform_construction


class PlatformLike:
    """Registers signal handlers on construction, as Qibolab's ``Platform.__post_init__`` does."""

    def __init__(self) -> None:
        signal.signal(signal.SIGTERM, self.termination_handler)
        signal.signal(signal.SIGINT, self.termination_handler)

    def termination_handler(self, signum: int, frame: object) -> None:
        raise AssertionError("never delivered in these tests")


def on_worker_thread(function):
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(function).result()


def test_a_worker_thread_cannot_build_a_platform_unguarded():
    with pytest.raises(ValueError, match="main thread"):
        on_worker_thread(PlatformLike)


def test_a_worker_thread_builds_a_platform_without_touching_the_handlers():
    before = (signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGINT))
    original = signal.signal

    def build() -> PlatformLike:
        with platform_construction():
            return PlatformLike()

    assert isinstance(on_worker_thread(build), PlatformLike)
    assert (signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGINT)) == before
    assert signal.signal is original


def test_the_main_thread_still_installs_the_handlers():
    before_term = signal.getsignal(signal.SIGTERM)
    before_int = signal.getsignal(signal.SIGINT)
    original = signal.signal
    try:
        with platform_construction():
            assert signal.signal is original
            platform = PlatformLike()
        assert signal.getsignal(signal.SIGTERM) == platform.termination_handler
    finally:
        signal.signal(signal.SIGTERM, before_term)
        signal.signal(signal.SIGINT, before_int)


def test_the_main_thread_installs_handlers_while_a_worker_holds_the_guard():
    entered = threading.Event()
    release = threading.Event()

    def hold() -> None:
        with platform_construction():
            entered.set()
            release.wait(timeout=5)

    before = signal.getsignal(signal.SIGTERM)
    with ThreadPoolExecutor(max_workers=1) as pool:
        held = pool.submit(hold)
        assert entered.wait(timeout=5)
        try:
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
            assert signal.getsignal(signal.SIGTERM) == signal.SIG_IGN
        finally:
            signal.signal(signal.SIGTERM, before)
            release.set()
        held.result()


def test_concurrent_builds_run_one_at_a_time_and_restore_signal():
    original = signal.signal
    lock = threading.Lock()
    inside = 0
    most_inside = 0

    def build(_: int) -> PlatformLike:
        nonlocal inside, most_inside
        with platform_construction():
            with lock:
                inside += 1
                most_inside = max(most_inside, inside)
            # Nested guards, as open_executor_session wraps load_platform.
            with platform_construction():
                platform = PlatformLike()
            with lock:
                inside -= 1
            return platform

    with ThreadPoolExecutor(max_workers=4) as pool:
        platforms = list(pool.map(build, range(16)))

    assert len(platforms) == 16
    assert most_inside == 1
    assert signal.signal is original
