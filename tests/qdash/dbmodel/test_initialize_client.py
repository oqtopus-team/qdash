"""MongoDB client options read from the environment by ``qdash.dbmodel.initialize``."""

from __future__ import annotations

from typing import Any

import pytest

from qdash.dbmodel import initialize

ENV = initialize.MONGO_MAX_POOL_SIZE_ENV


@pytest.fixture
def client_calls(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Record the keyword arguments of each MongoClient built, without connecting."""
    calls: list[dict[str, Any]] = []

    def fake_client(host: str, **kwargs: Any) -> object:
        calls.append({"host": host, **kwargs})
        return object()

    monkeypatch.setattr(initialize, "MongoClient", fake_client)
    monkeypatch.setattr(initialize, "_client", None)
    monkeypatch.setenv("MONGO_HOST", "mongo")
    return calls


@pytest.mark.parametrize("value", [None, "", "  "])
def test_unset_pool_size_keeps_pymongo_default(
    monkeypatch: pytest.MonkeyPatch, client_calls: list[dict[str, Any]], value: str | None
) -> None:
    if value is None:
        monkeypatch.delenv(ENV, raising=False)
    else:
        monkeypatch.setenv(ENV, value)

    initialize._get_client()

    assert len(client_calls) == 1
    assert "maxPoolSize" not in client_calls[0]


@pytest.mark.parametrize(("value", "expected"), [("1", 1), (" 10 ", 10), ("64", 64)])
def test_pool_size_is_passed_to_the_client(
    monkeypatch: pytest.MonkeyPatch,
    client_calls: list[dict[str, Any]],
    value: str,
    expected: int,
) -> None:
    monkeypatch.setenv(ENV, value)

    initialize._get_client()

    assert client_calls[0]["maxPoolSize"] == expected
    assert client_calls[0]["port"] == 27017


@pytest.mark.parametrize("value", ["0", "-1", "ten", "2.5", "1e2", "٣"])
def test_invalid_pool_size_fails_before_connecting(
    monkeypatch: pytest.MonkeyPatch, client_calls: list[dict[str, Any]], value: str
) -> None:
    monkeypatch.setenv(ENV, value)

    with pytest.raises(ValueError, match=ENV) as excinfo:
        initialize._get_client()

    assert repr(value) in str(excinfo.value)
    assert client_calls == []
