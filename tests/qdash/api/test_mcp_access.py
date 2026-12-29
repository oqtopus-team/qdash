"""Delegated identity tests with a local issuer and the real Mongo user repository."""

from collections.abc import Iterator
from typing import Any
from unittest.mock import patch

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from qdash.api.lib import auth_cache, cloudflare_access
from qdash.api.lib.errors import AppError, PermissionDeniedError
from qdash.api.routers.auth import router
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.identity.user import UserDocument
from qdash.repository.user import MongoUserRepository

ISSUER = "https://test.cloudflareaccess.com"
WEB = "a" * 64
MCP = "b" * 64
PATH = "/auth/me/mcp-access"


@pytest.fixture
def signing_key(monkeypatch: pytest.MonkeyPatch) -> Iterator[rsa.RSAPrivateKey]:
    for key, value in {
        "ISSUER": ISSUER,
        "WEB_AUD": WEB,
        "MCP_AUD": MCP,
    }.items():
        monkeypatch.setenv("QDASH_CF_" + key, value)
    monkeypatch.setenv("CLIENT_URL", "https://lab.example.org/")
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    with patch.object(cloudflare_access, "_keys") as keys:
        keys.return_value.get_signing_key_from_jwt.return_value.key = private.public_key()
        yield private


def assertion(key: rsa.RSAPrivateKey, audience: str, **changes: Any) -> str:
    claims = {
        "iss": ISSUER,
        "aud": [audience],
        "sub": "person",
        "email": "member@example.org",
        "exp": 4102444800,
    }
    return jwt.encode({**claims, **changes}, key, algorithm="RS256")


@pytest.fixture
def client(init_db: Any) -> Iterator[TestClient]:
    """The auth routes, with the users alice and bob."""
    app = FastAPI()

    @app.exception_handler(AppError)
    def handle_error(_: Any, exc: AppError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content=exc.to_response_body())

    app.include_router(router)
    for name in ["alice", "bob"]:
        UserDocument(
            user_id=name,
            username=name,
            hashed_password="hash",
            access_token="fixture-" + name,
            system_info=SystemInfoModel(),
        ).insert()
    with TestClient(app) as test_client:
        yield test_client


def browser_headers(key: rsa.RSAPrivateKey, user: str = "alice", **changes: Any) -> dict[str, str]:
    return {
        "Authorization": "Bearer fixture-" + user,
        "Cf-Access-Jwt-Assertion": assertion(key, WEB, **changes),
    }


def confirmation(client: TestClient, headers: dict[str, str]) -> dict[str, str]:
    """The body that links the account the status page shows for ``headers``."""
    return {"expected_confirmation_id": client.get(PATH, headers=headers).json()["confirmation_id"]}


def stored_user(user_id: str) -> dict[str, Any]:
    row = UserDocument.get_collection().find_one({"user_id": user_id})
    assert row is not None
    return row


def test_access_uses_existing_public_origin(
    signing_key: rsa.RSAPrivateKey, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = cloudflare_access.access_config()
    assert config and config.host == "lab.example.org"
    for invalid in [
        "",
        "http://lab.example.org",
        "https://u@lab.example.org",
        "https://lab.example.org/path",
    ]:
        monkeypatch.setenv("CLIENT_URL", invalid)
        assert cloudflare_access.access_config() is None


def test_only_verified_user_for_a_single_application(
    signing_key: rsa.RSAPrivateKey, monkeypatch: pytest.MonkeyPatch
) -> None:
    verify = cloudflare_access.verified_identity
    for changes in [
        {"iss": "https://other.cloudflareaccess.com"},
        {"aud": [WEB, MCP]},
        {"aud": WEB},
        {"sub": ""},
        {"exp": 1},
        {"email": None},
        {"nbf": 4102444800},
    ]:
        with pytest.raises(PermissionDeniedError):
            verify(assertion(signing_key, MCP, **changes), web=False)
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    with pytest.raises(PermissionDeniedError):
        verify(assertion(other, MCP), web=False)
    monkeypatch.setenv("QDASH_CF_WEB_AUD", MCP)
    with pytest.raises(PermissionDeniedError):
        verify(assertion(signing_key, MCP), web=False)


def test_link_read_revoke_and_account_boundaries(
    client: TestClient, signing_key: rsa.RSAPrivateKey
) -> None:
    browser = browser_headers(signing_key)
    reader = {"Authorization": "Bearer cfmcp." + assertion(signing_key, MCP)}
    body = confirmation(client, browser)
    assert client.get("/auth/me", headers=reader).status_code == 403
    # An email header is no proof of a Cloudflare sign-in.
    unverified = {
        "Authorization": "Bearer fixture-alice",
        "Cf-Access-Authenticated-User-Email": "member@example.org",
    }
    assert client.get(PATH, headers=unverified).json()["confirmation_id"] is None
    assert client.put(PATH, headers=unverified, json=body).status_code == 403
    assert not client.get(PATH, headers=browser).json()["linked"]
    assert client.put(PATH, headers=browser, json=body).json()["matches"]
    assert client.put(PATH, headers=browser, json=body).status_code == 200
    bob = browser_headers(signing_key, "bob")
    assert client.put(PATH, headers=bob, json=confirmation(client, bob)).status_code == 409
    other = browser_headers(signing_key, sub="other")
    assert client.put(PATH, headers=other, json=confirmation(client, other)).status_code == 409
    result = client.get("/auth/me", headers=reader)
    assert result.json()["user_id"] == "alice"
    assert "access_token" not in result.json()
    assert client.delete(PATH, headers=reader).status_code == 403
    users = UserDocument.get_collection()
    users.update_one({"user_id": "alice"}, {"$set": {"disabled": True}})
    assert client.get("/auth/me", headers=reader).status_code == 403
    users.update_one({"user_id": "alice"}, {"$set": {"disabled": False}})
    assert client.delete(PATH, headers=browser).status_code == 204
    assert client.get("/auth/me", headers=reader).status_code == 403


def test_saving_a_user_loaded_before_unlink_does_not_restore_access(
    client: TestClient, signing_key: rsa.RSAPrivateKey
) -> None:
    repo = MongoUserRepository()
    reader = {"Authorization": "Bearer cfmcp." + assertion(signing_key, MCP)}
    # Accounts that never linked store no identity at all.
    assert "cloudflare_access_identity" not in stored_user("alice")
    assert repo.link_cloudflare_identity("alice", f"{ISSUER}/person")
    loaded = repo.find_by_username("alice")
    assert loaded is not None
    assert loaded.cloudflare_access_identity == f"{ISSUER}/person"

    loaded.display_name = "Alice"
    repo.save(loaded)
    assert stored_user("alice")["cloudflare_access_identity"] == f"{ISSUER}/person"
    assert client.get("/auth/me", headers=reader).status_code == 200

    repo.unlink_cloudflare_identity("alice")
    loaded.display_name = "Alice B."
    repo.save(loaded)

    row = stored_user("alice")
    assert row["display_name"] == "Alice B."
    assert "cloudflare_access_identity" not in row
    assert loaded.cloudflare_access_identity is None
    assert client.get("/auth/me", headers=reader).status_code == 403


def test_saving_a_user_loaded_before_link_keeps_the_link(init_db: Any) -> None:
    repo = MongoUserRepository()
    repo.insert(
        UserDocument(
            user_id="alice",
            username="alice",
            hashed_password="hash",
            access_token="fixture-alice",
            system_info=SystemInfoModel(),
        )
    )
    loaded = repo.find_by_username("alice")
    assert loaded is not None
    assert repo.link_cloudflare_identity("alice", f"{ISSUER}/person")
    repo.save(loaded)
    assert stored_user("alice")["cloudflare_access_identity"] == f"{ISSUER}/person"


@pytest.mark.parametrize("root_path", ["", "/api"])
def test_delegated_credentials_reach_no_account_route_but_me(
    client: TestClient, signing_key: rsa.RSAPrivateKey, root_path: str
) -> None:
    assert MongoUserRepository().link_cloudflare_identity("alice", f"{ISSUER}/person")
    token = "cfmcp." + assertion(signing_key, MCP)
    header = {"Authorization": "Bearer " + token}
    prefect = {"X-Forwarded-Method": "GET", "X-Forwarded-Uri": "/prefect/api/health"}
    client.app.root_path = root_path  # ty: ignore[missing-attribute]
    signed_in = {"Authorization": "Bearer fixture-alice"}
    assert client.get("/auth/prefect-access", headers={**signed_in, **prefect}).status_code == 204
    for path in ("/auth/prefect-access", PATH):
        for credentials in (
            header,
            {"Cookie": "access_token=" + token},
            {"Cookie": "token=" + token},
            {**signed_in, "Cookie": "access_token=" + token},
        ):
            response = client.get(root_path + path, headers={**credentials, **prefect})
            assert response.status_code == 403, (path, response.text)
    response = client.get(root_path + "/auth/me", headers=header)
    assert response.status_code == 200
    assert response.json()["user_id"] == "alice"
    assert client.patch(root_path + "/auth/me", headers=header, json={}).status_code == 403


def test_linking_requires_the_account_the_user_reviewed(
    client: TestClient, signing_key: rsa.RSAPrivateKey
) -> None:
    reviewed = browser_headers(signing_key)
    body = confirmation(client, reviewed)
    assert "person" not in body["expected_confirmation_id"]
    # A refreshed assertion of the same account keeps its fingerprint.
    refreshed = browser_headers(signing_key, exp=4102444801)
    assert confirmation(client, refreshed) == body

    switched = browser_headers(signing_key, sub="other", email="other@example.org")
    response = client.put(PATH, headers=switched, json=body)
    assert response.status_code == 409
    assert "confirm the account" in response.json()["detail"]
    assert client.put(PATH, headers=switched).status_code == 422
    assert "cloudflare_access_identity" not in stored_user("alice")

    assert client.put(PATH, headers=refreshed, json=body).json()["matches"]


def test_linking_reads_the_temporary_password_flag_past_the_auth_cache(
    client: TestClient, signing_key: rsa.RSAPrivateKey
) -> None:
    browser = browser_headers(signing_key)
    auth_cache.set_auth_cache_ttl(15.0)
    try:
        body = confirmation(client, browser)
        UserDocument.get_collection().update_one(
            {"user_id": "alice"}, {"$set": {"must_change_password": True}}
        )
        # The cached user still has no temporary password.
        assert not client.get("/auth/me", headers=browser).json()["must_change_password"]
        response = client.put(PATH, headers=browser, json=body)
    finally:
        auth_cache.set_auth_cache_ttl(None)
    assert response.status_code == 403
    assert response.json()["detail"] == "Change your temporary password before linking MCP."
    # A reset landing after the service's own check is caught by the update itself.
    assert not MongoUserRepository().link_cloudflare_identity("alice", f"{ISSUER}/person")
    assert "cloudflare_access_identity" not in stored_user("alice")


def test_access_uses_project_permissions_for_writes(
    test_client: TestClient, signing_key: rsa.RSAPrivateKey
) -> None:
    from qdash.datamodel.project import ProjectRole
    from qdash.dbmodel.identity.project import ProjectDocument
    from qdash.dbmodel.identity.project_membership import ProjectMembershipDocument

    UserDocument(
        user_id="member",
        username="member",
        hashed_password="hash",
        access_token="fixture-member",
        cloudflare_access_identity=f"{ISSUER}/person",
        system_info=SystemInfoModel(),
    ).insert()
    for project in ("shared", "private"):
        ProjectDocument(
            project_id=project, name=project, owner_user_id="owner", owner_username="owner"
        ).insert()
    ProjectMembershipDocument(
        project_id="shared",
        user_id="member",
        username="member",
        role=ProjectRole.VIEWER,
        status="active",
        invited_by_user_id="owner",
        invited_by="owner",
    ).insert()
    headers = {
        "Authorization": "Bearer cfmcp." + assertion(signing_key, MCP),
        "X-Project-Id": "shared",
    }
    thread = {"category": "qubit", "title": "Observation", "content": "Test observation"}
    response = test_client.post("/forum/posts", headers=headers, json=thread)
    assert response.status_code == 201
    assert response.json()["username"] == "member"
    reply = {"category": "qubit", "content": "Reply", "parent_id": response.json()["id"]}
    assert test_client.post("/forum/posts", headers=headers, json=reply).status_code == 201
    outside = {**headers, "X-Project-Id": "private"}
    assert test_client.post("/forum/posts", headers=outside, json=thread).status_code == 403
    for credential in (headers["Authorization"], "Bearer fixture-member"):
        viewer = {**headers, "Authorization": credential}
        assert (
            test_client.post("/calibration-runs/execute", headers=viewer, json={}).status_code
            == 403
        )
