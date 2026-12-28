"""The initial administrator the API startup and the managed local instance both create."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

import pytest
from pymongo.errors import DuplicateKeyError

from qdash.api.lib.auth import verify_password
from qdash.api.lifespan import create_initial_admin
from qdash.api.services.admin_bootstrap import (
    AdminStatus,
    create_admin_with_project,
    link_default_project,
)
from qdash.datamodel.system_info import SystemInfoModel
from qdash.datamodel.user import SystemRole, generate_user_id
from qdash.dbmodel.identity.project import ProjectDocument
from qdash.dbmodel.identity.project_membership import ProjectMembershipDocument
from qdash.dbmodel.identity.user import UserDocument
from qdash.repository.user import MongoUserRepository

if TYPE_CHECKING:
    from pymongo.database import Database

pytestmark = pytest.mark.usefixtures("init_db")


def _create(**overrides: Any) -> Any:
    options = {"display_name": "Administrator", "project_name": "Lab", **overrides}
    return create_admin_with_project("root", "secret-password", **options)


def _insert_user(username: str) -> UserDocument:
    return UserDocument(
        user_id=generate_user_id(),
        username=username,
        hashed_password="kept",
        access_token="kept-token",
        system_info=SystemInfoModel(),
    ).insert()


def _miss_the_first_check(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the first lookup miss, as when another worker inserts right after it."""
    find = MongoUserRepository.find_by_username
    calls: list[str] = []

    def find_by_username(self: MongoUserRepository, username: str) -> UserDocument | None:
        calls.append(username)
        return None if len(calls) == 1 else find(self, username)

    monkeypatch.setattr(MongoUserRepository, "find_by_username", find_by_username)


def test_creates_an_admin_that_owns_its_default_project() -> None:
    result = _create(project_description="First project")

    assert result.status is AdminStatus.CREATED
    [user] = UserDocument.find({}).run()
    assert (user.username, user.display_name) == ("root", "Administrator")
    assert user.system_role == SystemRole.ADMIN
    assert verify_password("secret-password", user.hashed_password)
    assert len(user.access_token) >= 32
    [project] = ProjectDocument.find({}).run()
    assert (project.name, project.description) == ("Lab", "First project")
    assert project.owner_user_id == user.user_id
    assert user.default_project_id == project.project_id
    assert result.user.user_id == user.user_id
    assert result.user.default_project_id == result.project.project_id == project.project_id
    [membership] = ProjectMembershipDocument.find({}).run()
    assert (membership.username, membership.role, membership.status) == ("root", "owner", "active")


@pytest.mark.parametrize(
    ("raced", "status"), [(False, AdminStatus.EXISTS), (True, AdminStatus.CREATED_ELSEWHERE)]
)
def test_an_existing_user_is_never_changed(
    monkeypatch: pytest.MonkeyPatch, *, raced: bool, status: AdminStatus
) -> None:
    _insert_user("root")
    [before] = UserDocument.find({}).run()
    if raced:
        _miss_the_first_check(monkeypatch)

    result = _create()

    assert result.status is status
    assert result.user is None
    assert result.project is None
    [after] = UserDocument.find({}).run()
    assert after.model_dump() == before.model_dump()
    assert ProjectDocument.find({}).run() == []


@pytest.mark.parametrize("field", ["user_id", "access_token"])
def test_a_clash_with_another_user_is_an_error(monkeypatch: pytest.MonkeyPatch, field: str) -> None:
    alice = _insert_user("alice")
    module = "qdash.api.services.admin_bootstrap"
    if field == "user_id":
        monkeypatch.setattr(f"{module}.generate_user_id", lambda: alice.user_id)
    else:
        monkeypatch.setattr(f"{module}.secrets.token_urlsafe", lambda _n: alice.access_token)

    with pytest.raises(DuplicateKeyError):
        _create()

    assert [user.username for user in UserDocument.find({}).run()] == ["alice"]
    assert ProjectDocument.find({}).run() == []


def test_linking_again_reuses_the_project_and_restores_its_membership() -> None:
    user = _create().user
    ProjectMembershipDocument.get_collection().delete_many({})
    user.default_project_id = None
    MongoUserRepository().save(user)

    project = link_default_project(user, "Lab")

    [stored] = ProjectDocument.find({}).run()
    assert stored.project_id == project.project_id
    [membership] = ProjectMembershipDocument.find({}).run()
    assert membership.role == "owner"
    [linked] = UserDocument.find({}).run()
    assert linked.default_project_id == project.project_id


@pytest.fixture
def admin_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QDASH_ADMIN_USERNAME", " root ")
    monkeypatch.setenv("QDASH_ADMIN_PASSWORD", "from-env")


@pytest.mark.usefixtures("admin_env")
def test_the_api_creates_the_environment_admin_once(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG, logger="qdash.api.lifespan")
    create_initial_admin()
    create_initial_admin()

    [user] = UserDocument.find({}).run()
    assert user.username == "root"
    assert user.display_name == "Administrator"
    assert verify_password("from-env", user.hashed_password)
    [project] = ProjectDocument.find({}).run()
    assert project.name == "root's project"
    assert project.description is None
    assert user.default_project_id == project.project_id
    messages = [r.getMessage() for r in caplog.records if r.name == "qdash.api.lifespan"]
    assert messages == [
        "Created initial admin user: root",
        "Created default project for admin: root",
        "Initial admin user 'root' already exists",
    ]
    assert "from-env" not in caplog.text


@pytest.mark.parametrize("missing", ["QDASH_ADMIN_USERNAME", "QDASH_ADMIN_PASSWORD"])
@pytest.mark.parametrize("value", [None, ""])
@pytest.mark.usefixtures("admin_env")
def test_the_api_creates_no_admin_without_both_variables(
    init_db: Database[Any], monkeypatch: pytest.MonkeyPatch, missing: str, value: str | None
) -> None:
    if value is None:
        monkeypatch.delenv(missing)
    else:
        monkeypatch.setenv(missing, value)
    create_initial_admin()
    assert init_db["user"].count_documents({}) == 0
