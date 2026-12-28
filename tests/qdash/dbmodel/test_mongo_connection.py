"""The single MongoDB connection resolver and the callers that share it."""

from __future__ import annotations

from typing import Any

import pytest

from qdash.dbmodel import initialize, mongo_connection
from qdash.dbmodel.migration import common as migration_common
from qdash.dbmodel.mongo_connection import (
    MongoConnectionConfig,
    resolve_mongo_connection,
    resolve_mongo_max_pool_size,
)


def test_defaults_are_the_compose_service() -> None:
    assert resolve_mongo_connection({}) == MongoConnectionConfig(
        host="mongo", port=27017, db_name="qdash"
    )


def test_compose_host_ignores_the_host_side_port() -> None:
    assert resolve_mongo_connection({"MONGO_HOST": "mongo", "MONGO_PORT": "27999"}).port == 27017


def test_other_hosts_read_every_variable() -> None:
    connection = resolve_mongo_connection(
        {
            "MONGO_HOST": "127.0.0.1",
            "MONGO_PORT": "27018",
            "MONGO_DB_NAME": "lab",
            "MONGO_INITDB_ROOT_USERNAME": "root",
            "MONGO_INITDB_ROOT_PASSWORD": "s3cret",
            "QDASH_MONGO_MAX_POOL_SIZE": " 12 ",
        }
    )
    assert connection == MongoConnectionConfig(
        host="127.0.0.1",
        port=27018,
        db_name="lab",
        username="root",
        password="s3cret",
        max_pool_size=12,
    )
    assert "s3cret" not in repr(connection)


def test_blank_db_name_is_kept_as_before() -> None:
    assert resolve_mongo_connection({"MONGO_DB_NAME": ""}).db_name == ""


def test_invalid_port_raises() -> None:
    with pytest.raises(ValueError, match="invalid literal"):
        resolve_mongo_connection({"MONGO_HOST": "db", "MONGO_PORT": "x"})


def test_pool_size_is_skipped_when_not_read() -> None:
    environ = {"QDASH_MONGO_MAX_POOL_SIZE": "zero"}
    with pytest.raises(ValueError, match="QDASH_MONGO_MAX_POOL_SIZE"):
        resolve_mongo_connection(environ)
    assert resolve_mongo_connection(environ, read_pool_size=False).max_pool_size is None


def test_initialize_reexports_the_resolver() -> None:
    assert initialize.resolve_mongo_max_pool_size is resolve_mongo_max_pool_size
    assert initialize.MONGO_MAX_POOL_SIZE_ENV == mongo_connection.MONGO_MAX_POOL_SIZE_ENV


def _record(monkeypatch: pytest.MonkeyPatch, module: object) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def fake_client(host: str, **kwargs: Any) -> object:
        calls.append({"host": host, **kwargs})
        return object()

    monkeypatch.setattr(module, "MongoClient", fake_client)
    return calls


@pytest.fixture
def native_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in {
        "MONGO_HOST": "127.0.0.1",
        "MONGO_PORT": "27018",
        "MONGO_INITDB_ROOT_USERNAME": "qdash",
        "MONGO_INITDB_ROOT_PASSWORD": "pw",
        "QDASH_MONGO_MAX_POOL_SIZE": "7",
    }.items():
        monkeypatch.setenv(name, value)


@pytest.mark.usefixtures("native_env")
def test_initialize_and_migrations_connect_alike(monkeypatch: pytest.MonkeyPatch) -> None:
    worker_calls = _record(monkeypatch, initialize)
    monkeypatch.setattr(initialize, "_client", None)
    migration_calls = _record(monkeypatch, migration_common)

    initialize._get_client()
    migration_common._get_mongo_client()

    expected = {"host": "127.0.0.1", "port": 27018, "username": "qdash", "password": "pw"}
    assert worker_calls == [{**expected, "maxPoolSize": 7}]
    # Migrations keep the driver's default pool, as before.
    assert migration_calls == [expected]
