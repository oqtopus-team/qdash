"""Per-request timing: a ``Server-Timing`` header and a slow-request log.

``ServerTimingMiddleware`` opens a ``DbQueryStats`` for each HTTP request, and
``RequestDbTimingListener`` (registered on the API's ``MongoClient``) adds every MongoDB
command run for that request to it. Sync route handlers run in a worker thread that
inherits a copy of the request context, so the listener sees the same stats object there.
Commands run outside a request, such as the background sweepers, are not counted.
"""

import logging
import os
import threading
import time
from contextvars import ContextVar
from dataclasses import dataclass

from pymongo import monitoring
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from typing_extensions import override

logger = logging.getLogger(__name__)

SERVER_TIMING_HEADER = "Server-Timing"
SLOW_REQUEST_ENV = "QDASH_SLOW_REQUEST_MS"
DEFAULT_SLOW_REQUEST_MS = 500.0

# Connection handshake, monitoring and auth commands are driver housekeeping, not queries
# a route asked for.
IGNORED_COMMANDS = frozenset(
    {
        "hello",
        "ismaster",
        "ping",
        "buildinfo",
        "saslstart",
        "saslcontinue",
        "endsessions",
    }
)


@dataclass
class DbQueryStats:
    """MongoDB commands counted for one request."""

    count: int = 0
    duration_ms: float = 0.0


DB_QUERY_STATS_CTX_VAR: ContextVar[DbQueryStats | None] = ContextVar("db_query_stats", default=None)

# A request can fan work out to several threads that share its context.
_stats_lock = threading.Lock()


def _record(command_name: str, duration_micros: int) -> None:
    stats = DB_QUERY_STATS_CTX_VAR.get()
    if stats is None or command_name.lower() in IGNORED_COMMANDS:
        return
    with _stats_lock:
        stats.count += 1
        stats.duration_ms += duration_micros / 1000.0


class RequestDbTimingListener(monitoring.CommandListener):
    """PyMongo command listener that adds each command to the current request's stats.

    The driver reports each command's round-trip time in ``duration_micros``, so no
    start time is kept here.
    """

    @override
    def started(self, event: monitoring.CommandStartedEvent) -> None:
        return

    @override
    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        _record(event.command_name, event.duration_micros)

    @override
    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        _record(event.command_name, event.duration_micros)


def _slow_request_ms_from_env() -> float:
    raw = os.getenv(SLOW_REQUEST_ENV)
    if raw is None or raw.strip() == "":
        return DEFAULT_SLOW_REQUEST_MS
    try:
        return float(raw)
    except ValueError:
        logger.warning("Ignoring invalid %s=%r", SLOW_REQUEST_ENV, raw)
        return DEFAULT_SLOW_REQUEST_MS


class ServerTimingMiddleware:
    """Pure ASGI middleware that reports app and MongoDB time for each HTTP request.

    The ``Server-Timing`` header carries ``app`` (time until the response starts) and
    ``db`` (summed MongoDB command time, with the command count). The same values are
    logged as a warning when ``app`` exceeds ``slow_request_ms``; a value of zero or
    less turns the log off. Measuring until the response starts keeps long-lived
    streams such as SSE from being reported as slow.
    """

    def __init__(self, app: ASGIApp, slow_request_ms: float | None = None) -> None:
        self.app = app
        self.slow_request_ms = (
            _slow_request_ms_from_env() if slow_request_ms is None else slow_request_ms
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        stats = DbQueryStats()
        token = DB_QUERY_STATS_CTX_VAR.set(stats)
        start = time.perf_counter()

        async def send_with_timing(message: Message) -> None:
            if message["type"] == "http.response.start":
                total_ms = (time.perf_counter() - start) * 1000.0
                # One snapshot for the header and the log: a stream can query again later.
                with _stats_lock:
                    count, db_ms = stats.count, stats.duration_ms
                value = f'app;dur={total_ms:.1f}, db;dur={db_ms:.1f};desc="queries={count}"'
                headers = MutableHeaders(scope=message)
                existing = headers.get(SERVER_TIMING_HEADER)
                headers[SERVER_TIMING_HEADER] = (
                    f"{existing}, {value}" if existing is not None else value
                )
                # Logged now, so a slow-starting stream is reported before it ends or fails.
                self._warn_if_slow(scope, int(message["status"]), total_ms, count, db_ms)
            await send(message)

        try:
            await self.app(scope, receive, send_with_timing)
        finally:
            DB_QUERY_STATS_CTX_VAR.reset(token)

    def _warn_if_slow(
        self, scope: Scope, status_code: int, total_ms: float, db_queries: int, db_ms: float
    ) -> None:
        if not 0 < self.slow_request_ms < total_ms:
            return
        logger.warning(
            "Slow request %s %s took %.1f ms (%d db queries, %.1f ms)",
            scope["method"],
            scope["path"],
            total_ms,
            db_queries,
            db_ms,
            extra={
                "method": scope["method"],
                "path": scope["path"],
                "status_code": status_code,
                "total_ms": round(total_ms, 1),
                "db_queries": db_queries,
                "db_ms": round(db_ms, 1),
            },
        )
