"""The API session connects through ``qdash.dbmodel.mongo_connection``."""

from __future__ import annotations

from typing import Any

import pytest

from qdash.api.db import session


@pytest.fixture
def client_calls(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def fake_client(host: str, **kwargs: Any) -> dict[str, str]:
        calls.append({"host": host, **kwargs})
        return {"lab": "database"}

    monkeypatch.setattr(session, "MongoClient", fake_client)
    monkeypatch.setattr(session, "_client", None)
    monkeypatch.setattr(session, "_database", None)
    return calls


def test_api_client_reads_the_shared_resolver(
    monkeypatch: pytest.MonkeyPatch, client_calls: list[dict[str, Any]]
) -> None:
    monkeypatch.setenv("MONGO_HOST", "127.0.0.1")
    monkeypatch.setenv("MONGO_PORT", "27018")
    monkeypatch.setenv("MONGO_DB_NAME", "lab")
    monkeypatch.setenv("MONGO_INITDB_ROOT_USERNAME", "qdash")
    monkeypatch.setenv("MONGO_INITDB_ROOT_PASSWORD", "pw")
    # A worker setting: the API keeps its own pool of 100 and never fails on it.
    monkeypatch.setenv("QDASH_MONGO_MAX_POOL_SIZE", "invalid")

    assert session.get_database() == "database"

    (call,) = client_calls
    assert (call["host"], call["port"], call["username"], call["password"]) == (
        "127.0.0.1",
        27018,
        "qdash",
        "pw",
    )
    assert call["maxPoolSize"] == 100


def test_api_client_defaults_to_the_compose_service(
    monkeypatch: pytest.MonkeyPatch, client_calls: list[dict[str, Any]]
) -> None:
    monkeypatch.delenv("MONGO_HOST", raising=False)
    monkeypatch.setenv("MONGO_PORT", "27999")
    session.get_mongo_client()
    assert (client_calls[0]["host"], client_calls[0]["port"]) == ("mongo", 27017)
