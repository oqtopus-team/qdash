"""Serve the built web UI and the QDash API from one origin, for ``qdash server start``.

The Docker Compose stack and a managed ``qdash server start`` put Caddy in front of the API
(``config/caddy/``). ``--no-proxy`` and ``--external`` run none, so this ASGI application takes
its place when a built UI is available. It routes requests the way ``Caddyfile`` and ``Caddyfile.common`` do:

- ``/api`` and ``/api/*`` go to the QDash API unchanged. The API keeps the ``/api`` prefix
  and its ``root_path`` removes it for routing, exactly as behind Caddy, so redirects, SSE
  streams, and API 404 responses are the API's own. The ASGI lifespan is the API's too.
- ``/runtime-config.js`` is generated from the environment like ``config/caddy/entrypoint.sh``
  writes it, in memory: nothing is written to the UI or package directory.
- ``/assets/*`` are content-hashed build files, cached for good; a missing one is a 404.
- ``/prefect`` and ``/mcp`` answer 503: the Prefect UI and the Agent Runtime's remote MCP
  endpoint are other services, which only a proxy reaches.
- Any other path is a file of the build, or a page of the app: ``index.html``, never cached.

The API application ``qdash.api.main:app`` that gunicorn and Caddy run is not changed.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import TYPE_CHECKING

from starlette.responses import FileResponse, JSONResponse, PlainTextResponse, Response

if TYPE_CHECKING:
    from collections.abc import Mapping

    from starlette.types import ASGIApp, Receive, Scope, Send

WEB_DIR: Path = Path(__file__).resolve().parents[1] / "web"
"""The built UI bundled in the installed ``qdash`` wheel (``hatch_build.py``)."""

UI_DIR_ENV = "QDASH_UI_DIR"
"""The UI directory ``qdash server start`` hands to each server process it starts."""

API_PREFIX = "/api"
RUNTIME_CONFIG_PATH = "/runtime-config.js"
ASSETS_PREFIX = "/assets/"
INDEX_FILE = "index.html"

IMMUTABLE_CACHE = "public, max-age=31536000, immutable"
NO_STORE = "no-store"

UNAVAILABLE_SERVICES = {
    "/prefect": "The Prefect UI is not available from `qdash server start` without its proxy; "
    "open the Prefect server's own address instead.",
    "/mcp": "The remote MCP endpoint is not available from `qdash server start`; it is served "
    "by the Agent Runtime behind the Docker Compose proxy.",
}
"""Paths Caddy sends to other services, with the reason each one is missing."""

PAGE_REDIRECTS = {
    "/files": ("/config", 308),
    "/task-knowledge": ("/knowledge", 308),
    "/provenance": ("/analysis", 308),
    "/execution/durations": ("/execution", 308),
    "/knowledge/files": ("/knowledge", 307),
}
"""The renamed pages ``Caddyfile.common`` redirects, for bookmarks and old links."""

_TASK_KNOWLEDGE_TOPIC = re.compile(r"^/task-knowledge/([A-Za-z0-9._~-]+)$")


class UIDirectoryError(ValueError):
    """The UI directory holds no built UI (no ``index.html``)."""


def contained_file(ui_dir: Path, relative: str) -> Path | None:
    """The file ``relative`` names inside ``ui_dir``, resolved, or None.

    None also when the path, through a symbolic link or a parent segment, resolves outside
    ``ui_dir``: nothing outside the UI directory is ever served.
    """
    root = ui_dir.resolve()
    candidate = (root / relative).resolve()
    if not candidate.is_relative_to(root) or not candidate.is_file():
        return None
    return candidate


def has_built_ui(ui_dir: Path) -> bool:
    """Whether ``ui_dir`` holds a built UI: an ``index.html`` file inside the directory."""
    return contained_file(ui_dir, INDEX_FILE) is not None


def runtime_config_script(environ: Mapping[str, str] | None = None) -> str:
    """The ``runtime-config.js`` body, from the variables ``entrypoint.sh`` reads.

    ``apiUrl`` is always ``/api``: this server is the API's origin. Each value is a JSON
    string literal, so no value can close the string or the statement.
    """
    env = os.environ if environ is None else environ
    config = {
        "env": env.get("ENV", ""),
        "defaultTheme": env.get("DEFAULT_THEME") or env.get("NEXT_PUBLIC_DEFAULT_THEME") or "light",
        "apiUrl": API_PREFIX,
        "timezone": env.get("TIMEZONE", ""),
    }
    return f"window.__QDASH_CONFIG__ = {json.dumps(config, separators=(',', ':'))};\n"


def _under(path: str, prefix: str) -> bool:
    return path == prefix or path.startswith(prefix + "/")


def _redirect_target(path: str) -> tuple[str, int] | None:
    if path in PAGE_REDIRECTS:
        return PAGE_REDIRECTS[path]
    match = _TASK_KNOWLEDGE_TOPIC.match(path)
    return (f"/knowledge/{match.group(1)}", 308) if match else None


class WebApp:
    """The ASGI application of a same-origin QDash server; see the module docstring."""

    def __init__(
        self, api_app: ASGIApp, ui_dir: Path, *, environ: Mapping[str, str] | None = None
    ) -> None:
        resolved = ui_dir.expanduser().resolve()
        if not has_built_ui(resolved):
            msg = (
                f"{resolved} holds no built QDash UI ({INDEX_FILE} is missing or "
                "resolves outside the directory)"
            )
            raise UIDirectoryError(msg)
        self.api_app = api_app
        self.ui_dir = resolved
        self.runtime_config = runtime_config_script(environ)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Route one ASGI connection."""
        if scope["type"] == "lifespan" or _under(scope["path"], API_PREFIX):
            await self.api_app(scope, receive, send)
            return
        if scope["type"] != "http":
            # Only the API accepts websockets; closing before accepting rejects the handshake.
            await send({"type": "websocket.close", "code": 1008})
            return
        response = self.respond(scope["method"], scope["path"], scope.get("query_string", b""))
        await response(scope, receive, send)

    def respond(self, method: str, path: str, query_string: bytes = b"") -> Response:
        """The response to a request for ``path`` outside ``/api``."""
        for prefix, reason in UNAVAILABLE_SERVICES.items():
            if _under(path, prefix):
                return JSONResponse(
                    {"detail": reason}, status_code=503, headers={"Cache-Control": NO_STORE}
                )
        if method not in {"GET", "HEAD"}:
            return PlainTextResponse(
                "Method Not Allowed", status_code=405, headers={"Allow": "GET, HEAD"}
            )
        redirect = _redirect_target(path)
        if redirect is not None:
            target, status = redirect
            query = query_string.decode("latin-1")
            location = f"{target}?{query}" if query else target
            return Response(status_code=status, headers={"Location": location})
        if path == RUNTIME_CONFIG_PATH:
            return Response(
                self.runtime_config,
                media_type="application/javascript; charset=utf-8",
                headers={"Cache-Control": NO_STORE},
            )
        file = self._static_file(path)
        if file is None and (path.startswith(ASSETS_PREFIX) or not self._safe(path)):
            return PlainTextResponse("Not Found", status_code=404)
        index = contained_file(self.ui_dir, INDEX_FILE)
        if file is None or file == index:
            if index is None:
                # index.html was removed or now points outside the UI directory.
                return PlainTextResponse("Not Found", status_code=404)
            return FileResponse(index, headers={"Cache-Control": NO_STORE})
        if path.startswith(ASSETS_PREFIX):
            return FileResponse(file, headers={"Cache-Control": IMMUTABLE_CACHE})
        return FileResponse(file)

    @staticmethod
    def _safe(path: str) -> bool:
        """Whether ``path`` (already percent-decoded) has no parent or NUL segment."""
        return "\x00" not in path and ".." not in path.replace("\\", "/").split("/")

    def _static_file(self, path: str) -> Path | None:
        """The file of the build at ``path``, or None; never a file outside the UI directory."""
        if not self._safe(path):
            return None
        relative = path.lstrip("/")
        return contained_file(self.ui_dir, relative) if relative else None


def create_web_app(ui_dir: Path, api_app: ASGIApp | None = None) -> WebApp:
    """The same-origin application: the built UI in ``ui_dir`` and the QDash API.

    ``api_app`` defaults to a new ``qdash.api.app.create_app()``. Raise
    :class:`UIDirectoryError` when ``ui_dir`` has no ``index.html``.
    """
    if api_app is None:
        from qdash.api.app import create_app

        api_app = create_app()
    return WebApp(api_app, ui_dir)


def create_web_app_from_environment() -> WebApp:
    """The uvicorn factory ``qdash server start`` runs: the UI of ``QDASH_UI_DIR``.

    Without the variable, the UI bundled in the installed package is served.
    """
    configured = os.environ.get(UI_DIR_ENV, "").strip()
    return create_web_app(Path(configured) if configured else WEB_DIR)
