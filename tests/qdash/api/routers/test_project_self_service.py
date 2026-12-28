"""Tests for self-service project creation and multi-project membership."""

from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pymongo.database import Database as PyMongoDatabase

from qdash.api.lib.errors import ConflictError, PermissionDeniedError, ValidationError
from qdash.api.schemas.auth import User
from qdash.api.services.project_service import ProjectService
from qdash.datamodel.project import ProjectRole
from qdash.datamodel.system_info import SystemInfoModel
from qdash.datamodel.user import SystemRole
from qdash.dbmodel.execution.execution_history import ExecutionHistoryDocument
from qdash.dbmodel.identity.project import ProjectDocument
from qdash.dbmodel.identity.project_membership import ProjectMembershipDocument
from qdash.dbmodel.identity.user import UserDocument
from qdash.repository import MongoExecutionLockRepository
from qdash.repository.project import DuplicateProjectNameError, MongoProjectRepository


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


def test_owner_transfer_to_unknown_user_is_not_found(
    test_client: TestClient, shared_project: None
) -> None:
    """Owners and administrators both get 404 for a username that does not exist."""
    project_id = _create(test_client, "creator-token", "Typo").json()["project_id"]

    for token in ("creator-token", "admin-token"):
        response = test_client.post(
            f"/projects/{project_id}/transfer",
            headers=_headers(token),
            json={"username": "nobody"},
        )
        assert response.status_code == 404
        assert response.json()["detail"] == "User 'nobody' not found"


def test_rejected_transfer_keeps_membership_roles(
    test_client: TestClient, shared_project: None
) -> None:
    """A transfer refused for a name clash leaves ownership and roles unchanged."""
    test_client.put(
        "/admin/users/plain", headers=_headers("admin-token"), json={"can_create_projects": True}
    )
    _create(test_client, "plain-token", "Team")
    project_id = _create(test_client, "creator-token", "Team").json()["project_id"]
    owner = _headers("creator-token")
    test_client.post(f"/projects/{project_id}/members", headers=owner, json={"username": "plain"})

    response = test_client.post(
        f"/projects/{project_id}/transfer", headers=owner, json={"username": "plain"}
    )

    assert response.status_code == 409
    project = ProjectDocument.find_one({"project_id": project_id}).run()
    assert project is not None
    assert project.owner_username == "creator"
    roles = {
        m.username: m.role for m in ProjectMembershipDocument.find({"project_id": project_id}).run()
    }
    assert roles == {"creator": ProjectRole.OWNER, "plain": ProjectRole.VIEWER}


def test_failed_owner_write_changes_no_membership(
    init_db: PyMongoDatabase[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The owner is written first, so its failure, a name clash or not, leaves roles alone."""
    owner = _add_user("owner")
    _add_user("member")
    _add_user("outsider")
    _add_project("team", owner, {"member": ProjectRole.VIEWER})
    service = ProjectService()

    failures: list[Exception] = []

    def fail(*_: object, **__: object) -> None:
        raise failures.pop()

    monkeypatch.setattr(service, "_new_owner_has_project_named", lambda *_: False)
    monkeypatch.setattr(service._project_repo, "replace_owner", fail)

    cases = [
        (target, error, expected)
        for target in ("member", "outsider")
        for error, expected in (
            (DuplicateProjectNameError("Team"), ConflictError),
            (RuntimeError("connection lost"), RuntimeError),
        )
    ]
    for target, error, expected in cases:
        failures.append(error)
        with pytest.raises(expected):
            service.transfer_ownership("team", target, admin_username="owner")
        roles = {
            m.username: (m.role, m.status)
            for m in ProjectMembershipDocument.find({"project_id": "team"}).run()
        }
        assert roles == {
            "owner": (ProjectRole.OWNER, "active"),
            "member": (ProjectRole.VIEWER, "active"),
        }


@pytest.mark.parametrize("target", ["member", "outsider"])
def test_failed_membership_write_restores_owner_and_roles(
    init_db: PyMongoDatabase[Any], monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    """When promoting the new owner fails, the project and every role go back as they were."""
    owner = _add_user("owner")
    _add_user("member")
    _add_user("outsider")
    _add_project("team", owner, {"member": ProjectRole.VIEWER})
    service = ProjectService()
    real_update = service._membership_repo.update_role_with_epoch

    def update(membership_id: Any, **kwargs: Any) -> bool:
        # The previous owner's demotion succeeds; the new owner's promotion fails.
        if kwargs["role"] == ProjectRole.OWNER:
            raise RuntimeError("membership write failed")
        return real_update(membership_id, **kwargs)

    def create_membership(*_: object, **__: object) -> None:
        raise RuntimeError("membership write failed")

    monkeypatch.setattr(service._membership_repo, "update_role_with_epoch", update)
    monkeypatch.setattr(service._membership_repo, "create_membership_with_epoch", create_membership)

    with pytest.raises(RuntimeError, match="membership write failed"):
        service.transfer_ownership("team", target, admin_username="owner")

    project = ProjectDocument.find_one({"project_id": "team"}).run()
    assert project is not None
    assert (project.owner_user_id, project.owner_username) == (owner.user_id, "owner")
    roles = {
        m.username: (m.role, m.status)
        for m in ProjectMembershipDocument.find({"project_id": "team"}).run()
    }
    assert roles == {
        "owner": (ProjectRole.OWNER, "active"),
        "member": (ProjectRole.VIEWER, "active"),
    }


def test_failed_membership_read_restores_owner(
    init_db: PyMongoDatabase[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A membership read failing after the owner changed hands the project back."""
    owner = _add_user("owner")
    _add_user("member")
    _add_project("team", owner, {"member": ProjectRole.VIEWER})
    service = ProjectService()

    def unreadable(**_: object) -> None:
        raise RuntimeError("membership read failed")

    monkeypatch.setattr(service._membership_repo, "find_for_user", unreadable)

    with pytest.raises(RuntimeError, match="membership read failed"):
        service.transfer_ownership("team", "member", admin_username="owner")

    project = ProjectDocument.find_one({"project_id": "team"}).run()
    assert project is not None
    assert (project.owner_user_id, project.owner_username) == (owner.user_id, "owner")
    roles = {
        m.username: m.role for m in ProjectMembershipDocument.find({"project_id": "team"}).run()
    }
    assert roles == {"owner": ProjectRole.OWNER, "member": ProjectRole.VIEWER}
    # The lock is released, so the next transfer runs.
    monkeypatch.undo()
    assert service.transfer_ownership("team", "member", admin_username="owner").owner_username == (
        "member"
    )


def test_chained_transfer_waits_for_the_running_one(
    init_db: PyMongoDatabase[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A transfer started while another is between its owner and membership writes is refused.

    The project stays readable and savable while the lock is held, and the first transfer
    ends with a single owner.
    """
    owner = _add_user("owner")
    _add_user("first")
    _add_user("second")
    _add_project("team", owner, {"first": ProjectRole.VIEWER, "second": ProjectRole.VIEWER})
    service = ProjectService()
    repo = MongoProjectRepository()
    real_find_one = service._membership_repo.find_one
    seen: dict[str, Any] = {}

    def pause(query: dict[str, Any]) -> ProjectMembershipDocument | None:
        # Transfer A changed the owner to "first" and stops before its membership writes.
        if "chained" not in seen:
            with pytest.raises(ConflictError, match="in progress") as chained:
                ProjectService().transfer_ownership("team", "second", admin_username="first")
            seen["chained"] = chained.value
            stored = repo.find_by_id("team")
            assert stored is not None
            seen["owner_while_locked"] = stored.owner_username
            stored.description = "edited during the transfer"
            repo.save(stored)
            raw = ProjectDocument.get_collection().find_one({"project_id": "team"})
            seen["lock_kept_by_save"] = raw is not None and "transfer_lock" in raw
        return real_find_one(query)

    monkeypatch.setattr(service._membership_repo, "find_one", pause)

    service.transfer_ownership("team", "first", admin_username="owner")

    assert seen["owner_while_locked"] == "first"
    assert seen["lock_kept_by_save"] is True
    project = ProjectDocument.find_one({"project_id": "team"}).run()
    assert project is not None
    assert (project.owner_username, project.description) == (
        "first",
        "edited during the transfer",
    )
    memberships = list(ProjectMembershipDocument.find({"project_id": "team"}).run())
    assert [m.username for m in memberships if m.role == ProjectRole.OWNER] == ["first"]
    raw = ProjectDocument.get_collection().find_one({"project_id": "team"})
    assert raw is not None
    assert "transfer_lock" not in raw


def test_transfer_lock_is_held_by_one_token_until_released_or_expired(
    init_db: PyMongoDatabase[Any],
) -> None:
    """Only the holder releases the lock, and an expired lock is free again."""
    owner = _add_user("owner")
    _add_project("team", owner, {})
    repo = MongoProjectRepository()

    assert repo.acquire_transfer_lock("team", "a") is True
    assert repo.acquire_transfer_lock("team", "b") is False
    repo.release_transfer_lock("team", "b")
    assert repo.acquire_transfer_lock("team", "b") is False
    repo.release_transfer_lock("team", "a")
    assert repo.acquire_transfer_lock("team", "b", ttl_seconds=0) is True
    assert repo.acquire_transfer_lock("team", "c") is True
    assert repo.acquire_transfer_lock("missing", "c") is False


def test_transfer_resumed_after_its_lock_expired_is_refused(
    init_db: PyMongoDatabase[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A transfer that stalls past its lock's expiry cannot undo the transfer that ran next.

    Transfer A (owner to first) stalls after its owner write; 31 seconds later transfer B
    (first to second) takes the expired lock and completes. A then resumes and is refused
    before writing a membership, so second stays the only owner.
    """
    import qdash.repository.project as project_repository

    owner = _add_user("owner")
    _add_user("first")
    _add_user("second")
    _add_project("team", owner, {"first": ProjectRole.VIEWER, "second": ProjectRole.VIEWER})
    service = ProjectService()
    real_find_one = service._membership_repo.find_one
    real_now = project_repository.now
    seen: dict[str, Any] = {}

    def stall(query: dict[str, Any]) -> ProjectMembershipDocument | None:
        if "b" not in seen:
            monkeypatch.setattr(
                project_repository, "now", lambda: real_now() + timedelta(seconds=31)
            )
            seen["b"] = ProjectService().transfer_ownership(
                "team", "second", admin_username="first"
            )
        return real_find_one(query)

    monkeypatch.setattr(service._membership_repo, "find_one", stall)

    with pytest.raises(ConflictError, match="Another ownership transfer"):
        service.transfer_ownership("team", "first", admin_username="owner")

    assert seen["b"].owner_username == "second"
    project = ProjectDocument.find_one({"project_id": "team"}).run()
    assert project is not None
    assert project.owner_username == "second"
    memberships = list(ProjectMembershipDocument.find({"project_id": "team"}).run())
    active_owners = [
        m.username for m in memberships if m.role == ProjectRole.OWNER and m.status == "active"
    ]
    assert active_owners == ["second"]
    assert {m.username: m.role for m in memberships}["owner"] == ProjectRole.EDITOR


def test_stalled_transfer_cannot_overwrite_a_later_transfers_memberships(
    init_db: PyMongoDatabase[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Membership writes are fenced by the transfer epoch, not only checked against the lock.

    Transfer A (owner to first) stalls right after its lock check passed; 31 seconds later
    transfer B (first to owner) takes the expired lock and completes. When A resumes, each
    of its writes carries an older epoch than B's and is refused, so B's result stands.
    """
    import qdash.repository.project as project_repository

    owner = _add_user("owner")
    _add_user("first")
    _add_project("team", owner, {"first": ProjectRole.VIEWER})
    service = ProjectService()
    real_has_lock = service._project_repo.has_transfer_lock
    real_now = project_repository.now
    seen: dict[str, Any] = {}

    def stall_after_check(project_id: str, token: str) -> bool:
        held = real_has_lock(project_id, token)
        monkeypatch.setattr(project_repository, "now", lambda: real_now() + timedelta(seconds=31))
        seen["b"] = ProjectService().transfer_ownership("team", "owner", admin_username="first")
        return held

    monkeypatch.setattr(service._project_repo, "has_transfer_lock", stall_after_check)

    with pytest.raises(ConflictError, match="Another ownership transfer"):
        service.transfer_ownership("team", "first", admin_username="owner")

    assert seen["b"].owner_username == "owner"
    project = ProjectDocument.find_one({"project_id": "team"}).run()
    assert project is not None
    assert project.owner_username == "owner"
    memberships = list(ProjectMembershipDocument.find({"project_id": "team"}).run())
    assert {m.username: (m.role, m.status) for m in memberships} == {
        "owner": (ProjectRole.OWNER, "active"),
        "first": (ProjectRole.EDITOR, "active"),
    }
    # The fencing tokens are stored outside the models, which read without them.
    raw_project = ProjectDocument.get_collection().find_one({"project_id": "team"})
    assert raw_project is not None
    assert raw_project["transfer_epoch"] == 2
    raw_epochs = {
        row["username"]: row.get("transfer_epoch")
        for row in ProjectMembershipDocument.get_collection().find({"project_id": "team"})
    }
    assert raw_epochs == {"owner": 2, "first": 2}


@pytest.mark.parametrize("failure", ["promotion", "lock", "read"])
def test_failed_transfer_restores_its_owner_left_by_a_stalled_one(
    init_db: PyMongoDatabase[Any], monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    """A failed transfer gives the owner it restores the Owner role, whatever was read before.

    Transfer A (owner to first) demotes owner, then stalls before promoting first. 31 seconds
    later transfer B (first to second) takes the expired lock and fails: on the promotion of
    second, before any membership write, or while reading the memberships. B restores first
    as owner; first's membership must
    be an active Owner one, not the Viewer one A had not promoted yet. A then resumes and is
    refused without touching what B restored.
    """
    import qdash.repository.project as project_repository
    from qdash.api.lib.project import effective_project_role

    users = {name: _add_user(name) for name in ("owner", "first", "second")}
    _add_project(
        "team", users["owner"], {"first": ProjectRole.VIEWER, "second": ProjectRole.VIEWER}
    )
    service = ProjectService()
    real_update = service._membership_repo.update_role_with_epoch
    real_now = project_repository.now
    seen: dict[str, Any] = {}

    def fail_b(*_args: Any, **kwargs: Any) -> bool:
        if kwargs["role"] == ProjectRole.OWNER:
            raise RuntimeError("membership store unavailable")
        return real_update(*_args, **kwargs)

    def stall_before_promotion(membership_id: Any, **kwargs: Any) -> bool:
        if kwargs["role"] == ProjectRole.OWNER and "b" not in seen:
            monkeypatch.setattr(
                project_repository, "now", lambda: real_now() + timedelta(seconds=31)
            )
            later = ProjectService()
            if failure == "promotion":
                monkeypatch.setattr(later._membership_repo, "update_role_with_epoch", fail_b)
                expected: type[Exception] = RuntimeError
            elif failure == "lock":
                monkeypatch.setattr(later._project_repo, "has_transfer_lock", lambda *_: False)
                expected = ConflictError
            else:

                def fail_read(**_kwargs: Any) -> None:
                    raise RuntimeError("membership store unavailable")

                monkeypatch.setattr(later._membership_repo, "find_for_user", fail_read)
                expected = RuntimeError
            with pytest.raises(expected) as seen["b"]:
                later.transfer_ownership("team", "second", admin_username="first")
        return real_update(membership_id, **kwargs)

    monkeypatch.setattr(service._membership_repo, "update_role_with_epoch", stall_before_promotion)

    with pytest.raises(ConflictError, match="Another ownership transfer"):
        service.transfer_ownership("team", "first", admin_username="owner")

    assert "b" in seen
    project = ProjectDocument.find_one({"project_id": "team"}).run()
    assert project is not None
    assert project.owner_username == "first"
    memberships = {
        m.username: m for m in ProjectMembershipDocument.find({"project_id": "team"}).run()
    }
    assert {name: (m.role, m.status) for name, m in memberships.items()} == {
        "owner": (ProjectRole.EDITOR, "active"),
        "first": (ProjectRole.OWNER, "active"),
        "second": (ProjectRole.VIEWER, "active"),
    }
    effective = {
        name: effective_project_role(project, user.user_id, memberships[name].role)
        for name, user in users.items()
    }
    assert effective == {
        "owner": ProjectRole.EDITOR,
        "first": ProjectRole.OWNER,
        "second": ProjectRole.VIEWER,
    }


@pytest.mark.parametrize("meanwhile", ["overtaken", "expired"])
def test_transfer_stalled_before_creating_the_owner_membership_is_refused(
    init_db: PyMongoDatabase[Any], monkeypatch: pytest.MonkeyPatch, meanwhile: str
) -> None:
    """A transfer whose lock expired before it created the new owner's membership is undone.

    Transfer A (owner to outsider, who has no membership) stalls 31 seconds before creating
    one. Either transfer B (outsider to owner) completes meanwhile, keeping outsider as an
    editor, so A's insert clashes with that row; or nothing else runs, A's insert lands, and
    the lock check after it refuses A, deletes the row and gives the project back to owner.
    """
    import qdash.repository.project as project_repository

    owner = _add_user("owner")
    _add_user("outsider")
    _add_project("team", owner, {})
    service = ProjectService()
    real_create = service._membership_repo.create_membership_with_epoch
    real_now = project_repository.now

    def stall_before_create(project_id: str, **kwargs: Any) -> Any:
        monkeypatch.setattr(project_repository, "now", lambda: real_now() + timedelta(seconds=31))
        if meanwhile == "overtaken":
            later = ProjectService().transfer_ownership("team", "owner", admin_username="outsider")
            assert later.owner_username == "owner"
        return real_create(project_id, **kwargs)

    monkeypatch.setattr(
        service._membership_repo, "create_membership_with_epoch", stall_before_create
    )

    with pytest.raises(ConflictError, match="Another ownership transfer"):
        service.transfer_ownership("team", "outsider", admin_username="owner")

    project = ProjectDocument.find_one({"project_id": "team"}).run()
    assert project is not None
    assert project.owner_username == "owner"
    memberships = list(ProjectMembershipDocument.find({"project_id": "team"}).run())
    expected = {"owner": (ProjectRole.OWNER, "active")}
    if meanwhile == "overtaken":
        expected["outsider"] = (ProjectRole.EDITOR, "active")
    assert {m.username: (m.role, m.status) for m in memberships} == expected


def test_membership_writes_respect_the_transfer_epoch(init_db: PyMongoDatabase[Any]) -> None:
    """An older epoch neither writes nor undoes a membership a later epoch wrote."""
    from qdash.repository import MongoProjectMembershipRepository

    owner = _add_user("owner")
    _add_user("member")
    _add_project("team", owner, {"member": ProjectRole.VIEWER})
    repo = MongoProjectMembershipRepository()
    member = repo.find_one({"project_id": "team", "username": "member"})
    assert member is not None and member.id is not None
    write = {
        "status": "active",
        "user_id": member.user_id,
        "updated_at": member.system_info.updated_at,
    }

    assert repo.update_role_with_epoch(member.id, role=ProjectRole.EDITOR, epoch=2, **write)
    assert not repo.update_role_with_epoch(member.id, role=ProjectRole.OWNER, epoch=1, **write)
    assert not repo.update_role_with_epoch(member.id, role=ProjectRole.OWNER, epoch=2, **write)
    assert not repo.restore_role_with_epoch(member.id, role=ProjectRole.VIEWER, epoch=1, **write)
    assert repo.restore_role_with_epoch(member.id, role=ProjectRole.VIEWER, epoch=2, **write)
    stored = repo.find_one({"project_id": "team", "username": "member"})
    assert stored is not None
    assert stored.role == ProjectRole.VIEWER

    # The owner role is ensured by user, for the epoch that wrote it or a later one.
    owner_write = {"updated_at": member.system_info.updated_at}
    assert member.user_id is not None
    assert not repo.ensure_owner_role_with_epoch("team", member.user_id, epoch=1, **owner_write)
    assert repo.ensure_owner_role_with_epoch("team", member.user_id, epoch=2, **owner_write)
    assert not repo.ensure_owner_role_with_epoch("team", "u-none", epoch=9, **owner_write)
    stored = repo.find_one({"project_id": "team", "username": "member"})
    assert stored is not None
    assert (stored.role, stored.status) == (ProjectRole.OWNER, "active")

    created = repo.create_membership_with_epoch(
        "team",
        user_id="u-new",
        username="newcomer",
        role=ProjectRole.OWNER,
        invited_by_user_id=None,
        invited_by=None,
        epoch=3,
    )
    assert created is not None and created.id is not None
    duplicate = repo.create_membership_with_epoch(
        "team",
        user_id="u-new",
        username="newcomer",
        role=ProjectRole.OWNER,
        invited_by_user_id=None,
        invited_by=None,
        epoch=4,
    )
    assert duplicate is None
    assert not repo.delete_if_epoch(created.id, 2)
    assert repo.delete_if_epoch(created.id, 3)


def test_owner_membership_of_a_non_owner_counts_as_editor(
    init_db: PyMongoDatabase[Any],
) -> None:
    """Only the user the project names as owner gets the Owner role from an owner membership."""
    from fastapi import HTTPException

    from qdash.api.lib.project import _check_permission
    from qdash.datamodel.project import ProjectPermission

    owner = _add_user("owner")
    stale = _add_user("stale")
    _add_project("team", owner, {"stale": ProjectRole.OWNER})

    def as_user(user: UserDocument) -> User:
        return User(user_id=user.user_id, username=user.username)

    _, role = _check_permission("team", as_user(stale), ProjectPermission.WRITE)
    assert role == ProjectRole.EDITOR
    with pytest.raises(HTTPException) as refused:
        _check_permission("team", as_user(stale), ProjectPermission.ADMIN)
    assert refused.value.status_code == 403
    _, owner_role = _check_permission("team", as_user(owner), ProjectPermission.ADMIN)
    assert owner_role == ProjectRole.OWNER


def test_owner_cannot_delete_stored_default_behind_stale_snapshot(
    init_db: PyMongoDatabase[Any],
) -> None:
    """Deletion checks the stored default, not a cached copy of the requester."""
    stored = _add_user("fresh", can_create_projects=True)
    service = ProjectService()
    requester = User(user_id=stored.user_id, username="fresh", can_create_projects=True)
    project = service.create_owned_project(requester, "Only")

    # The stale snapshot still says the user has no default project.
    with pytest.raises(ValidationError):
        service.delete_owned_project(project, requester)
    assert ProjectDocument.find_one({"project_id": project.project_id}).run() is not None


def test_default_project_write_keeps_concurrent_user_changes(
    test_client: TestClient, shared_project: None
) -> None:
    """Setting a default does not restore a grant revoked after the user was read."""
    created = _create(test_client, "creator-token", "Benchmarks").json()
    service = ProjectService()
    stale = UserDocument.find_one({"username": "creator"}).run()
    assert stale is not None
    test_client.put(
        "/admin/users/creator",
        headers=_headers("admin-token"),
        json={"can_create_projects": False},
    )

    service.set_user_default_project(stale, created["project_id"])

    stored = UserDocument.find_one({"username": "creator"}).run()
    assert stored is not None
    assert stored.default_project_id == created["project_id"]
    assert stored.can_create_projects is False


def test_first_project_default_is_not_overwritten_by_stale_snapshot(
    init_db: PyMongoDatabase[Any],
) -> None:
    """Automatic default assignment applies only while no default is stored."""
    stored = _add_user("fresh", can_create_projects=True, default_project_id="elsewhere")
    requester = User(user_id=stored.user_id, username="fresh", can_create_projects=True)

    ProjectService().create_owned_project(requester, "Second")

    reread = UserDocument.find_one({"username": "fresh"}).run()
    assert reread is not None
    assert reread.default_project_id == "elsewhere"


def test_project_repository_reports_name_clash_on_save(init_db: PyMongoDatabase[Any]) -> None:
    """The repository turns the unique owner/name index violation into a domain error."""
    owner = _add_user("owner")
    _add_project("alpha", owner, {})
    _add_project("beta", owner, {})
    repo = MongoProjectRepository()
    beta = repo.find_by_id("beta")
    assert beta is not None
    beta.name = "Alpha"

    with pytest.raises(DuplicateProjectNameError):
        repo.save(beta)


def test_duplicate_project_name_is_a_conflict(
    test_client: TestClient, shared_project: None
) -> None:
    """Creating or renaming to a name the owner already uses is refused with 409."""
    _create(test_client, "creator-token", "Benchmarks")
    second = _create(test_client, "creator-token", "Exploration").json()

    created = _create(test_client, "creator-token", " Benchmarks ")
    renamed = test_client.patch(
        f"/projects/{second['project_id']}",
        headers=_headers("creator-token"),
        json={"name": "Benchmarks"},
    )

    assert created.status_code == 409
    assert renamed.status_code == 409
    assert ProjectDocument.find({"name": "Benchmarks"}).count() == 1
    stored = ProjectDocument.find_one({"project_id": second["project_id"]}).run()
    assert stored is not None
    assert stored.name == "Exploration"


def test_project_is_removed_when_owner_membership_fails(
    init_db: PyMongoDatabase[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A project whose owner membership cannot be written is not left behind."""
    _add_user("fresh", can_create_projects=True)
    service = ProjectService()

    def fail(**_: object) -> None:
        raise RuntimeError("connection lost")

    monkeypatch.setattr(service, "_ensure_membership", fail)

    with pytest.raises(RuntimeError, match="connection lost"):
        service.create_project(owner_username="fresh", name="Orphan")
    assert ProjectDocument.find_one({"name": "Orphan"}).run() is None


def test_revoked_creation_grant_applies_behind_stale_snapshot(
    init_db: PyMongoDatabase[Any],
) -> None:
    """Project creation reads the stored grant, so a revocation is seen at once."""
    stored = _add_user("fresh", can_create_projects=False)
    stale = User(user_id=stored.user_id, username="fresh", can_create_projects=True)

    with pytest.raises(PermissionDeniedError):
        ProjectService().create_owned_project(stale, "Sneaky")
    assert ProjectDocument.find_one({"name": "Sneaky"}).run() is None


@pytest.mark.parametrize("via_admin", [False, True])
def test_removed_member_loses_default_project(
    test_client: TestClient, shared_project: None, via_admin: bool
) -> None:
    """Removing a member clears their default when it pointed at that project."""
    project_id = _create(test_client, "creator-token", "Team").json()["project_id"]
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

    if via_admin:
        url, token = f"/admin/projects/{project_id}/members/plain", "admin-token"
    else:
        url, token = f"/projects/{project_id}/members/plain", "creator-token"
    response = test_client.delete(url, headers=_headers(token))
    assert response.status_code in (200, 204)

    me = test_client.get("/auth/me", headers=_headers("plain-token")).json()
    assert me["default_project_id"] is None


def test_removing_member_keeps_their_other_default(
    test_client: TestClient, shared_project: None
) -> None:
    """A member whose default is another project keeps it after being removed."""
    project_id = _create(test_client, "creator-token", "Team").json()["project_id"]
    test_client.post(
        f"/projects/{project_id}/members",
        headers=_headers("creator-token"),
        json={"username": "plain"},
    )

    test_client.delete(f"/projects/{project_id}/members/plain", headers=_headers("creator-token"))

    me = test_client.get("/auth/me", headers=_headers("plain-token")).json()
    assert me["default_project_id"] == "shared"


def test_owned_project_fallback_needs_exactly_one_project(
    test_client: TestClient, init_db: PyMongoDatabase[Any]
) -> None:
    """Without a default, requests resolve only to the single project the user owns."""
    owner = _add_user("owner", can_create_projects=True)
    _add_project("alpha", owner, {})

    assert test_client.get("/chips", headers=_headers("owner-token")).status_code == 200

    _add_project("beta", owner, {})
    ambiguous = test_client.get("/chips", headers=_headers("owner-token"))
    assert ambiguous.status_code == 400
    assert "X-Project-Id" in ambiguous.json()["detail"]
    assert test_client.get("/chips", headers=_headers("owner-token", "beta")).status_code == 200

    _add_user("nobody")
    assert test_client.get("/chips", headers=_headers("nobody-token")).status_code == 400


def test_project_with_running_execution_cannot_be_deleted(
    test_client: TestClient, shared_project: None
) -> None:
    """A held execution lock or a running execution blocks deletion with 409."""
    project_id = _create(test_client, "creator-token", "Busy").json()["project_id"]
    lock = MongoExecutionLockRepository()

    lock.lock(project_id, "exec-1")
    locked = test_client.delete(f"/projects/{project_id}", headers=_headers("creator-token"))
    lock.unlock(project_id, "exec-1")

    ExecutionHistoryDocument(
        project_id=project_id,
        username="creator",
        name="flow",
        execution_id="exec-2",
        calib_data_path="/tmp/calib",
        note={},
        status="running",
        tags=[],
        chip_id="chip-1",
        message="",
        system_info=SystemInfoModel(),
    ).insert()
    running = test_client.delete(f"/projects/{project_id}", headers=_headers("creator-token"))

    assert locked.status_code == 409
    assert running.status_code == 409
    assert ProjectDocument.find_one({"project_id": project_id}).run() is not None

    ExecutionHistoryDocument.find({"project_id": project_id}).update_many(
        {"$set": {"status": "completed"}}
    ).run()
    deleted = test_client.delete(f"/projects/{project_id}", headers=_headers("creator-token"))
    assert deleted.status_code == 204


def test_transfer_to_disabled_user_is_refused(
    test_client: TestClient, shared_project: None
) -> None:
    """Ownership never goes to an account that cannot sign in."""
    project_id = _create(test_client, "creator-token", "Handover").json()["project_id"]
    UserDocument.find_one({"username": "plain"}).update({"$set": {"disabled": True}}).run()

    response = test_client.post(
        f"/projects/{project_id}/transfer",
        headers=_headers("admin-token"),
        json={"username": "plain"},
    )

    assert response.status_code == 400
    project = ProjectDocument.find_one({"project_id": project_id}).run()
    assert project is not None
    assert project.owner_username == "creator"


def test_transfer_response_reports_callers_new_role(
    test_client: TestClient, shared_project: None
) -> None:
    """The previous owner learns from the response that they are now an editor."""
    project_id = _create(test_client, "creator-token", "Handover").json()["project_id"]
    owner = _headers("creator-token")
    test_client.post(f"/projects/{project_id}/members", headers=owner, json={"username": "plain"})

    response = test_client.post(
        f"/projects/{project_id}/transfer", headers=owner, json={"username": "plain"}
    )

    assert response.status_code == 200
    assert response.json()["role"] == "editor"


def test_concurrent_transfer_keeps_a_single_owner(
    init_db: PyMongoDatabase[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A transfer that lost the race is refused without touching any membership."""
    owner = _add_user("owner")
    first = _add_user("first")
    _add_user("second")
    _add_project("team", owner, {"first": ProjectRole.VIEWER, "second": ProjectRole.VIEWER})
    service = ProjectService()
    real_replace_owner = service._project_repo.replace_owner

    def race(project_id: str, **kwargs: Any) -> int | None:
        # Another writer hands the project to "first" between the read and the write.
        ProjectDocument.get_collection().update_one(
            {"project_id": project_id},
            {"$set": {"owner_user_id": first.user_id, "owner_username": "first"}},
        )
        for username, role in (("owner", ProjectRole.EDITOR), ("first", ProjectRole.OWNER)):
            ProjectMembershipDocument.find_one(
                {"project_id": project_id, "username": username}
            ).update({"$set": {"role": role}}).run()
        return real_replace_owner(project_id, **kwargs)

    monkeypatch.setattr(service._project_repo, "replace_owner", race)

    with pytest.raises(ConflictError, match="owner changed during the transfer"):
        service.transfer_ownership("team", "second", admin_username="owner")

    project = ProjectDocument.find_one({"project_id": "team"}).run()
    assert project is not None
    assert project.owner_username == "first"
    memberships = list(ProjectMembershipDocument.find({"project_id": "team"}).run())
    assert {m.username: m.role for m in memberships} == {
        "owner": ProjectRole.EDITOR,
        "first": ProjectRole.OWNER,
        "second": ProjectRole.VIEWER,
    }
    active_owners = [
        m.username for m in memberships if m.role == ProjectRole.OWNER and m.status == "active"
    ]
    assert active_owners == ["first"]


def test_failed_rollback_does_not_hide_the_transfer_error(
    init_db: PyMongoDatabase[Any],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """When restoring memberships fails too, the original failure is still raised."""
    owner = _add_user("owner")
    _add_user("member")
    _add_project("team", owner, {"member": ProjectRole.VIEWER})
    service = ProjectService()
    real_update = service._membership_repo.update_role_with_epoch

    def update(membership_id: Any, **kwargs: Any) -> bool:
        # The demotion succeeds and the promotion fails.
        if kwargs["role"] == ProjectRole.OWNER:
            raise RuntimeError("membership write failed")
        return real_update(membership_id, **kwargs)

    def restore(*_: object, **__: object) -> bool:
        raise RuntimeError("rollback failed")

    monkeypatch.setattr(service._membership_repo, "update_role_with_epoch", update)
    monkeypatch.setattr(service._membership_repo, "ensure_owner_role_with_epoch", restore)

    with pytest.raises(RuntimeError, match="membership write failed"):
        service.transfer_ownership("team", "member", admin_username="owner")
    assert "Could not restore the memberships of project team" in caplog.text
    # The owner is still handed back, so the project keeps the owner its roles name.
    project = ProjectDocument.find_one({"project_id": "team"}).run()
    assert project is not None
    assert project.owner_username == "owner"


def test_project_repository_reports_name_clash_on_insert(init_db: PyMongoDatabase[Any]) -> None:
    """The insert path turns the owner/name index violation into the same domain error."""
    owner = _add_user("owner")
    _add_project("alpha", owner, {})
    clash = ProjectDocument(
        project_id="other",
        name="Alpha",
        owner_user_id=owner.user_id,
        owner_username=owner.username,
    )

    with pytest.raises(DuplicateProjectNameError):
        MongoProjectRepository().insert(clash)


def _as_user(user: UserDocument) -> User:
    return User(user_id=user.user_id, username=user.username, system_role=user.system_role)


def test_owner_transfer_is_refused_once_an_admin_transferred_first(
    init_db: PyMongoDatabase[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """An owner's transfer authorized before the lock cannot overrule a later owner.

    The owner's request passes its check, then stalls before taking the lock while an
    administrator hands the project to second. When the request resumes, the owner it was
    authorized as is no longer the owner, so it is refused and second keeps the project.
    """
    owner = _add_user("owner")
    _add_user("admin", system_role=SystemRole.ADMIN)
    _add_user("first")
    _add_user("second")
    _add_project("team", owner, {"first": ProjectRole.EDITOR, "second": ProjectRole.EDITOR})
    service = ProjectService()
    real_transfer = service.transfer_ownership

    def stall_before_lock(**kwargs: Any) -> Any:
        ProjectService().transfer_ownership("team", "second", admin_username="admin")
        return real_transfer(**kwargs)

    monkeypatch.setattr(service, "transfer_ownership", stall_before_lock)

    with pytest.raises(PermissionDeniedError):
        service.transfer_ownership_as(_as_user(owner), "team", "first")

    project = ProjectDocument.find_one({"project_id": "team"}).run()
    assert project is not None
    assert project.owner_username == "second"
    memberships = list(ProjectMembershipDocument.find({"project_id": "team"}).run())
    assert {m.username: m.role for m in memberships} == {
        "owner": ProjectRole.EDITOR,
        "first": ProjectRole.EDITOR,
        "second": ProjectRole.OWNER,
    }


def test_failed_transfer_gives_a_membershipless_owner_an_owner_membership(
    init_db: PyMongoDatabase[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The restored owner gets an active Owner membership even if it had none before."""
    owner = _add_user("owner")
    _add_user("member")
    _add_project("team", owner, {"member": ProjectRole.VIEWER})
    ProjectMembershipDocument.find({"project_id": "team", "username": "owner"}).delete().run()
    service = ProjectService()

    def fail_promotion(*_args: Any, **_kwargs: Any) -> bool:
        raise RuntimeError("membership write failed")

    monkeypatch.setattr(service._membership_repo, "update_role_with_epoch", fail_promotion)

    with pytest.raises(RuntimeError, match="membership write failed"):
        service.transfer_ownership("team", "member", admin_username="owner")

    project = ProjectDocument.find_one({"project_id": "team"}).run()
    assert project is not None
    assert project.owner_username == "owner"
    memberships = list(ProjectMembershipDocument.find({"project_id": "team"}).run())
    assert {m.username: (m.role, m.status) for m in memberships} == {
        "owner": (ProjectRole.OWNER, "active"),
        "member": (ProjectRole.VIEWER, "active"),
    }
    restored = next(m for m in memberships if m.username == "owner")
    assert restored.user_id == owner.user_id


def test_project_lists_and_transfer_responses_report_the_effective_role(
    init_db: PyMongoDatabase[Any],
) -> None:
    """An owner membership of a non-owner is reported as Editor, as permission checks treat it."""
    owner = _add_user("owner")
    stale = _add_user("stale")
    _add_project("team", owner, {"stale": ProjectRole.OWNER})
    service = ProjectService()
    project = ProjectDocument.find_one({"project_id": "team"}).run()
    assert project is not None

    assert [(p.project_id, role) for p, role in service.list_projects_with_roles("stale")] == [
        ("team", ProjectRole.EDITOR)
    ]
    assert [(p.project_id, role) for p, role in service.list_projects_with_roles("owner")] == [
        ("team", ProjectRole.OWNER)
    ]
    assert service.member_role(project, _as_user(stale)) == ProjectRole.EDITOR
    assert service.member_role(project, _as_user(owner)) == ProjectRole.OWNER


def test_default_project_set_during_member_removal_is_taken_back(
    init_db: PyMongoDatabase[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A default written while the member was removed is cleared, and the request refused."""
    owner = _add_user("owner")
    member = _add_user("member")
    _add_project("team", owner, {"member": ProjectRole.VIEWER})
    service = ProjectService()
    real_set_default = service._user_repo.set_default_project

    def removed_meanwhile(user_id: str, project_id: str) -> str | None:
        # The removal clears the default before this write lands, as it ran in between.
        ProjectMembershipDocument.find({"project_id": "team", "username": "member"}).delete().run()
        return real_set_default(user_id, project_id)

    monkeypatch.setattr(service._user_repo, "set_default_project", removed_meanwhile)

    with pytest.raises(PermissionDeniedError):
        service.set_default_project(_as_user(member), "team")

    stored = UserDocument.find_one({"username": "member"}).run()
    assert stored is not None
    assert stored.default_project_id is None


def test_project_edit_keeps_an_owner_a_transfer_set_meanwhile(
    init_db: PyMongoDatabase[Any],
) -> None:
    """An edit of a project read before a transfer writes only its fields, not the old owner."""
    owner = _add_user("owner")
    _add_user("first")
    _add_project("team", owner, {"first": ProjectRole.EDITOR})
    stale = ProjectDocument.find_one({"project_id": "team"}).run()
    assert stale is not None
    ProjectService().transfer_ownership("team", "first", admin_username="owner")

    updated = ProjectService().update_project(stale, {"name": "Renamed", "tags": ["a"]})

    assert (updated.name, updated.owner_username) == ("Renamed", "first")
    stored = ProjectDocument.find_one({"project_id": "team"}).run()
    assert stored is not None
    assert (stored.name, stored.tags, stored.owner_username) == ("Renamed", ["a"], "first")
    raw = ProjectDocument.get_collection().find_one({"project_id": "team"})
    assert raw is not None
    assert raw["transfer_epoch"] == 1


@pytest.mark.parametrize("change", ["role", "removal"])
def test_member_change_refused_once_a_transfer_made_the_member_owner(
    init_db: PyMongoDatabase[Any], monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """A role edit or removal checked before a transfer completed never demotes the new owner."""
    owner = _add_user("owner")
    _add_user("first")
    _add_project("team", owner, {"first": ProjectRole.EDITOR})
    service = ProjectService()
    real_find = service._membership_repo.find_for_user

    def transferred_meanwhile(**kwargs: Any) -> Any:
        membership = real_find(**kwargs)
        ProjectService().transfer_ownership("team", "first", admin_username="owner")
        return membership

    monkeypatch.setattr(service._membership_repo, "find_for_user", transferred_meanwhile)

    def change_member() -> None:
        if change == "role":
            service.update_member("team", "first", ProjectRole.VIEWER)
        else:
            service.remove_member("team", "first", admin_username="owner")

    with pytest.raises(ConflictError, match="changed meanwhile"):
        change_member()

    memberships = list(ProjectMembershipDocument.find({"project_id": "team"}).run())
    assert {m.username: (m.role, m.status) for m in memberships} == {
        "owner": (ProjectRole.EDITOR, "active"),
        "first": (ProjectRole.OWNER, "active"),
    }


def test_project_deletion_is_refused_while_an_execution_holds_the_lock(
    init_db: PyMongoDatabase[Any],
) -> None:
    """A dispatched execution blocks deletion, and the refused deletion leaves its lock alone."""
    owner = _add_user("owner")
    _add_project("team", owner, {})
    project = ProjectDocument.find_one({"project_id": "team"}).run()
    assert project is not None
    locks = MongoExecutionLockRepository()
    assert locks.try_lock("team", execution_id="exec-1")

    with pytest.raises(ConflictError, match="running"):
        ProjectService().delete_owned_project(project, _as_user(owner))

    assert ProjectDocument.find_one({"project_id": "team"}).run() is not None
    assert locks.list_owner_execution_ids("team") == ["exec-1"]


def test_project_deletion_holds_the_execution_lock_until_it_is_done(
    init_db: PyMongoDatabase[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """No execution is dispatched while the project is being deleted, nor after it."""
    owner = _add_user("owner")
    _add_user("member")
    _add_project("team", owner, {"member": ProjectRole.EDITOR})
    project = ProjectDocument.find_one({"project_id": "team"}).run()
    assert project is not None
    service = ProjectService()
    real_delete = service._project_repo.delete_project_atomically
    locks = MongoExecutionLockRepository()
    dispatched: list[bool] = []

    def dispatch_meanwhile(project_id: str, **kwargs: Any) -> bool:
        dispatched.append(locks.try_lock(project_id, execution_id="exec-1"))
        return real_delete(project_id, **kwargs)

    monkeypatch.setattr(service._project_repo, "delete_project_atomically", dispatch_meanwhile)

    service.delete_owned_project(project, _as_user(owner))

    assert dispatched == [False]
    assert ProjectDocument.find_one({"project_id": "team"}).run() is None
    assert list(ProjectMembershipDocument.find({"project_id": "team"}).run()) == []
    # The deleted project keeps the lock, so a request authorized before cannot claim it.
    assert locks.is_locked("team")
    assert not locks.try_lock("team", execution_id="exec-2")


def test_project_deletion_found_running_releases_the_lock(init_db: PyMongoDatabase[Any]) -> None:
    """A running execution seen under the lock refuses deletion and frees the lock again."""
    owner = _add_user("owner")
    _add_project("team", owner, {})
    project = ProjectDocument.find_one({"project_id": "team"}).run()
    assert project is not None
    ExecutionHistoryDocument(
        project_id="team",
        username="owner",
        name="flow",
        execution_id="exec-1",
        calib_data_path="/tmp/calib",
        note={},
        status="running",
        tags=[],
        chip_id="chip-1",
        message="",
        system_info=SystemInfoModel(),
    ).insert()

    with pytest.raises(ConflictError, match="running"):
        ProjectService().delete_owned_project(project, _as_user(owner))

    assert ProjectDocument.find_one({"project_id": "team"}).run() is not None
    assert not MongoExecutionLockRepository().is_locked("team")


def test_owner_deletion_is_refused_once_a_transfer_completed(
    init_db: PyMongoDatabase[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A deletion authorized before a transfer leaves the new owner's project and members."""
    owner = _add_user("owner")
    _add_user("first")
    _add_project("team", owner, {"first": ProjectRole.EDITOR})
    project = ProjectDocument.find_one({"project_id": "team"}).run()
    assert project is not None
    service = ProjectService()
    real_try_lock = service._execution_lock_repo.try_lock

    def transferred_meanwhile(project_id: str, **kwargs: Any) -> bool:
        ProjectService().transfer_ownership("team", "first", admin_username="owner")
        return real_try_lock(project_id, **kwargs)

    monkeypatch.setattr(service._execution_lock_repo, "try_lock", transferred_meanwhile)

    with pytest.raises(PermissionDeniedError):
        service.delete_owned_project(project, _as_user(owner))

    stored = ProjectDocument.find_one({"project_id": "team"}).run()
    assert stored is not None
    assert stored.owner_username == "first"
    memberships = list(ProjectMembershipDocument.find({"project_id": "team"}).run())
    assert {m.username: m.role for m in memberships} == {
        "owner": ProjectRole.EDITOR,
        "first": ProjectRole.OWNER,
    }
    assert not MongoExecutionLockRepository().is_locked("team")


def test_project_deletion_waits_for_a_transfer_in_progress(
    init_db: PyMongoDatabase[Any],
) -> None:
    """While a transfer holds the project's lock, deletion is refused and changes nothing."""
    owner = _add_user("owner")
    _add_project("team", owner, {})
    project = ProjectDocument.find_one({"project_id": "team"}).run()
    assert project is not None
    assert MongoProjectRepository().acquire_transfer_lock("team", "transfer-token")

    with pytest.raises(ConflictError, match="ownership transfer"):
        ProjectService().delete_owned_project(project, _as_user(owner))

    assert ProjectDocument.find_one({"project_id": "team"}).run() is not None
    assert len(list(ProjectMembershipDocument.find({"project_id": "team"}).run())) == 1


def test_transfer_keeps_a_membershipless_owner_as_an_editor(
    init_db: PyMongoDatabase[Any],
) -> None:
    """A previous owner without a membership row gets an Editor one, like any other."""
    owner = _add_user("owner")
    _add_user("member")
    _add_project("team", owner, {"member": ProjectRole.VIEWER})
    ProjectMembershipDocument.find({"project_id": "team", "username": "owner"}).delete().run()

    ProjectService().transfer_ownership("team", "member", admin_username="owner")

    memberships = list(ProjectMembershipDocument.find({"project_id": "team"}).run())
    assert {m.username: (m.role, m.status) for m in memberships} == {
        "owner": (ProjectRole.EDITOR, "active"),
        "member": (ProjectRole.OWNER, "active"),
    }
    kept = next(m for m in memberships if m.username == "owner")
    assert kept.user_id == owner.user_id


def test_stale_default_rollback_keeps_a_later_default(
    init_db: PyMongoDatabase[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Taking back a refused default undoes only that write, not a later request's one.

    The first request writes the default, then finds the member removed. Before it takes the
    default back, the member is invited again and a second request sets the same default.
    """
    import qdash.repository.user as user_repository

    owner = _add_user("owner")
    member = _add_user("member")
    _add_project("team", owner, {"member": ProjectRole.VIEWER})
    service = ProjectService()
    real_has_access = service._has_access
    # Both requests write in the same instant, so only the write token tells them apart.
    frozen = user_repository.now()
    monkeypatch.setattr(user_repository, "now", lambda: frozen)
    checks: list[str] = []

    def removed_then_invited_again(project_id: str, user: User, *args: Any) -> bool:
        checks.append(project_id)
        if len(checks) == 1:
            return real_has_access(project_id, user, *args)
        ProjectService().set_default_project(_as_user(member), "team")
        return False

    monkeypatch.setattr(service, "_has_access", removed_then_invited_again)

    with pytest.raises(PermissionDeniedError):
        service.set_default_project(_as_user(member), "team")

    stored = UserDocument.find_one({"username": "member"}).run()
    assert stored is not None
    assert stored.default_project_id == "team"


@pytest.mark.parametrize("lock", ["kept", "swept"])
def test_run_authorized_before_deletion_is_never_dispatched(
    init_db: PyMongoDatabase[Any], lock: str
) -> None:
    """A run checked before its project was deleted reaches Prefect neither way.

    The deletion keeps the project's execution lock, so the claim fails. If a stale-claim
    sweep released that lock, the claim succeeds but finds the project gone, and is released.
    """
    import asyncio
    from unittest.mock import AsyncMock

    from qdash.api.lib.errors import NotFoundError
    from qdash.api.services.flow.execution import ExecutionCoordinator

    owner = _add_user("owner")
    _add_project("team", owner, {})
    project = ProjectDocument.find_one({"project_id": "team"}).run()
    assert project is not None
    locks = MongoExecutionLockRepository()
    prefect = AsyncMock()
    coordinator = ExecutionCoordinator(
        lock_repository=locks,
        execution_repository=None,
        prefect=prefect,
        id_factory=lambda *_args, **_kwargs: "exec-1",
        project_repository=MongoProjectRepository(),
    )
    run: dict[str, Any] = {
        "project_id": "team",
        "chip_id": "chip-1",
        "parameters": {},
        "workflow": True,
    }
    coordinator.ensure_available(**run)

    ProjectService().delete_owned_project(project, _as_user(owner))
    if lock == "swept":
        locks.unlock("team")

    expected: type[Exception] = ConflictError if lock == "kept" else NotFoundError
    with pytest.raises(expected):
        asyncio.run(
            coordinator.dispatch_run(username="owner", name="flow", deployment_id="dep-1", **run)
        )

    prefect.create_flow_run.assert_not_awaited()
    assert "exec-1" not in locks.list_owner_execution_ids("team")
    if lock == "swept":
        assert not locks.is_locked("team")


def test_admin_cannot_revoke_a_member_a_transfer_made_owner(
    init_db: PyMongoDatabase[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """An administrator's removal checked before a transfer completed keeps the new owner."""
    from qdash.api.services.admin_service import AdminService

    owner = _add_user("owner")
    _add_user("first")
    _add_project("team", owner, {"first": ProjectRole.EDITOR})
    service = AdminService()
    real_find = service._membership_repo.find_for_user

    def transferred_meanwhile(**kwargs: Any) -> Any:
        membership = real_find(**kwargs)
        ProjectService().transfer_ownership("team", "first", admin_username="owner")
        return membership

    monkeypatch.setattr(service._membership_repo, "find_for_user", transferred_meanwhile)

    with pytest.raises(ConflictError, match="changed meanwhile"):
        service.remove_project_member("team", "first")

    memberships = list(ProjectMembershipDocument.find({"project_id": "team"}).run())
    assert {m.username: (m.role, m.status) for m in memberships} == {
        "owner": (ProjectRole.EDITOR, "active"),
        "first": (ProjectRole.OWNER, "active"),
    }


def test_user_deletion_keeps_a_project_transferred_meanwhile(
    init_db: PyMongoDatabase[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Deleting a user deletes the projects they still own, not one handed over meanwhile."""
    from qdash.api.services.admin_service import AdminService

    _add_user("admin", system_role=SystemRole.ADMIN)
    owner = _add_user("owner")
    _add_user("first")
    _add_project("team", owner, {"first": ProjectRole.EDITOR})
    _add_project("solo", owner, {})
    service = AdminService()
    real_find = service._project_repo.find

    def transferred_meanwhile(query: dict[str, Any]) -> Any:
        owned = real_find(query)
        ProjectService().transfer_ownership("team", "first", admin_username="admin")
        return owned

    monkeypatch.setattr(service._project_repo, "find", transferred_meanwhile)

    service.delete_user("owner", admin_username="admin")

    assert UserDocument.find_one({"username": "owner"}).run() is None
    assert ProjectDocument.find_one({"project_id": "solo"}).run() is None
    team = ProjectDocument.find_one({"project_id": "team"}).run()
    assert team is not None
    assert team.owner_username == "first"
    memberships = list(ProjectMembershipDocument.find({"project_id": "team"}).run())
    assert {m.username: m.role for m in memberships} == {"first": ProjectRole.OWNER}


@pytest.mark.parametrize("existing", [None, "revoked"])
def test_admin_cannot_add_a_member_as_owner(
    init_db: PyMongoDatabase[Any], existing: str | None
) -> None:
    """An administrator assigns the owner role only by a transfer, for a new or past member."""
    from fastapi import HTTPException

    from qdash.api.services.admin_service import AdminService

    owner = _add_user("owner")
    member = _add_user("member")
    _add_project("team", owner, {})
    if existing is not None:
        ProjectMembershipDocument(
            project_id="team",
            user_id=member.user_id,
            username="member",
            role=ProjectRole.VIEWER,
            status=existing,
        ).insert()

    with pytest.raises(HTTPException) as refused:
        AdminService().add_project_member("team", "member", ProjectRole.OWNER, "admin")

    assert refused.value.status_code == 400
    assert "ownership transfer" in str(refused.value.detail)
    stored = ProjectMembershipDocument.find_one({"project_id": "team", "username": "member"}).run()
    if existing is None:
        assert stored is None
    else:
        assert stored is not None
        assert (stored.role, stored.status) == (ProjectRole.VIEWER, existing)
