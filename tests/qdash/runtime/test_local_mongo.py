"""The managed local mongod: credentials, command line, client options, and auth bootstrap."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from qdash.runtime.binaries.mongod import (
    DATA_MARKER_NAME,
    DataMarker,
    MongodError,
    read_data_marker,
)
from qdash.runtime.local import mongo as local_mongo
from qdash.runtime.local.mongo import MongoCredentials

PASSWORD = "pa55-Wo4d-never-printed"  # noqa: S105 - a test value checked to stay hidden
CREDENTIALS = MongoCredentials("qdash-local", PASSWORD)


def test_credentials_are_generated_private_and_reused(tmp_path: Path) -> None:
    path = tmp_path / "config" / "mongo-credentials.json"
    first = local_mongo.load_or_create_credentials(path)
    assert path.stat().st_mode & 0o777 == 0o600
    assert len(first.password) >= 32
    assert first.password not in repr(first)
    assert local_mongo.load_or_create_credentials(path) == first
    path.chmod(0o644)
    local_mongo.load_or_create_credentials(path)
    assert path.stat().st_mode & 0o777 == 0o600
    path.write_text("[]")
    with pytest.raises(MongodError, match="not a valid"):
        local_mongo.load_or_create_credentials(path)


class FakeAdmin:
    def __init__(self, server: FakeMongo, authenticated: bool) -> None:
        self.server = server
        self.authenticated = authenticated

    def command(self, name: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
        from pymongo.errors import OperationFailure

        if name == "createUser":
            if self.server.create_error is not None:
                raise self.server.create_error
            if self.server.users:
                raise OperationFailure("command createUser requires authentication", 13)
            self.server.users[args[0]] = kwargs["pwd"]
            self.server.created.append((args[0], kwargs["roles"]))
        elif name == "listDatabases" and not self.authenticated:
            raise OperationFailure("Authentication failed", 18)
        return {"ok": 1}


class FakeClient:
    def __init__(self, admin: FakeAdmin) -> None:
        self.admin = admin

    def close(self) -> None:
        pass


class FakeMongo:
    def __init__(self) -> None:
        self.users: dict[str, str] = {}
        self.created: list[tuple[str, Any]] = []
        self.create_error: Exception | None = None

    def client(self, _port: int, credentials: MongoCredentials | None = None) -> FakeClient:
        ok = credentials is not None and self.users.get(credentials.username) == (
            credentials.password
        )
        return FakeClient(FakeAdmin(self, ok))


def test_auth_bootstrap_creates_the_root_user_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = FakeMongo()
    monkeypatch.setattr(local_mongo, "_client", server.client)
    marker = tmp_path / "data" / "mongo" / DATA_MARKER_NAME

    local_mongo.bootstrap_auth(17018, CREDENTIALS, marker, "9.0.8")
    assert server.created == [("qdash-local", [{"role": "root", "db": "admin"}])]
    assert read_data_marker(marker) == DataMarker("9.0.8", auth_initialized=True)

    local_mongo.bootstrap_auth(17018, CREDENTIALS, marker, "9.0.8")
    assert len(server.created) == 1, "a restart only checks the stored credentials"

    with pytest.raises(MongodError, match="rejected the stored QDash credentials"):
        local_mongo.bootstrap_auth(17018, MongoCredentials("qdash-local", "wrong"), marker, "9.0.8")


def test_auth_bootstrap_refuses_foreign_users(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = FakeMongo()
    server.users["someone"] = "else"
    monkeypatch.setattr(local_mongo, "_client", server.client)
    with pytest.raises(MongodError, match="already has users"):
        local_mongo.bootstrap_auth(1, CREDENTIALS, tmp_path / DATA_MARKER_NAME, "9.0.8")


def test_mongod_argv_is_loopback_with_auth(tmp_path: Path) -> None:
    argv = local_mongo.mongod_argv(Path("/m/mongod"), tmp_path / "db", 17018)
    assert argv == [
        "/m/mongod", "--dbpath", str(tmp_path / "db"), "--port", "17018",
        "--bind_ip", "127.0.0.1", "--auth", "--nounixsocket",
    ]  # fmt: skip


def test_client_bounds_every_socket_read(monkeypatch: pytest.MonkeyPatch) -> None:
    import pymongo

    created: list[dict[str, Any]] = []

    def client(host: str, port: int, **options: Any) -> object:
        created.append({"host": host, "port": port, **options})
        return object()

    monkeypatch.setattr(pymongo, "MongoClient", client)
    local_mongo._client(17018)
    local_mongo._client(17018, CREDENTIALS)
    for options in created:
        assert options["socketTimeoutMS"] == 5000
        assert options["serverSelectionTimeoutMS"] == 1000
        assert options["connectTimeoutMS"] == 1000
        assert options["host"] == "127.0.0.1"
    assert created[1]["authSource"] == "admin"


@pytest.mark.parametrize(
    "error_name", ["NetworkTimeout", "AutoReconnect", "ServerSelectionTimeoutError"]
)
def test_a_pymongo_failure_during_create_user_is_a_mongod_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error_name: str
) -> None:
    from pymongo import errors

    server = FakeMongo()
    server.create_error = getattr(errors, error_name)("timed out")
    monkeypatch.setattr(local_mongo, "_client", server.client)
    marker = tmp_path / DATA_MARKER_NAME
    with pytest.raises(MongodError, match=f"could not create the local MongoDB user: {error_name}"):
        local_mongo.bootstrap_auth(17018, CREDENTIALS, marker, "9.0.8")
    assert read_data_marker(marker) is None, "a failed bootstrap never marks auth as set up"
