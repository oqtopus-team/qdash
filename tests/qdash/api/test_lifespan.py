"""The API lifespan starts and stops its parts in order, even when the app body fails."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

import pytest
from fastapi import FastAPI

from qdash.api import lifespan as lifespan_module

if TYPE_CHECKING:
    import threading
    from collections.abc import Callable


class _Recorder:
    """Replaces the lifespan's collaborators and records the order they run in."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.stop: threading.Event | None = None
        self.triage = object()
        self.triage_passed: Any = None

    def _record(self, name: str) -> Callable[[], None]:
        return lambda: self.calls.append(name)

    async def _sweep(self, name: str) -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            # A sweeper finishes its step in progress before it ends.
            await asyncio.sleep(0)
            self.calls.append(f"{name} stopped")
            raise

    def _intervention_sweeper(self, *, stop: threading.Event) -> asyncio.Task[None]:
        self.calls.append("start intervention sweeper")
        self.stop = stop
        return asyncio.create_task(self._sweep("intervention sweeper"))

    def _lifecycle_sweeper(self, *, triage: object) -> asyncio.Task[None]:
        self.calls.append("start lifecycle sweeper")
        self.triage_passed = triage
        return asyncio.create_task(self._sweep("lifecycle sweeper"))

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        for name in ("setup_logging", "init_db", "create_initial_admin", "close_db"):
            monkeypatch.setattr(lifespan_module, name, self._record(name))
        monkeypatch.setattr(lifespan_module, "get_run_triage_service", lambda: self.triage)
        monkeypatch.setattr(lifespan_module, "run_intervention_sweeper", self._intervention_sweeper)
        monkeypatch.setattr(lifespan_module, "run_lifecycle_sweeper", self._lifecycle_sweeper)


STARTUP = [
    "setup_logging",
    "init_db",
    "create_initial_admin",
    "start intervention sweeper",
    "start lifecycle sweeper",
]


def _assert_shut_down(recorder: _Recorder) -> None:
    shutdown = recorder.calls[len(STARTUP) :]
    # Both sweepers have ended before the database closes; their relative order is free.
    assert sorted(shutdown[:2]) == ["intervention sweeper stopped", "lifecycle sweeper stopped"]
    assert shutdown[2:] == ["close_db"]
    assert recorder.stop is not None
    assert recorder.stop.is_set()


def test_lifespan_starts_in_order_and_stops_sweepers_before_closing_the_database(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorder = _Recorder()
    recorder.install(monkeypatch)

    async def run() -> None:
        async with lifespan_module.lifespan(FastAPI()):
            await asyncio.sleep(0)
            assert recorder.calls == STARTUP
            assert recorder.stop is not None
            assert not recorder.stop.is_set()

    asyncio.run(run())

    assert recorder.calls[: len(STARTUP)] == STARTUP
    assert recorder.triage_passed is recorder.triage
    _assert_shut_down(recorder)


def test_lifespan_shuts_down_when_the_app_body_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    recorder = _Recorder()
    recorder.install(monkeypatch)

    async def run() -> None:
        async with lifespan_module.lifespan(FastAPI()):
            # Lets the sweepers start, so shutdown has running tasks to cancel and await.
            await asyncio.sleep(0)
            raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        asyncio.run(run())

    assert recorder.calls[: len(STARTUP)] == STARTUP
    _assert_shut_down(recorder)
