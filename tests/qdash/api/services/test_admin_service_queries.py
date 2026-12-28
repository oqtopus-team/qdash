"""Tests that the admin project and member lists read related rows in one query each."""

from typing import Any

import pytest

from qdash.api.services.admin_service import AdminService
from qdash.datamodel.project import ProjectRole
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.identity.project import ProjectDocument
from qdash.dbmodel.identity.project_membership import ProjectMembershipDocument
from qdash.dbmodel.identity.user import UserDocument


def _member(project_id: str, username: str, status: str = "active") -> None:
    ProjectMembershipDocument(
        project_id=project_id,
        user_id=f"usr_{username}",
        username=username,
        role=ProjectRole.VIEWER,
        status=status,
    ).insert()


@pytest.fixture
def projects(init_db: Any) -> None:
    for project_id in ("p-1", "p-2", "p-3"):
        ProjectDocument(
            project_id=project_id,
            name=project_id,
            owner_user_id="usr_owner",
            owner_username="owner",
        ).insert()
    _member("p-1", "alice")
    _member("p-1", "bob")
    _member("p-1", "carol", status="revoked")
    _member("p-2", "alice")
    for username, display_name in [("alice", "Alice"), ("bob", None)]:
        UserDocument(
            user_id=f"usr_{username}",
            username=username,
            hashed_password="hash",
            access_token=f"access-{username}",
            display_name=display_name,
            organization="Lab" if username == "alice" else None,
            avatar_key="fox" if username == "alice" else None,
            system_info=SystemInfoModel(),
        ).insert()


def test_list_projects_counts_active_members_without_a_query_per_project(
    projects: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        ProjectMembershipDocument,
        "find",
        classmethod(lambda cls, *a, **k: pytest.fail("membership read per project")),
    )

    response = AdminService().list_projects()

    counts = {item.project_id: item.member_count for item in response.projects}
    assert counts == {"p-1": 2, "p-2": 1, "p-3": 0}
    assert response.total == 3


def test_list_project_members_reads_profiles_without_a_query_per_member(
    projects: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _member("p-1", "ghost")
    monkeypatch.setattr(
        UserDocument,
        "find_one",
        classmethod(lambda cls, *a, **k: pytest.fail("user read per member")),
    )

    response = AdminService().list_project_members("p-1")

    by_name = {m.username: m for m in response.members}
    assert set(by_name) == {"alice", "bob", "ghost"}
    assert response.total == 3
    alice = by_name["alice"]
    assert (alice.display_name, alice.organization, alice.avatar_key) == ("Alice", "Lab", "fox")
    assert (by_name["bob"].display_name, by_name["bob"].organization) == (None, None)
    ghost = by_name["ghost"]
    assert (ghost.display_name, ghost.organization, ghost.avatar_key) == (None, None, None)
