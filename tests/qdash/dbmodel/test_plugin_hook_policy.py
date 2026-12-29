"""The stored plugin hook settings decide which events a process delivers."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import mongomock
import pytest

import qdash.api.db.session as db_session
from qdash.common.plugins import EventBus
from qdash.dbmodel import initialize, plugin_hook_policy
from qdash.dbmodel.plugin_hook_policy import (
    HOOK_SETTINGS_TTL_SECONDS,
    allows_hook_delivery,
    install_hook_delivery_policy,
    invalidate_hook_settings_cache,
)
from qdash.dbmodel.workspace.plugin_hook_setting import PluginHookSettingDocument
from qdash.repository.plugin_hook_setting import MongoPluginHookSettingRepository

if TYPE_CHECKING:
    from collections.abc import Iterator

NOW = datetime(2026, 1, 2, 3, 4, tzinfo=UTC)


class Clocks:
    """The wall clock of mutes and the monotonic clock of the cache."""

    def __init__(self) -> None:
        self.wall = NOW
        self.monotonic = 100.0


@pytest.fixture(autouse=True)
def clocks(monkeypatch: pytest.MonkeyPatch) -> Iterator[Clocks]:
    clocks = Clocks()
    monkeypatch.setattr(plugin_hook_policy, "now", lambda: clocks.wall)
    monkeypatch.setattr(plugin_hook_policy, "_clock", lambda: clocks.monotonic)
    invalidate_hook_settings_cache()
    yield clocks
    invalidate_hook_settings_cache()


def _store(**fields: Any) -> None:
    PluginHookSettingDocument(plugin_id="lab", hook_name="notify", **fields).insert()


def _allows(event_type: str = "task.failed") -> bool:
    return allows_hook_delivery("lab", "notify", event_type)


@pytest.mark.usefixtures("init_db")
class TestPolicy:
    def test_a_hook_without_settings_receives_every_event(self) -> None:
        assert _allows()

    def test_settings_apply_to_their_own_hook_only(self) -> None:
        _store(enabled=False)

        assert not _allows()
        assert allows_hook_delivery("lab", "other", "task.failed")
        assert allows_hook_delivery("other", "notify", "task.failed")

    def test_events_lists_the_only_events_delivered(self) -> None:
        _store(events=["task.failed"])

        assert _allows("task.failed")
        assert not _allows("task.completed")

    def test_an_empty_event_list_delivers_nothing(self) -> None:
        _store(events=[])

        assert not _allows()

    def test_a_mute_ends_without_reading_the_settings_again(self, clocks: Clocks) -> None:
        _store(muted_until=NOW + timedelta(seconds=1))

        assert not _allows()
        clocks.wall = NOW + timedelta(seconds=1)
        assert _allows()

    def test_a_change_applies_once_the_cache_expires(self, clocks: Clocks) -> None:
        assert _allows()
        _store(enabled=False)

        clocks.monotonic += HOOK_SETTINGS_TTL_SECONDS - 0.1
        assert _allows()
        clocks.monotonic += 0.1
        assert not _allows()

    def test_a_change_applies_at_once_after_an_invalidation(self) -> None:
        assert _allows()
        _store(enabled=False)
        invalidate_hook_settings_cache()

        assert not _allows()

    def test_repository_writes_apply_at_once_and_keep_one_document(self) -> None:
        repository = MongoPluginHookSettingRepository()
        assert _allows()

        for enabled in (True, False):
            repository.upsert(
                "lab", "notify", enabled=enabled, muted_until=None, events=None, updated_by="root"
            )
        assert not _allows()
        assert PluginHookSettingDocument.count() == 1

        repository.delete("lab", "notify")
        assert _allows()


def test_an_unreadable_database_allows_delivery_and_is_tried_once_per_ttl(
    monkeypatch: pytest.MonkeyPatch, clocks: Clocks, caplog: pytest.LogCaptureFixture
) -> None:
    attempts: list[None] = []

    def fail() -> None:
        attempts.append(None)
        raise RuntimeError("not bound")

    monkeypatch.setattr(PluginHookSettingDocument, "find_all", fail)

    assert _allows()
    assert _allows()
    assert len(attempts) == 1
    assert "Cannot read the plugin hook settings" in caplog.text

    clocks.monotonic += HOOK_SETTINGS_TTL_SECONDS
    assert _allows()
    assert len(attempts) == 2


@pytest.fixture
def bus(monkeypatch: pytest.MonkeyPatch) -> EventBus:
    bus = EventBus()
    monkeypatch.setattr(plugin_hook_policy, "get_event_bus", lambda: bus)
    return bus


def test_installing_the_policy_sets_the_bus_filter(bus: EventBus) -> None:
    install_hook_delivery_policy()

    assert bus._hook_filter is allows_hook_delivery


def test_worker_initialization_installs_the_policy(
    bus: EventBus, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ENV", "local")
    monkeypatch.setattr(initialize, "_initialized", False)
    monkeypatch.setattr(initialize, "_client", mongomock.MongoClient())
    monkeypatch.setattr(initialize, "init_odm", lambda **_: None)

    initialize.initialize()

    assert bus._hook_filter is allows_hook_delivery


def test_api_initialization_installs_the_policy(
    bus: EventBus, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ENV", "local")
    monkeypatch.setattr(db_session, "_database", None)
    monkeypatch.setattr(db_session, "_client", mongomock.MongoClient())
    monkeypatch.setattr(db_session, "init_odm", lambda **_: None)

    db_session.init_db()

    assert bus._hook_filter is allows_hook_delivery
