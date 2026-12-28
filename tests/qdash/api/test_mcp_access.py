"""Delegated identity tests with a local issuer and the real Mongo user repository."""

from collections.abc import Iterator
from typing import Any
from unittest.mock import patch

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from fastapi.testclient import TestClient

from qdash.api.lib import cloudflare_access
from qdash.api.lib.errors import PermissionDeniedError
from qdash.api.routers.auth import router
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.identity.user import UserDocument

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
    init_db: Any, signing_key: rsa.RSAPrivateKey
) -> None:
    from fastapi.responses import JSONResponse

    from qdash.api.lib.errors import AppError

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
    browser = {
        "Authorization": "Bearer fixture-alice",
        "Cf-Access-Jwt-Assertion": assertion(signing_key, WEB),
    }
    reader = {"Authorization": "Bearer cfmcp." + assertion(signing_key, MCP)}
    with TestClient(app) as client:
        assert client.get("/auth/me", headers=reader).status_code == 403
        assert (
            client.put(
                PATH,
                headers={
                    "Authorization": "Bearer fixture-alice",
                    "Cf-Access-Authenticated-User-Email": "member@example.org",
                },
            ).status_code
            == 403
        )
        assert not client.get(PATH, headers=browser).json()["linked"]
        assert client.put(PATH, headers=browser).json()["matches"]
        assert client.put(PATH, headers=browser).status_code == 200
        assert (
            client.put(PATH, headers={**browser, "Authorization": "Bearer fixture-bob"}).status_code
            == 409
        )
        assert (
            client.put(
                PATH,
                headers={
                    **browser,
                    "Cf-Access-Jwt-Assertion": assertion(signing_key, WEB, sub="other"),
                },
            ).status_code
            == 409
        )
        result = client.get("/auth/me", headers=reader)
        assert result.json()["user_id"] == "alice"
        assert "access_token" not in result.json()
        assert client.delete(PATH, headers=reader).status_code == 403
        UserDocument.get_collection().update_one({"user_id": "alice"}, {"$set": {"disabled": True}})
        assert client.get("/auth/me", headers=reader).status_code == 403
        UserDocument.get_collection().update_one(
            {"user_id": "alice"}, {"$set": {"disabled": False}}
        )
        assert client.delete(PATH, headers=browser).status_code == 204
        assert client.get("/auth/me", headers=reader).status_code == 403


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
