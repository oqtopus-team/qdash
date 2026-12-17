"""Tests for the request ID and server timing middleware and the MongoDB timing listener."""

import logging
from datetime import timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from pymongo import monitoring

from qdash.api.middleware.request_id import HEADER_NAME, REQUEST_ID_CTX_VAR, RequestIdMiddleware
from qdash.api.middleware.timing import (
    DB_QUERY_STATS_CTX_VAR,
    SLOW_REQUEST_ENV,
    DbQueryStats,
    RequestDbTimingListener,
    ServerTimingMiddleware,
)


def _succeeded(command_name: str, duration_micros: int) -> monitoring.CommandSucceededEvent:
    return monitoring.CommandSucceededEvent(
        duration=timedelta(microseconds=duration_micros),
        reply={"ok": 1},
        command_name=command_name,
        request_id=1,
        connection_id=("localhost", 27017),
        operation_id=1,
    )


def _failed(command_name: str, duration_micros: int) -> monitoring.CommandFailedEvent:
    return monitoring.CommandFailedEvent(
        duration=timedelta(microseconds=duration_micros),
        failure={"ok": 0},
        command_name=command_name,
        request_id=1,
        connection_id=("localhost", 27017),
        operation_id=1,
    )


def _http_scope(path: str) -> dict[str, Any]:
    return {"type": "http", "method": "GET", "path": path, "headers": []}


async def _receive() -> dict[str, Any]:
    return {"type": "http.request", "body": b""}


async def _discard(message: Any) -> None:
    return None


def _slow_records(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == "qdash.api.middleware.timing"]


def _app(*, slow_request_ms: float = 0.0, simulated_db_micros: int = 0) -> FastAPI:
    """App whose routes report the IDs they saw and feed commands to the listener."""
    app = FastAPI()
    listener = RequestDbTimingListener()

    @app.get("/request-id")
    def read_request_id() -> dict[str, str]:
        return {"request_id": REQUEST_ID_CTX_VAR.get()}

    @app.get("/queries")
    def run_queries() -> dict[str, Any]:
        # Runs in a worker thread, as a real sync route's MongoDB calls do.
        listener.succeeded(_succeeded("find", simulated_db_micros))
        listener.failed(_failed("insert", simulated_db_micros))
        listener.succeeded(_succeeded("hello", 999_000))
        return {"ok": True}

    @app.get("/preset-timing")
    def preset_timing() -> JSONResponse:
        return JSONResponse({"ok": True}, headers={"Server-Timing": "cache;desc=hit"})

    app.add_middleware(ServerTimingMiddleware, slow_request_ms=slow_request_ms)
    app.add_middleware(RequestIdMiddleware)
    return app


class TestRequestIdMiddleware:
    def test_echoes_incoming_request_id(self) -> None:
        response = TestClient(_app()).get("/request-id", headers={HEADER_NAME: "abc123"})

        assert response.headers[HEADER_NAME] == "abc123"
        assert response.json() == {"request_id": "abc123"}

    def test_generates_request_id_when_missing(self) -> None:
        response = TestClient(_app()).get("/request-id")

        request_id = response.headers[HEADER_NAME]
        assert len(request_id) == 8
        assert response.json() == {"request_id": request_id}

    @pytest.mark.asyncio
    async def test_resets_context_var_after_request(self) -> None:
        async def inner(scope: Any, receive: Any, send: Any) -> None:
            assert REQUEST_ID_CTX_VAR.get() == "inner-id"
            await send({"type": "http.response.start", "status": 204, "headers": []})
            await send({"type": "http.response.body", "body": b""})

        sent: list[dict[str, Any]] = []

        async def send(message: Any) -> None:
            sent.append(message)

        async def receive() -> Any:
            return {"type": "http.request", "body": b""}

        scope = {"type": "http", "headers": [(b"x-request-id", b"inner-id")]}
        await RequestIdMiddleware(inner)(scope, receive, send)

        assert REQUEST_ID_CTX_VAR.get() == ""
        assert (b"x-request-id", b"inner-id") in sent[0]["headers"]

    @pytest.mark.asyncio
    async def test_passes_non_http_scope_through(self) -> None:
        seen: list[str] = []

        async def inner(scope: Any, receive: Any, send: Any) -> None:
            seen.append(scope["type"])

        async def noop(*_: Any) -> Any:
            return None

        await RequestIdMiddleware(inner)({"type": "lifespan"}, noop, noop)

        assert seen == ["lifespan"]


class TestServerTimingMiddleware:
    def test_reports_app_and_db_time(self) -> None:
        response = TestClient(_app(simulated_db_micros=2_500)).get("/queries")

        header = response.headers["Server-Timing"]
        assert header.startswith("app;dur=")
        assert 'db;dur=5.0;desc="queries=2"' in header
        assert DB_QUERY_STATS_CTX_VAR.get() is None

    def test_keeps_existing_server_timing_entries(self) -> None:
        response = TestClient(_app()).get("/preset-timing")

        header = response.headers["Server-Timing"]
        assert header.startswith("cache;desc=hit, app;dur=")
        assert 'db;dur=0.0;desc="queries=0"' in header

    def test_logs_slow_request(self, caplog: pytest.LogCaptureFixture) -> None:
        with caplog.at_level(logging.WARNING, logger="qdash.api.middleware.timing"):
            TestClient(_app(slow_request_ms=1e-9, simulated_db_micros=1_000)).get("/queries")

        records = [r for r in caplog.records if r.name == "qdash.api.middleware.timing"]
        assert len(records) == 1
        record: Any = records[0]
        assert record.method == "GET"
        assert record.path == "/queries"
        assert record.status_code == 200
        assert record.db_queries == 2
        assert record.db_ms == 2.0
        assert record.total_ms >= 0

    @pytest.mark.asyncio
    async def test_logs_a_slow_start_before_the_body_fails(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        warned_at_start: list[bool] = []

        async def failing_stream(scope: Any, receive: Any, send: Any) -> None:
            await send({"type": "http.response.start", "status": 200, "headers": []})
            warned_at_start.append(bool(_slow_records(caplog)))
            raise RuntimeError("stream broke")

        middleware = ServerTimingMiddleware(failing_stream, slow_request_ms=1e-9)
        with (
            caplog.at_level(logging.WARNING, logger="qdash.api.middleware.timing"),
            pytest.raises(RuntimeError, match="stream broke"),
        ):
            await middleware(_http_scope("/stream"), _receive, _discard)

        assert warned_at_start == [True]
        assert len(_slow_records(caplog)) == 1

    @pytest.mark.asyncio
    async def test_log_matches_the_header_when_a_stream_queries_after_start(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        listener = RequestDbTimingListener()
        sent: list[dict[str, Any]] = []

        async def querying_stream(scope: Any, receive: Any, send: Any) -> None:
            listener.succeeded(_succeeded("find", 1_000))
            await send({"type": "http.response.start", "status": 200, "headers": []})
            listener.succeeded(_succeeded("find", 5_000))
            await send({"type": "http.response.body", "body": b"data: x\n\n"})

        async def record(message: Any) -> None:
            sent.append(message)

        middleware = ServerTimingMiddleware(querying_stream, slow_request_ms=1e-9)
        with caplog.at_level(logging.WARNING, logger="qdash.api.middleware.timing"):
            await middleware(_http_scope("/stream"), _receive, record)

        header = dict(sent[0]["headers"])[b"server-timing"].decode()
        assert 'db;dur=1.0;desc="queries=1"' in header
        record_: Any = _slow_records(caplog)[0]
        assert (record_.db_queries, record_.db_ms) == (1, 1.0)

    def test_does_not_log_when_disabled(self, caplog: pytest.LogCaptureFixture) -> None:
        with caplog.at_level(logging.WARNING, logger="qdash.api.middleware.timing"):
            TestClient(_app(slow_request_ms=0)).get("/queries")

        assert not [r for r in caplog.records if r.name == "qdash.api.middleware.timing"]

    @pytest.mark.parametrize(
        ("raw", "expected"), [(None, 500.0), ("250", 250.0), ("0", 0.0), ("bad", 500.0)]
    )
    def test_reads_threshold_from_env(
        self, monkeypatch: pytest.MonkeyPatch, raw: str | None, expected: float
    ) -> None:
        if raw is None:
            monkeypatch.delenv(SLOW_REQUEST_ENV, raising=False)
        else:
            monkeypatch.setenv(SLOW_REQUEST_ENV, raw)

        assert ServerTimingMiddleware(FastAPI()).slow_request_ms == expected


class TestRequestDbTimingListener:
    def test_counts_commands_and_ignores_handshake(self) -> None:
        listener = RequestDbTimingListener()
        stats = DbQueryStats()
        token = DB_QUERY_STATS_CTX_VAR.set(stats)
        try:
            listener.succeeded(_succeeded("find", 1_500))
            listener.failed(_failed("aggregate", 500))
            for name in ("hello", "isMaster", "ping", "buildInfo", "saslStart", "endSessions"):
                listener.succeeded(_succeeded(name, 10_000))
        finally:
            DB_QUERY_STATS_CTX_VAR.reset(token)

        assert stats == DbQueryStats(count=2, duration_ms=2.0)

    def test_ignores_commands_outside_a_request(self) -> None:
        RequestDbTimingListener().succeeded(_succeeded("find", 1_000))

        assert DB_QUERY_STATS_CTX_VAR.get() is None
