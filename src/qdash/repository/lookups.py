"""Shared document lookups used when denormalizing identifiers at write time.

Every history write denormalizes the writer's user ID and the chip's current cool-down, so a
calibration run repeats the same two reads thousands of times. Both answers are cached in the
process for a few seconds. A write through this process's repositories invalidates the entry
it changes; another process sees the change once the entry expires.
"""

from __future__ import annotations

import threading
import time
from typing import Generic, TypeVar

from qdash.dbmodel.hardware.chip import ChipDocument
from qdash.dbmodel.identity.user import UserDocument

K = TypeVar("K")
V = TypeVar("V")

USER_ID_TTL_SECONDS = 60.0
COOLDOWN_ID_TTL_SECONDS = 10.0
_MAX_ENTRIES = 1024


def _clock() -> float:
    """Monotonic seconds; a seam so tests can expire entries without waiting."""
    return time.monotonic()


class _TTLCache(Generic[K, V]):
    """A small thread-safe map whose entries expire ``ttl`` seconds after they are stored.

    A miss is filled by a database read outside the lock, so an invalidation can land between
    the read and the store. Every ``pop`` and ``clear`` advances ``_generation``; a miss
    returns the generation it saw, and ``put`` stores only while it is unchanged, so a value
    read before an invalidation never outlives it.
    """

    def __init__(self, ttl: float, max_entries: int = _MAX_ENTRIES) -> None:
        self.ttl = ttl
        self.max_entries = max_entries
        self._entries: dict[K, tuple[float, V]] = {}
        self._generation = 0
        self._lock = threading.Lock()

    def get(self, key: K) -> tuple[bool, V | None, int]:
        """``(True, value, generation)`` for a live entry, else ``(False, None, generation)``.

        Pass the generation of a miss to ``put`` with the value read to fill it.
        """
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return False, None, self._generation
            expires_at, value = entry
            if expires_at <= _clock():
                del self._entries[key]
                return False, None, self._generation
            return True, value, self._generation

    def put(self, key: K, value: V, generation: int) -> bool:
        """Store ``value`` unless the cache was invalidated since ``generation``; True if stored."""
        with self._lock:
            if generation != self._generation:
                return False
            if key not in self._entries and len(self._entries) >= self.max_entries:
                # Evict the oldest insertion; dicts keep insertion order.
                self._entries.pop(next(iter(self._entries)))
            self._entries[key] = (_clock() + self.ttl, value)
            return True

    def pop(self, key: K) -> None:
        with self._lock:
            self._generation += 1
            self._entries.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._generation += 1
            self._entries.clear()


_user_ids: _TTLCache[str, str | None] = _TTLCache(USER_ID_TTL_SECONDS)
_cooldown_ids: _TTLCache[tuple[str, str], str] = _TTLCache(COOLDOWN_ID_TTL_SECONDS)


def user_id_for_username(username: str | None) -> str | None:
    """Return the user ID for *username*, or None when it is empty or unknown."""
    if username is None or username == "":
        return None
    hit, cached, generation = _user_ids.get(username)
    if hit:
        return cached
    user = UserDocument.find_one({"username": username}).run()
    user_id = user.user_id if user is not None else None
    # Still answers this caller, but is not cached if the user changed during the read.
    _user_ids.put(username, user_id, generation)
    return user_id


def current_cooldown_id(*, project_id: str | None, chip_id: str | None) -> str:
    """Return the chip's current cool-down ID, or an empty string when there is none."""
    if project_id is None or project_id == "" or chip_id is None or chip_id == "":
        return ""
    hit, cached, generation = _cooldown_ids.get((project_id, chip_id))
    if hit and cached is not None:
        return cached
    chip = ChipDocument.find_one({"project_id": project_id, "chip_id": chip_id}).run()
    cooldown_id = (chip.current_cooldown_id or "") if chip is not None else ""
    # Still answers this caller, but is not cached if the chip changed during the read.
    _cooldown_ids.put((project_id, chip_id), cooldown_id, generation)
    return cooldown_id


def invalidate_user_lookup(username: str | None) -> None:
    """Drop the cached user ID of *username* after the user is created, renamed, or deleted."""
    if username is not None and username != "":
        _user_ids.pop(username)


def invalidate_cooldown_lookup(*, project_id: str, chip_id: str) -> None:
    """Drop the cached cool-down ID of a chip after its ``current_cooldown_id`` changes."""
    _cooldown_ids.pop((project_id, chip_id))


def clear_lookup_caches() -> None:
    """Forget every cached lookup; tests call it so no answer outlives its database."""
    _user_ids.clear()
    _cooldown_ids.clear()
