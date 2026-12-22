"""Tests for the admin-facing queries of the user and membership repositories."""

from typing import Any

from qdash.datamodel.project import ProjectRole
from qdash.datamodel.system_info import SystemInfoModel
from qdash.datamodel.user import SystemRole
from qdash.dbmodel.project_membership import ProjectMembershipDocument
from qdash.dbmodel.user import UserDocument
from qdash.repository.project_membership import MongoProjectMembershipRepository
from qdash.repository.user import MongoUserRepository


def _user(
    username: str,
    *,
    role: SystemRole = SystemRole.USER,
    default_project_id: str | None = None,
    display_name: str | None = None,
) -> UserDocument:
    user = UserDocument(
        user_id=f"usr-{username}",
        username=username,
        hashed_password="hash",
        access_token=f"token-{username}",
        system_role=role,
        default_project_id=default_project_id,
        display_name=display_name,
        system_info=SystemInfoModel(),
    )
    user.insert()
    return user


def _member(project_id: str, username: str, status: str = "active") -> None:
    ProjectMembershipDocument(
        project_id=project_id,
        user_id=f"usr-{username}",
        username=username,
        role=ProjectRole.VIEWER,
        status=status,
    ).insert()


def test_user_id_for_username_resolves_known_users_only(init_db: Any) -> None:
    _user("alice")
    repo = MongoUserRepository()

    assert repo.user_id_for_username("alice") == "usr-alice"
    assert repo.user_id_for_username("ghost") is None
    assert repo.user_id_for_username("") is None


def test_counts_and_pages_users(init_db: Any) -> None:
    for name in ("amy", "ben", "cal"):
        _user(name, role=SystemRole.ADMIN if name == "amy" else SystemRole.USER)
    repo = MongoUserRepository()

    assert repo.count() == 3
    assert repo.count_with_role(SystemRole.ADMIN) == 1
    assert [u.username for u in repo.list_page(skip=1, limit=5)] == ["ben", "cal"]


def test_find_profiles_reads_profile_fields_by_username(init_db: Any) -> None:
    _user("alice", display_name="Alice")
    _user("bob")
    repo = MongoUserRepository()

    profiles = repo.find_profiles(["alice", "bob", "ghost"])

    assert set(profiles) == {"alice", "bob"}
    assert profiles["alice"].get("display_name") == "Alice"
    assert "hashed_password" not in profiles["alice"]
    assert repo.find_profiles([]) == {}


def test_clear_default_project_and_delete(init_db: Any) -> None:
    alice = _user("alice", default_project_id="p-1")
    _user("bob", default_project_id="p-2")
    repo = MongoUserRepository()

    repo.clear_default_project("p-1")
    repo.delete(alice)

    assert repo.find_by_username("alice") is None
    bob = repo.find_by_username("bob")
    assert bob is not None
    assert bob.default_project_id == "p-2"
    assert UserDocument.find({"default_project_id": "p-1"}).count() == 0


def test_count_active_by_project_counts_in_one_aggregation(init_db: Any) -> None:
    _member("p-1", "alice")
    _member("p-1", "bob")
    _member("p-1", "carol", status="revoked")
    _member("p-2", "alice")
    repo = MongoProjectMembershipRepository()

    assert repo.count_active_by_project(["p-1", "p-2", "p-3"]) == {"p-1": 2, "p-2": 1}
    assert repo.count_active_by_project([]) == {}


def test_delete_for_user_matches_user_id_or_username(init_db: Any) -> None:
    _member("p-1", "alice")
    ProjectMembershipDocument(
        project_id="p-2",
        user_id="usr-stale",
        username="alice",
        role=ProjectRole.VIEWER,
    ).insert()
    _member("p-1", "bob")

    MongoProjectMembershipRepository().delete_for_user(user_id="usr-alice", username="alice")

    remaining = ProjectMembershipDocument.find_all().to_list()
    assert [m.username for m in remaining] == ["bob"]


def test_clear_default_project_for_user_only_clears_a_matching_default(init_db: Any) -> None:
    alice = _user("alice", default_project_id="p-1")
    _user("bob", default_project_id="p-1")
    repo = MongoUserRepository()

    assert repo.clear_default_project_for_user(alice.user_id, "p-2") is False
    assert repo.clear_default_project_for_user(alice.user_id, "p-1") is True

    stored_alice = repo.find_by_username("alice")
    stored_bob = repo.find_by_username("bob")
    assert stored_alice is not None
    assert stored_alice.default_project_id is None
    assert stored_bob is not None
    assert stored_bob.default_project_id == "p-1"
