"""Tests for self-service project creation and multi-project membership."""

from typing import Any

import pytest
from fastapi.testclient import TestClient
from pymongo.database import Database as PyMongoDatabase

from qdash.datamodel.project import ProjectRole
from qdash.datamodel.system_info import SystemInfoModel
from qdash.datamodel.user import SystemRole
from qdash.dbmodel.project import ProjectDocument
from qdash.dbmodel.project_membership import ProjectMembershipDocument
from qdash.dbmodel.user import UserDocument


def _headers(token: str, project_id: str | None = None) -> dict[str, str]:
    headers = {"Authorization": f"Bearer {token}"}
    if project_id is not None:
        headers["X-Project-Id"] = project_id
    return headers


def _add_user(
    username: str,
    *,
    can_create_projects: bool = False,
    system_role: SystemRole = SystemRole.USER,
    default_project_id: str | None = None,
) -> UserDocument:
    user = UserDocument(
        username=username,
        hashed_password="hashed",
        access_token=f"{username}-token",
        system_role=system_role,
        can_create_projects=can_create_projects,
        default_project_id=default_project_id,
        system_info=SystemInfoModel(),
    )
    user.insert()
    return user


def _add_project(project_id: str, owner: UserDocument, members: dict[str, ProjectRole]) -> None:
    ProjectDocument(
        project_id=project_id,
        name=project_id.title(),
        owner_user_id=owner.user_id,
        owner_username=owner.username,
    ).insert()
    for username, role in {owner.username: ProjectRole.OWNER, **members}.items():
        member = UserDocument.find_one({"username": username}).run()
        assert member is not None
        ProjectMembershipDocument(
            project_id=project_id,
            user_id=member.user_id,
            username=username,
            role=role,
            status="active",
        ).insert()


@pytest.fixture
def shared_project(init_db: PyMongoDatabase[Any]) -> None:
    """A shared project owned by an admin, with a creator and a plain user as viewers."""
    admin = _add_user("admin", system_role=SystemRole.ADMIN, default_project_id="shared")
    _add_user("creator", can_create_projects=True, default_project_id="shared")
    _add_user("plain", default_project_id="shared")
    _add_project(
        "shared",
        admin,
        {"creator": ProjectRole.VIEWER, "plain": ProjectRole.VIEWER},
    )


def _create(client: TestClient, token: str, name: str) -> Any:
    return client.post("/projects", headers=_headers(token), json={"name": name})


def test_authorized_user_creates_and_owns_several_projects(
    test_client: TestClient, shared_project: None
) -> None:
    """A user allowed to create projects owns every project they create."""
    first = _create(test_client, "creator-token", "Benchmarks")
    second = _create(test_client, "creator-token", "Exploration")

    assert first.status_code == 201
    assert second.status_code == 201
    assert first.json()["owner_username"] == "creator"
    assert first.json()["role"] == "owner"

    listed = test_client.get("/projects", headers=_headers("creator-token")).json()
    roles = {p["name"]: p["role"] for p in listed["projects"]}
    assert roles == {"Benchmarks": "owner", "Exploration": "owner", "Shared": "viewer"}

    members = test_client.get(
        f"/projects/{first.json()['project_id']}/members", headers=_headers("creator-token")
    ).json()["members"]
    assert [(m["username"], m["role"]) for m in members] == [("creator", "owner")]


def test_user_without_grant_cannot_create_project(
    test_client: TestClient, shared_project: None
) -> None:
    """Project creation needs an explicit grant; membership elsewhere is not enough."""
    response = _create(test_client, "plain-token", "Mine")

    assert response.status_code == 403
    assert ProjectDocument.find_one({"name": "Mine"}).run() is None


def test_admin_can_still_create_projects(test_client: TestClient, shared_project: None) -> None:
    """System administrators keep creating projects without the per-user grant."""
    response = _create(test_client, "admin-token", "Provisioned")

    assert response.status_code == 201
    assert response.json()["owner_username"] == "admin"


def test_blank_project_name_is_rejected(test_client: TestClient, shared_project: None) -> None:
    """A name made only of whitespace is not a usable project name."""
    assert _create(test_client, "creator-token", "   ").status_code == 422


def test_first_project_becomes_default_only_when_none_is_set(
    test_client: TestClient, init_db: PyMongoDatabase[Any]
) -> None:
    """A user without a default project gets their first created project as default."""
    _add_user("fresh", can_create_projects=True)

    created = _create(test_client, "fresh-token", "First").json()
    _create(test_client, "fresh-token", "Second")

    me = test_client.get("/auth/me", headers=_headers("fresh-token")).json()
    assert me["default_project_id"] == created["project_id"]
    assert me["can_create_projects"] is True


def test_user_switches_default_project_among_their_projects(
    test_client: TestClient, shared_project: None
) -> None:
    """A member can make any project they belong to their default."""
    created = _create(test_client, "creator-token", "Benchmarks").json()

    response = test_client.put(
        "/auth/me/default-project",
        headers=_headers("creator-token"),
        json={"project_id": created["project_id"]},
    )

    assert response.status_code == 200
    assert response.json()["default_project_id"] == created["project_id"]
    me = test_client.get("/auth/me", headers=_headers("creator-token")).json()
    assert me["default_project_id"] == created["project_id"]


def test_default_project_must_be_accessible(test_client: TestClient, shared_project: None) -> None:
    """A default never points at a project the user cannot read."""
    private = _create(test_client, "creator-token", "Private").json()

    forbidden = test_client.put(
        "/auth/me/default-project",
        headers=_headers("plain-token"),
        json={"project_id": private["project_id"]},
    )
    missing = test_client.put(
        "/auth/me/default-project",
        headers=_headers("plain-token"),
        json={"project_id": "no-such-project"},
    )

    assert forbidden.status_code == 403
    assert missing.status_code == 404
    me = test_client.get("/auth/me", headers=_headers("plain-token")).json()
    assert me["default_project_id"] == "shared"


def test_private_project_is_hidden_from_non_members(
    test_client: TestClient, shared_project: None
) -> None:
    """Non-members can neither read nor change a self-service project."""
    private = _create(test_client, "creator-token", "Private").json()
    project_id = private["project_id"]

    assert (
        test_client.get(f"/projects/{project_id}", headers=_headers("plain-token")).status_code
        == 403
    )
    assert test_client.get("/chips", headers=_headers("plain-token", project_id)).status_code == 403
    assert (
        test_client.patch(
            f"/projects/{project_id}", headers=_headers("plain-token"), json={"name": "Taken"}
        ).status_code
        == 403
    )
    listed = test_client.get("/projects", headers=_headers("plain-token")).json()
    assert [p["project_id"] for p in listed["projects"]] == ["shared"]


def test_owner_manages_members_of_self_service_project(
    test_client: TestClient, shared_project: None
) -> None:
    """The owner invites, promotes, and removes members with the existing roles."""
    project_id = _create(test_client, "creator-token", "Team").json()["project_id"]
    owner = _headers("creator-token")

    invited = test_client.post(
        f"/projects/{project_id}/members", headers=owner, json={"username": "plain"}
    )
    assert invited.status_code == 201
    assert invited.json()["role"] == "viewer"

    # The invited user now sees the project and can switch to it.
    listed = test_client.get("/projects", headers=_headers("plain-token")).json()
    assert {p["project_id"]: p["role"] for p in listed["projects"]}[project_id] == "viewer"
    assert (
        test_client.get(f"/projects/{project_id}", headers=_headers("plain-token")).status_code
        == 200
    )

    promoted = test_client.patch(
        f"/projects/{project_id}/members/plain", headers=owner, json={"role": "editor"}
    )
    assert promoted.json()["role"] == "editor"

    # An editor of the self-service project still cannot manage its members.
    assert (
        test_client.post(
            f"/projects/{project_id}/members",
            headers=_headers("plain-token"),
            json={"username": "admin"},
        ).status_code
        == 403
    )

    removed = test_client.delete(f"/projects/{project_id}/members/plain", headers=owner)
    assert removed.status_code == 204
    assert (
        test_client.get(f"/projects/{project_id}", headers=_headers("plain-token")).status_code
        == 403
    )


def test_owner_transfers_ownership_to_a_member(
    test_client: TestClient, shared_project: None
) -> None:
    """An owner can hand the project to a member and stays on as an editor."""
    project_id = _create(test_client, "creator-token", "Handover").json()["project_id"]
    owner = _headers("creator-token")

    outsider = test_client.post(
        f"/projects/{project_id}/transfer", headers=owner, json={"username": "plain"}
    )
    assert outsider.status_code == 400

    test_client.post(f"/projects/{project_id}/members", headers=owner, json={"username": "plain"})
    response = test_client.post(
        f"/projects/{project_id}/transfer", headers=owner, json={"username": "plain"}
    )

    assert response.status_code == 200
    assert response.json()["owner_username"] == "plain"
    roles = {
        p["project_id"]: p["role"]
        for p in test_client.get("/projects", headers=owner).json()["projects"]
    }
    assert roles[project_id] == "editor"


def test_non_owner_cannot_transfer_ownership(test_client: TestClient, shared_project: None) -> None:
    """Members without the owner role cannot transfer a project."""
    response = test_client.post(
        "/projects/shared/transfer",
        headers=_headers("creator-token"),
        json={"username": "creator"},
    )

    assert response.status_code == 403


def test_admin_transfers_ownership_of_any_project(
    test_client: TestClient, shared_project: None
) -> None:
    """Administrators keep transferring projects they do not own, to any user."""
    project_id = _create(test_client, "creator-token", "Orphan").json()["project_id"]

    response = test_client.post(
        f"/projects/{project_id}/transfer",
        headers=_headers("admin-token"),
        json={"username": "plain"},
    )

    assert response.status_code == 200
    assert response.json()["owner_username"] == "plain"


def test_owner_cannot_delete_their_default_project(
    test_client: TestClient, init_db: PyMongoDatabase[Any]
) -> None:
    """The owner moves their default elsewhere before deleting it."""
    _add_user("fresh", can_create_projects=True)
    project_id = _create(test_client, "fresh-token", "Only").json()["project_id"]

    response = test_client.delete(f"/projects/{project_id}", headers=_headers("fresh-token"))

    assert response.status_code == 400
    assert ProjectDocument.find_one({"project_id": project_id}).run() is not None


def test_deleting_project_clears_member_defaults(
    test_client: TestClient, shared_project: None
) -> None:
    """Members whose default was a deleted project are left without a default."""
    project_id = _create(test_client, "creator-token", "Shortlived").json()["project_id"]
    test_client.post(
        f"/projects/{project_id}/members",
        headers=_headers("creator-token"),
        json={"username": "plain"},
    )
    test_client.put(
        "/auth/me/default-project",
        headers=_headers("plain-token"),
        json={"project_id": project_id},
    )

    response = test_client.delete(f"/projects/{project_id}", headers=_headers("creator-token"))

    assert response.status_code == 204
    me = test_client.get("/auth/me", headers=_headers("plain-token")).json()
    assert me["default_project_id"] is None
    assert ProjectMembershipDocument.find_one({"project_id": project_id}).run() is None


def test_admin_grants_project_creation(test_client: TestClient, shared_project: None) -> None:
    """An administrator turns project creation on for a user through user settings."""
    response = test_client.put(
        "/admin/users/plain",
        headers=_headers("admin-token"),
        json={"can_create_projects": True},
    )

    assert response.status_code == 200
    assert response.json()["can_create_projects"] is True
    assert _create(test_client, "plain-token", "Granted").status_code == 201
