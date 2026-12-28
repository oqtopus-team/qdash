"""Tests for the shared write-time document lookups."""

from collections.abc import Callable
from typing import Any

import pytest

from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.hardware.chip import ChipDocument
from qdash.dbmodel.identity.user import UserDocument
from qdash.repository import lookups
from qdash.repository.cooldown import MongoCooldownRepository
from qdash.repository.lookups import clear_lookup_caches, current_cooldown_id, user_id_for_username
from qdash.repository.user import MongoUserRepository


def test_user_id_for_username_resolves_known_users_only(init_db) -> None:
    user = UserDocument(
        username="alice",
        hashed_password="hashed",
        access_token="token",
        system_info=SystemInfoModel(),
    )
    user.insert()

    assert user_id_for_username("alice") == user.user_id
    assert user_id_for_username("bob") is None
    assert user_id_for_username("") is None
    assert user_id_for_username(None) is None


def test_current_cooldown_id_reads_the_chip_in_its_project(init_db) -> None:
    ChipDocument(
        project_id="project-1",
        username="alice",
        chip_id="chip-1",
        size=64,
        current_cooldown_id="cd-1",
        system_info=SystemInfoModel(),
    ).insert()
    ChipDocument(
        project_id="project-1",
        username="alice",
        chip_id="chip-2",
        size=64,
        system_info=SystemInfoModel(),
    ).insert()

    assert current_cooldown_id(project_id="project-1", chip_id="chip-1") == "cd-1"
    assert current_cooldown_id(project_id="project-1", chip_id="chip-2") == ""
    assert current_cooldown_id(project_id="project-2", chip_id="chip-1") == ""
    assert current_cooldown_id(project_id=None, chip_id="chip-1") == ""
    assert current_cooldown_id(project_id="project-1", chip_id=None) == ""


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _count_find_one(
    monkeypatch: pytest.MonkeyPatch, document: type[ChipDocument] | type[UserDocument]
) -> list[object]:
    calls: list[object] = []
    find_one = document.find_one

    def counting(*args: Any, **kwargs: Any) -> Any:
        calls.append(args)
        return find_one(*args, **kwargs)

    monkeypatch.setattr(document, "find_one", counting)
    return calls


def _chip(chip_id: str = "chip-1", cooldown_id: str | None = "cd-1") -> ChipDocument:
    chip = ChipDocument(
        project_id="project-1",
        username="alice",
        chip_id=chip_id,
        size=64,
        current_cooldown_id=cooldown_id,
        system_info=SystemInfoModel(),
    )
    chip.insert()
    return chip


def test_user_id_lookup_is_cached_until_it_expires(init_db, monkeypatch) -> None:
    clock = _Clock()
    monkeypatch.setattr(lookups, "_clock", clock)
    user = UserDocument(
        username="alice", hashed_password="h", access_token="t", system_info=SystemInfoModel()
    )
    user.insert()
    calls = _count_find_one(monkeypatch, UserDocument)

    assert user_id_for_username("alice") == user.user_id
    assert user_id_for_username("alice") == user.user_id
    assert user_id_for_username("nobody") is None
    assert user_id_for_username("nobody") is None
    assert len(calls) == 2

    clock.now += lookups.USER_ID_TTL_SECONDS
    assert user_id_for_username("alice") == user.user_id
    assert len(calls) == 3


def test_user_repository_writes_invalidate_the_cached_user_id(init_db) -> None:
    assert user_id_for_username("carol") is None
    carol = UserDocument(
        username="carol", hashed_password="h", access_token="t", system_info=SystemInfoModel()
    )
    MongoUserRepository().insert(carol)

    assert user_id_for_username("carol") == carol.user_id

    MongoUserRepository().delete(carol)
    assert user_id_for_username("carol") is None


def test_cooldown_lookup_is_cached_until_it_expires(init_db, monkeypatch) -> None:
    clock = _Clock()
    monkeypatch.setattr(lookups, "_clock", clock)
    chip = _chip()
    calls = _count_find_one(monkeypatch, ChipDocument)

    assert current_cooldown_id(project_id="project-1", chip_id="chip-1") == "cd-1"
    chip.current_cooldown_id = "cd-2"
    chip.save()
    # Another process changed the chip: this one answers from its cache until expiry.
    assert current_cooldown_id(project_id="project-1", chip_id="chip-1") == "cd-1"
    assert len(calls) == 1

    clock.now += lookups.COOLDOWN_ID_TTL_SECONDS
    assert current_cooldown_id(project_id="project-1", chip_id="chip-1") == "cd-2"
    assert len(calls) == 2


def test_cooldown_repository_writes_invalidate_the_cached_cooldown(init_db) -> None:
    _chip()
    repo = MongoCooldownRepository()
    assert current_cooldown_id(project_id="project-1", chip_id="chip-1") == "cd-1"

    repo.set_chip_current_cooldown(project_id="project-1", chip_id="chip-1", cooldown_id="cd-2")
    assert current_cooldown_id(project_id="project-1", chip_id="chip-1") == "cd-2"

    repo.clear_chip_current_cooldown(project_id="project-1", chip_id="chip-1", cooldown_id="cd-2")
    assert current_cooldown_id(project_id="project-1", chip_id="chip-1") == ""


def test_clear_lookup_caches_forgets_every_answer(init_db, monkeypatch) -> None:
    _chip()
    calls = _count_find_one(monkeypatch, ChipDocument)
    current_cooldown_id(project_id="project-1", chip_id="chip-1")

    clear_lookup_caches()
    current_cooldown_id(project_id="project-1", chip_id="chip-1")

    assert len(calls) == 2


def test_ttl_cache_evicts_the_oldest_entry_when_full() -> None:
    cache: lookups._TTLCache[str, int] = lookups._TTLCache(ttl=60.0, max_entries=2)
    cache.put("a", 1, 0)
    cache.put("b", 2, 0)
    cache.put("c", 3, 0)

    assert cache.get("a") == (False, None, 0)
    assert cache.get("b") == (True, 2, 0)
    assert cache.get("c") == (True, 3, 0)


def test_ttl_cache_skips_a_value_read_before_an_invalidation() -> None:
    cache: lookups._TTLCache[str, int] = lookups._TTLCache(ttl=60.0)
    _, _, before = cache.get("a")

    cache.pop("other")

    assert cache.put("a", 1, before) is False
    assert cache.get("a")[:2] == (False, None)
    _, _, after = cache.get("a")
    assert cache.put("a", 2, after) is True
    assert cache.get("a")[:2] == (True, 2)


def _write_during_first_read(
    monkeypatch: pytest.MonkeyPatch,
    document: type[ChipDocument] | type[UserDocument],
    write: Callable[[], None],
) -> None:
    """Run ``write`` after the first lookup has read the database but before it caches.

    Stands in for another thread saving and invalidating while a lookup is in flight.
    """
    find_one = document.find_one
    pending = [write]

    class _Query:
        def __init__(self, query: Any) -> None:
            self._query = query

        def run(self) -> Any:
            found = self._query.run()
            if pending:
                pending.pop()()
            return found

    def interleaved(*args: Any, **kwargs: Any) -> Any:
        return _Query(find_one(*args, **kwargs))

    monkeypatch.setattr(document, "find_one", interleaved)


def test_cooldown_set_during_an_in_flight_read_is_not_hidden(init_db, monkeypatch) -> None:
    _chip()
    _write_during_first_read(
        monkeypatch,
        ChipDocument,
        lambda: MongoCooldownRepository().set_chip_current_cooldown(
            project_id="project-1", chip_id="chip-1", cooldown_id="cd-2"
        ),
    )

    # The in-flight caller still gets what it read; the next one sees the write.
    assert current_cooldown_id(project_id="project-1", chip_id="chip-1") == "cd-1"
    assert current_cooldown_id(project_id="project-1", chip_id="chip-1") == "cd-2"


def test_cooldown_cleared_during_an_in_flight_read_is_not_hidden(init_db, monkeypatch) -> None:
    _chip()
    _write_during_first_read(
        monkeypatch,
        ChipDocument,
        lambda: MongoCooldownRepository().clear_chip_current_cooldown(
            project_id="project-1", chip_id="chip-1", cooldown_id="cd-1"
        ),
    )

    assert current_cooldown_id(project_id="project-1", chip_id="chip-1") == "cd-1"
    assert current_cooldown_id(project_id="project-1", chip_id="chip-1") == ""


def test_user_created_during_an_in_flight_miss_is_not_cached_as_missing(
    init_db, monkeypatch
) -> None:
    dave = UserDocument(
        username="dave", hashed_password="h", access_token="t", system_info=SystemInfoModel()
    )
    _write_during_first_read(monkeypatch, UserDocument, lambda: MongoUserRepository().insert(dave))

    assert user_id_for_username("dave") is None
    assert user_id_for_username("dave") == dave.user_id


def test_user_deleted_during_an_in_flight_read_is_not_cached(init_db, monkeypatch) -> None:
    erin = UserDocument(
        username="erin", hashed_password="h", access_token="t", system_info=SystemInfoModel()
    )
    erin.insert()
    _write_during_first_read(monkeypatch, UserDocument, lambda: MongoUserRepository().delete(erin))

    assert user_id_for_username("erin") == erin.user_id
    assert user_id_for_username("erin") is None
