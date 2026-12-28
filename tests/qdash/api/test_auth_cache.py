"""Tests for the auth, project and membership lookup caches."""

from collections.abc import Callable, Generator
from typing import Any

import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials

from qdash.api.dependencies import clear_dependency_caches
from qdash.api.lib import auth, auth_cache
from qdash.api.lib.project import _check_permission
from qdash.api.schemas.auth import User
from qdash.api.services.admin_service import AdminService
from qdash.api.services.project_service import ProjectService
from qdash.datamodel.project import ProjectPermission, ProjectRole
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.identity.project import ProjectDocument
from qdash.dbmodel.identity.project_membership import ProjectMembershipDocument
from qdash.dbmodel.identity.user import UserDocument
from qdash.repository.project import MongoProjectRepository
from qdash.repository.project_membership import MongoProjectMembershipRepository

PROJECT_ID = "cache-project"
EDITOR_BEARER = "token-editor"


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    clock = Clock()
    monkeypatch.setattr(auth_cache, "_now", clock)
    return clock


@pytest.fixture
def caching(init_db: Any, clock: Clock) -> Generator[None, None, None]:
    auth_cache.set_auth_cache_ttl(15.0)
    yield
    auth_cache.set_auth_cache_ttl(None)


@pytest.fixture
def seeded(caching: None) -> None:
    for username, user_id, token in [
        ("owner", "usr_owner", "token-owner"),
        ("editor", "usr_editor", EDITOR_BEARER),
    ]:
        UserDocument(
            user_id=user_id,
            username=username,
            hashed_password="hash",
            access_token=token,
            default_project_id=PROJECT_ID,
            system_info=SystemInfoModel(),
        ).insert()
    ProjectDocument(
        project_id=PROJECT_ID,
        name="Cache Project",
        owner_user_id="usr_owner",
        owner_username="owner",
    ).insert()
    ProjectMembershipDocument(
        project_id=PROJECT_ID,
        user_id="usr_editor",
        username="editor",
        role=ProjectRole.EDITOR,
        status="active",
    ).insert()


def _count_calls(monkeypatch: pytest.MonkeyPatch, owner: Any, name: str) -> Callable[[], int]:
    original = getattr(owner, name)
    calls: list[None] = []

    def counted(*args: Any, **kwargs: Any) -> Any:
        calls.append(None)
        return original(*args, **kwargs)

    monkeypatch.setattr(owner, name, counted)
    return lambda: len(calls)


def _authenticate(token: str = EDITOR_BEARER) -> User:
    credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)
    return auth.get_current_active_user(credentials)


def _editor() -> User:
    return User(username="editor", user_id="usr_editor", default_project_id=PROJECT_ID)


def _role(user: User | None = None) -> ProjectRole:
    _, role = _check_permission(PROJECT_ID, user or _editor(), ProjectPermission.READ)
    return role


class TestCacheHits:
    def test_repeated_auth_reads_the_user_once(
        self, seeded: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        loads = _count_calls(monkeypatch, auth, "get_user_by_token")

        first = _authenticate()
        second = _authenticate()

        assert loads() == 1
        assert first == second
        assert first.username == "editor"
        assert type(first) is User

    def test_repeated_permission_checks_read_project_and_membership_once(
        self, seeded: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        projects = _count_calls(monkeypatch, MongoProjectRepository, "find_by_id")
        memberships = _count_calls(
            monkeypatch, MongoProjectMembershipRepository, "get_active_membership"
        )

        assert _role() == ProjectRole.EDITOR
        assert _role() == ProjectRole.EDITOR

        assert projects() == 1
        assert memberships() == 1

    def test_unknown_tokens_and_disabled_users_are_not_kept(
        self, seeded: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        UserDocument.find_one({"username": "editor"}).update({"$set": {"disabled": True}}).run()
        loads = _count_calls(monkeypatch, auth, "get_user_by_token")

        for token in ("unknown", "unknown", EDITOR_BEARER, EDITOR_BEARER):
            with pytest.raises(HTTPException):
                _authenticate(token)

        assert loads() == 4

    def test_caching_is_off_under_env_test_by_default(
        self, init_db: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv(auth_cache.TTL_ENV, raising=False)

        assert auth_cache.auth_cache_ttl() == 0.0
        monkeypatch.setenv(auth_cache.TTL_ENV, "30")
        assert auth_cache.auth_cache_ttl() == 30.0


class TestExpiry:
    def test_entries_are_read_again_after_the_ttl(
        self, seeded: None, clock: Clock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        users = _count_calls(monkeypatch, auth, "get_user_by_token")
        projects = _count_calls(monkeypatch, MongoProjectRepository, "find_by_id")
        _authenticate()
        _role()

        clock.now += 14.9
        _authenticate()
        _role()
        assert (users(), projects()) == (1, 1)

        clock.now += 0.2
        _authenticate()
        _role()
        assert (users(), projects()) == (2, 2)


class TestInvalidation:
    def test_disabling_a_user_takes_effect_at_once(self, seeded: None) -> None:
        _authenticate()

        AdminService().update_user("editor", admin_username="owner", disabled=True)

        with pytest.raises(HTTPException) as exc_info:
            _authenticate()
        assert exc_info.value.status_code == 403

    def test_profile_update_is_seen_at_once(self, seeded: None) -> None:
        _authenticate()

        AdminService().update_user("editor", admin_username="owner", display_name="Ed")

        assert _authenticate().display_name == "Ed"

    def test_a_rotated_token_stops_working_at_once(self, seeded: None) -> None:
        _authenticate()
        UserDocument.find_one({"username": "editor"}).update(
            {"$set": {"access_token": "token-new"}}
        ).run()
        auth_cache.invalidate_user_auth_cache("usr_editor")

        with pytest.raises(HTTPException) as exc_info:
            _authenticate()
        assert exc_info.value.status_code == 401

    def test_project_update_and_delete_are_seen_at_once(self, seeded: None) -> None:
        project, _ = _check_permission(PROJECT_ID, _editor(), ProjectPermission.READ)
        service = ProjectService()

        service.update_project(project, {"name": "Renamed"})
        renamed, _ = _check_permission(PROJECT_ID, _editor(), ProjectPermission.READ)
        assert renamed.name == "Renamed"

        service.delete_project(renamed.project_id)
        with pytest.raises(HTTPException) as exc_info:
            _role()
        assert exc_info.value.status_code == 404

    def test_role_change_and_removal_are_seen_at_once(self, seeded: None) -> None:
        service = ProjectService()
        assert _role() == ProjectRole.EDITOR

        service.update_member(PROJECT_ID, "editor", ProjectRole.VIEWER)
        assert _role() == ProjectRole.VIEWER

        service.remove_member(PROJECT_ID, "editor", admin_username="owner")
        with pytest.raises(HTTPException) as exc_info:
            _role()
        assert exc_info.value.status_code == 403

    def test_a_write_during_a_lookup_does_not_leave_a_stale_entry(self, seeded: None) -> None:
        loads: list[None] = []

        def load_then_write() -> User | None:
            loads.append(None)
            user = auth.get_user_by_token(EDITOR_BEARER)
            # Another request saves the user between this read and the cache write.
            auth_cache.invalidate_user_auth_cache("usr_editor")
            return user

        auth_cache.cached_user(EDITOR_BEARER, load_then_write)
        auth_cache.cached_user(EDITOR_BEARER, load_then_write)

        assert len(loads) == 2

    def test_clear_dependency_caches_forgets_every_entry(
        self, seeded: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        users = _count_calls(monkeypatch, auth, "get_user_by_token")
        projects = _count_calls(monkeypatch, MongoProjectRepository, "find_by_id")
        memberships = _count_calls(
            monkeypatch, MongoProjectMembershipRepository, "get_active_membership"
        )
        _authenticate()
        _role()

        clear_dependency_caches()
        _authenticate()
        _role()

        assert (users(), projects(), memberships()) == (2, 2, 2)


class TestIsolation:
    def test_callers_cannot_change_cached_values(self, seeded: None) -> None:
        user = _authenticate()
        user.display_name = "changed"
        project, _ = _check_permission(PROJECT_ID, _editor(), ProjectPermission.READ)
        project.name = "changed"
        project.tags.append("changed")

        assert _authenticate().display_name is None
        cached, _ = _check_permission(PROJECT_ID, _editor(), ProjectPermission.READ)
        assert cached.name == "Cache Project"
        assert cached.tags == []
