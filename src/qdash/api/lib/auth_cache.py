"""Short-lived in-process caches for the lookups every authenticated request makes.

Each request resolves its user from the access token, then its project and the
user's role in it. These caches keep those answers for ``QDASH_AUTH_CACHE_TTL_SECONDS``
(default 15 seconds; zero or less turns caching off) so a page that fires many API
calls does not repeat the same three queries for each.

Writes through the API invalidate the affected entries at once in this process. Other
API worker processes, and writes made outside the API, are seen when their entries
expire, so a disabled user, rotated token or removed member can keep access for at most
one TTL on another worker.

Under ``ENV=test`` caching is off unless ``QDASH_AUTH_CACHE_TTL_SECONDS`` is set or a
test calls ``set_auth_cache_ttl``, so tests that edit the database directly see their
changes.
"""

from __future__ import annotations

import os
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Hashable
from typing import TYPE_CHECKING, Generic, TypeVar, cast

if TYPE_CHECKING:
    from qdash.api.schemas.auth import User
    from qdash.datamodel.project import ProjectRole
    from qdash.repository.project import ProjectDocument

TTL_ENV = "QDASH_AUTH_CACHE_TTL_SECONDS"
DEFAULT_TTL_SECONDS = 15.0
MAX_ENTRIES = 1024

K = TypeVar("K", bound=Hashable)
V = TypeVar("V")

_ttl_override: float | None = None


def _now() -> float:
    return time.monotonic()


def set_auth_cache_ttl(ttl_seconds: float | None) -> None:
    """Override the TTL for this process; ``None`` returns to the environment setting."""
    global _ttl_override
    _ttl_override = ttl_seconds
    clear_auth_caches()


def auth_cache_ttl() -> float:
    """The TTL in seconds now in effect; zero or less means caching is off."""
    if _ttl_override is not None:
        return _ttl_override
    raw = os.getenv(TTL_ENV)
    if raw is not None and raw.strip() != "":
        try:
            return float(raw)
        except ValueError:
            return DEFAULT_TTL_SECONDS
    if os.getenv("ENV") == "test":
        return 0.0
    return DEFAULT_TTL_SECONDS


class TtlCache(Generic[K, V]):
    """A bounded, thread-safe map whose entries expire ``auth_cache_ttl()`` after they are set.

    ``generation()`` changes on every removal. A caller reads it before loading a value
    and passes it to ``put``, which then drops the value if an invalidation ran during
    the load, so a write that lands mid-lookup is never hidden behind a stale entry.
    """

    def __init__(self, max_entries: int = MAX_ENTRIES) -> None:
        self._entries: OrderedDict[K, tuple[float, V]] = OrderedDict()
        self._max_entries = max_entries
        self._generation = 0
        self._lock = threading.RLock()

    def generation(self) -> int:
        with self._lock:
            return self._generation

    def get(self, key: K) -> V | None:
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            expires_at, value = entry
            if expires_at <= _now():
                del self._entries[key]
                return None
            self._entries.move_to_end(key)
            return value

    def put(self, key: K, value: V, generation: int) -> None:
        ttl = auth_cache_ttl()
        if ttl <= 0:
            return
        with self._lock:
            if generation != self._generation:
                return
            self._entries[key] = (_now() + ttl, value)
            self._entries.move_to_end(key)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)

    def remove_where(self, predicate: Callable[[K, V], bool]) -> None:
        with self._lock:
            self._generation += 1
            for key in [k for k, (_, v) in self._entries.items() if predicate(k, v)]:
                del self._entries[key]

    def clear(self) -> None:
        with self._lock:
            self._generation += 1
            self._entries.clear()


_users: TtlCache[str, User] = TtlCache()
_projects: TtlCache[str, ProjectDocument] = TtlCache()
_memberships: TtlCache[tuple[str, str], ProjectRole] = TtlCache()


def _enabled() -> bool:
    return auth_cache_ttl() > 0


def cached_user(access_token: str, load: Callable[[], User | None]) -> User | None:
    """The user holding ``access_token``; only enabled users are kept.

    Each call returns its own copy, so callers cannot change what the cache holds.
    """
    if not _enabled():
        return load()
    user = _users.get(access_token)
    if user is None:
        generation = _users.generation()
        user = load()
        if user is None or user.disabled is True:
            return user
        _users.put(access_token, user, generation)
    return user.model_copy()


def cached_project(
    project_id: str, load: Callable[[], ProjectDocument | None]
) -> ProjectDocument | None:
    """The project with ``project_id``, as a deep copy the caller may change."""
    if not _enabled():
        return load()
    project = _projects.get(project_id)
    if project is None:
        generation = _projects.generation()
        project = load()
        if project is None:
            return None
        _projects.put(project_id, project, generation)
    return cast("ProjectDocument", project.model_copy(deep=True))


def cached_membership_role(
    project_id: str, user_id: str, load: Callable[[], ProjectRole | None]
) -> ProjectRole | None:
    """The user's role from an active membership; a missing membership is not kept."""
    if not _enabled():
        return load()
    key = (project_id, user_id)
    role = _memberships.get(key)
    if role is None:
        generation = _memberships.generation()
        role = load()
        if role is not None:
            _memberships.put(key, role, generation)
    return role


def invalidate_user_auth_cache(user_id: str | None = None) -> None:
    """Forget the cached tokens of one user, or of every user when ``user_id`` is None.

    Entries are found by user, not token, so a rotated token's old entry goes too.
    """
    if user_id is None:
        _users.clear()
        return
    _users.remove_where(lambda _, user: user.user_id == user_id)


def invalidate_project_cache(project_id: str) -> None:
    """Forget a project and every membership role cached for it."""
    _projects.remove_where(lambda key, _: key == project_id)
    invalidate_membership_cache(project_id)


def invalidate_membership_cache(project_id: str | None = None, user_id: str | None = None) -> None:
    """Forget cached membership roles matching ``project_id`` and ``user_id``.

    An argument left as None matches any value, so ``invalidate_membership_cache(project_id)``
    forgets every member of a project and ``invalidate_membership_cache(user_id=...)``
    forgets one user in every project.
    """
    _memberships.remove_where(
        lambda key, _: (
            (project_id is None or key[0] == project_id) and (user_id is None or key[1] == user_id)
        )
    )


def clear_auth_caches() -> None:
    """Forget every cached user, project and membership role."""
    _users.clear()
    _projects.clear()
    _memberships.clear()
