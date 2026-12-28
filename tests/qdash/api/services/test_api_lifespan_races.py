"""API startup and shutdown stay safe when workers race or sweeps are mid-step."""

from __future__ import annotations

import asyncio
import threading
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock, patch

from qdash.api.lifespan import create_initial_admin
from qdash.api.services.agent.intervention import run_intervention_sweeper
from qdash.api.services.agent.intervention import sweeper as sweeper_module
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.identity.user import UserDocument

if TYPE_CHECKING:
    import pytest
    from pymongo.database import Database


def test_initial_admin_created_by_another_worker_is_not_an_error(
    init_db: Database[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QDASH_ADMIN_USERNAME", "admin")
    monkeypatch.setenv("QDASH_ADMIN_PASSWORD", "pw")
    UserDocument(
        username="admin", hashed_password="x", access_token="other", system_info=SystemInfoModel()
    ).insert()
    # This worker checked before the other one inserted.
    missing = MagicMock()
    missing.run.return_value = None
    stored = UserDocument.find_one({"username": "admin"})

    with (
        patch.object(UserDocument, "find_one", side_effect=[missing, stored]),
        patch("qdash.api.services.admin_bootstrap.ProjectService") as projects,
    ):
        create_initial_admin()

    projects.assert_not_called()
    assert init_db["user"].count_documents({"username": "admin"}) == 1


class _Steps:
    """Sweeper steps that record their calls and signal the test's event loop."""

    def __init__(self, release: threading.Event | None = None) -> None:
        self.calls: list[str] = []
        self.release = release
        self._waiters: dict[str, tuple[asyncio.AbstractEventLoop, asyncio.Event]] = {}

    def called(self, name: str) -> asyncio.Event:
        event = asyncio.Event()
        self._waiters[name] = (asyncio.get_running_loop(), event)
        return event

    def _record(self, name: str) -> None:
        self.calls.append(name)
        if name in self._waiters:
            loop, event = self._waiters[name]
            loop.call_soon_threadsafe(event.set)

    def pauses(self) -> int:
        self._record("pauses")
        if self.release is not None:
            self.release.wait(1.0)
            self.calls.append("pauses-done")
        return 0

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        service = MagicMock()
        service.materialize_pending_pauses.side_effect = self.pauses
        monkeypatch.setattr(sweeper_module, "AgentInterventionService", lambda: service)
        monkeypatch.setattr(sweeper_module, "AgentInterventionForumService", MagicMock)
        monkeypatch.setattr(
            sweeper_module, "expire_overdue_sessions", lambda: self._record("expire")
        )


def test_setting_stop_ends_the_intervention_sweeper(monkeypatch: pytest.MonkeyPatch) -> None:
    steps = _Steps()
    steps.install(monkeypatch)
    stop = threading.Event()

    async def run() -> bool:
        expired = steps.called("expire")
        task = run_intervention_sweeper(interval_seconds=0.01, stop=stop)
        await asyncio.wait_for(expired.wait(), timeout=2.0)
        stop.set()
        done, _ = await asyncio.wait({task}, timeout=2.0)
        return task in done and not task.cancelled()

    assert asyncio.run(run())


def test_a_cancelled_sweeper_waits_for_its_step_in_progress(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = threading.Event()
    steps = _Steps(release)
    steps.install(monkeypatch)
    stop = threading.Event()

    async def run() -> None:
        started = steps.called("pauses")
        task = run_intervention_sweeper(interval_seconds=0.01, stop=stop)
        await asyncio.wait_for(started.wait(), timeout=2.0)
        task.cancel()
        await asyncio.sleep(0.05)
        # The cancelled task is still waiting for the step it started.
        assert not task.done()
        release.set()
        await asyncio.wait({task}, timeout=2.0)
        assert task.done()
        # Checked here, before asyncio.run drains the executor and would let the step finish.
        assert "pauses-done" in steps.calls

    asyncio.run(run())

    # The loop ran nothing after the step in progress.
    assert steps.calls == ["pauses", "pauses-done"]
    assert stop.is_set()
