"""The application Granian serves: trusted peers, forwarded headers, and the wrapped API."""

from __future__ import annotations

import asyncio
import subprocess
import sys
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any

import pytest

from qdash.runtime.granian_app import create_granian_app, parse_forwarded_allow_ips
from qdash.runtime.server import ServerOptionsError

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from fastapi import FastAPI
    from starlette.types import Message, Receive, Scope, Send


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, "127.0.0.1"),
        ("", []),
        ("  ", []),
        ("*", "*"),
        (" * ", "*"),
        ("192.0.2.1", ["192.0.2.1"]),
        ("::1", ["::1"]),
        ("10.0.0.0/8, 2001:db8::/32 ,192.0.2.1", ["10.0.0.0/8", "2001:db8::/32", "192.0.2.1"]),
    ],
)
def test_parse_forwarded_allow_ips(value: str | None, expected: list[str] | str) -> None:
    assert parse_forwarded_allow_ips(value) == expected


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("proxy.internal", "'proxy.internal' is neither"),
        ("localhost", "'localhost' is neither"),
        ("192.0.2.256", "is neither"),
        ("10.0.0.0/33", "is neither"),
        ("10.0.0.1/8", "has host bits set"),
        ("[::1]", "is neither"),
        ("[::1", "is neither"),
        ("127.0.0.1]", "is neither"),
        ("::1%lo0", "scope is not supported"),
        ("::1%bad zone", "scope is not supported"),
        ("fe80::%en0/64", "scope is not supported"),
        ("127.0.0.1:80", "is neither"),
        ("192.0.2.1,", "'' is neither"),
        (",", "'' is neither"),
        ("192.0.2.1,,::1", "'' is neither"),
        ("*,192.0.2.1", "cannot combine"),
        ("192.0.2.1, *", "cannot combine"),
        ("*,*", "cannot combine"),
    ],
)
def test_invalid_forwarded_allow_ips(value: str, message: str) -> None:
    with pytest.raises(ServerOptionsError, match="FORWARDED_ALLOW_IPS") as error:
        parse_forwarded_allow_ips(value)
    assert message in str(error.value)


class RecordingApp:
    """Stands in for the API and keeps every scope it is called with."""

    def __init__(self) -> None:
        self.root_path = "/api"
        self.scopes: list[Scope] = []

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        self.scopes.append(scope)


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> RecordingApp:
    pytest.importorskip("granian")
    app = RecordingApp()
    monkeypatch.setattr("qdash.api.app.create_app", lambda: app)
    monkeypatch.delenv("FORWARDED_ALLOW_IPS", raising=False)
    return app


async def _receive() -> Message:
    return {"type": "http.request", "body": b"", "more_body": False}


async def _send(message: Message) -> None:
    pytest.fail(f"unexpected {message}")


def _served_scope(api: RecordingApp, peer: str, headers: dict[str, str]) -> Scope:
    """The scope the API gets for a plain HTTP request from ``peer``."""
    scope: dict[str, Any] = {
        "type": "http",
        "scheme": "http",
        "client": (peer, 40000),
        "headers": [(name.lower().encode(), value.encode()) for name, value in headers.items()],
    }

    async def call() -> None:
        await create_granian_app()(scope, _receive, _send)

    asyncio.run(call())
    return api.scopes[-1]


FORWARDED = {"X-Forwarded-For": "203.0.113.7", "X-Forwarded-Proto": "https"}


@pytest.mark.parametrize(
    ("allowed", "peer"),
    [
        (None, "127.0.0.1"),
        ("192.0.2.1", "192.0.2.1"),
        ("10.0.0.0/8", "10.20.30.40"),
        ("::1", "::1"),
        ("2001:db8::/32", "2001:db8:1::5"),
        ("192.0.2.1, 2001:db8::/32", "2001:db8::5"),
        ("*", "198.51.100.9"),
    ],
)
def test_a_trusted_peer_sets_the_client_and_scheme(
    api: RecordingApp, monkeypatch: pytest.MonkeyPatch, allowed: str | None, peer: str
) -> None:
    if allowed is not None:
        monkeypatch.setenv("FORWARDED_ALLOW_IPS", allowed)
    scope = _served_scope(api, peer, FORWARDED)
    assert scope["scheme"] == "https"
    assert scope["client"][0] == "203.0.113.7"


@pytest.mark.parametrize(
    ("allowed", "peer"),
    [
        (None, "192.0.2.1"),
        (None, "::1"),
        # Set to nothing, unlike unset, trusts no peer, as with uvicorn.
        ("", "127.0.0.1"),
        ("  ", "127.0.0.1"),
        ("192.0.2.1", "127.0.0.1"),
        ("10.0.0.0/8", "11.0.0.1"),
        ("2001:db8::/32", "2001:db9::1"),
    ],
)
def test_an_untrusted_peer_cannot_spoof_the_client_or_scheme(
    api: RecordingApp, monkeypatch: pytest.MonkeyPatch, allowed: str | None, peer: str
) -> None:
    if allowed is not None:
        monkeypatch.setenv("FORWARDED_ALLOW_IPS", allowed)
    scope = _served_scope(api, peer, FORWARDED)
    assert scope["scheme"] == "http"
    assert scope["client"] == (peer, 40000)


def test_a_client_cannot_prepend_an_address_to_the_proxys(api: RecordingApp) -> None:
    """The nearest untrusted address is the client; what it claims before that is not."""
    headers = {**FORWARDED, "X-Forwarded-For": "198.51.100.1, 203.0.113.7"}
    assert _served_scope(api, "127.0.0.1", headers)["client"][0] == "203.0.113.7"


def test_the_scheme_needs_a_forwarded_client(api: RecordingApp) -> None:
    """Granian 2.8.10 ignores X-Forwarded-Proto alone, unlike uvicorn; Caddy sends both."""
    scope = _served_scope(api, "127.0.0.1", {"X-Forwarded-Proto": "https"})
    assert scope["scheme"] == "http"


def test_an_invalid_variable_stops_the_worker(
    api: RecordingApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FORWARDED_ALLOW_IPS", "proxy.internal")
    with pytest.raises(ServerOptionsError, match=r"'proxy\.internal' is neither"):
        create_granian_app()


def test_lifespan_events_reach_the_api_unchanged(api: RecordingApp) -> None:
    scope: dict[str, Any] = {"type": "lifespan", "state": {}}

    async def call() -> None:
        await create_granian_app()(scope, _receive, _send)

    asyncio.run(call())
    assert api.scopes == [scope]
    assert api.scopes[0] is scope


def test_the_api_keeps_its_root_path_and_lifespan(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real API, with only its database startup replaced, starts and stops through it."""
    pytest.importorskip("granian")
    from qdash.api.app import factory

    seen: list[str] = []

    @asynccontextmanager
    async def database(app: FastAPI) -> AsyncGenerator[None, None]:
        seen.append(f"start {app.root_path}")
        yield
        seen.append("stop")

    monkeypatch.setattr(factory, "lifespan", database)
    monkeypatch.setattr(factory, "shutdown_event_bus", lambda: seen.append("event bus closed"))
    monkeypatch.delenv("FORWARDED_ALLOW_IPS", raising=False)
    events = iter(["lifespan.startup", "lifespan.shutdown"])

    async def receive() -> Message:
        return {"type": next(events)}

    async def send(message: Message) -> None:
        seen.append(message["type"])

    async def call() -> None:
        await create_granian_app()({"type": "lifespan", "state": {}}, receive, send)

    asyncio.run(call())
    assert seen == [
        "start /api", "lifespan.startup.complete", "stop", "event bus closed",
        "lifespan.shutdown.complete",
    ]  # fmt: skip


def test_granian_is_imported_only_by_its_factory() -> None:
    """uvicorn and gunicorn start in an environment without the extra."""
    code = (
        "import sys; sys.modules['granian'] = None\n"
        "import qdash.runtime.server, qdash.runtime.granian_app, qdash.cli.server\n"
        "import qdash.api.main\n"
    )
    result = subprocess.run(  # noqa: S603 - this interpreter, fixed code
        [sys.executable, "-c", code], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
