"""Request ID middleware for correlating log entries across a single request."""

import logging
import uuid
from contextvars import ContextVar

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from typing_extensions import override

REQUEST_ID_CTX_VAR: ContextVar[str] = ContextVar("request_id", default="")

HEADER_NAME = "X-Request-ID"


class RequestIdFilter(logging.Filter):
    """Logging filter that injects the current request_id into every log record."""

    @override
    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = REQUEST_ID_CTX_VAR.get("")  # dynamic attr on LogRecord
        return True


class RequestIdMiddleware:
    """ASGI middleware that assigns a request ID to each incoming request.

    - Uses the ``X-Request-ID`` header if present, otherwise generates a short UUID.
    - Stores the ID in a ``ContextVar`` so that ``RequestIdFilter`` can read it.
    - Echoes the ID back in the ``X-Request-ID`` response header.

    A pure ASGI middleware rather than ``BaseHTTPMiddleware``, so streamed and SSE
    responses pass through without being wrapped in an extra task and stream.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = Headers(scope=scope).get(HEADER_NAME) or uuid.uuid4().hex[:8]
        token = REQUEST_ID_CTX_VAR.set(request_id)

        async def send_with_request_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)[HEADER_NAME] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        finally:
            REQUEST_ID_CTX_VAR.reset(token)
