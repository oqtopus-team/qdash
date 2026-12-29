"""Run the Caddyfiles of config/caddy/ against local upstreams.

Most tests run Caddyfile.dev, whose UI is a proxy, so a mock UI server sees what reaches
it; the routes they check come from Caddyfile.common, which the production Caddyfile
imports too. Mock UI, API and Prefect servers check routing and the Prefect access gate.
The QDash API, served by the gunicorn command of the API image, checks the redirects
browsers get. The production Caddyfile serves a stand-in build of the UI from a local
directory. These tests need a Caddy executable (``CADDY_BIN`` or ``caddy`` on ``PATH``)
and skip without one. The Caddyfiles run unchanged, as in the image and in
``qdash server start``: environment variables point them at local ports and directories.
"""

import base64
import hashlib
import http.client
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Generator, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from typing_extensions import override

from qdash.api.lib.prefect_access import is_prefect_read_request
from qdash.api.services.flow.execution import _flow_run_url
from qdash.cli import main as cli
from qdash.cli import server as cli_server
from qdash.runtime import port_lock
from qdash.runtime.instance import InstanceLayout
from qdash.runtime.local.caddy import ProxyPlan, caddy_env, caddy_service, write_runtime_config
from qdash.runtime.local.plan import http_ready
from qdash.runtime.port_lock import PortLock, PortReservedError
from qdash.runtime.server import gunicorn_argv
from qdash.runtime.supervisor import ServiceSpec, StartupError

# Module-scoped fixtures are built once per worker, so pytest-xdist's loadgroup keeps
# this module's tests on one worker.
pytestmark = pytest.mark.xdist_group("caddy_proxy")

REPO_ROOT = Path(__file__).resolve().parents[2]
CADDY_DIR = REPO_ROOT / "config/caddy"
DEV_CADDYFILE = CADDY_DIR / "Caddyfile.dev"
SPA_CADDYFILE = CADDY_DIR / "Caddyfile"
# The tunnel's public URL in .env; requests to its host come from browsers using HTTPS.
PUBLIC_HTTPS_URL = "https://qdash.example.com"
DEPLOYMENT_ID = "123e4567-e89b-12d3-a456-426614174000"
CHAT_STREAM = "/api/agent/chat/stream"
CREATE_RUN = f"/prefect/api/deployments/{DEPLOYMENT_ID}/create_flow_run"


class Seen:
    """Requests one mock upstream received."""

    def __init__(self, service: str) -> None:
        self.service = service
        self.requests: list[dict[str, Any]] = []
        self.lock = threading.Lock()
        # The chat stream holds its connection open until the test sets this.
        self.release_stream = threading.Event()
        # Set when the chat stream can no longer write: the client went away.
        self.stream_cancelled = threading.Event()
        # The write error that ended the chat stream, to tell an early cancel from a late one.
        self.stream_error: OSError | None = None

    def paths(self) -> list[str]:
        """Return the received request paths."""
        with self.lock:
            return [request["path"] for request in self.requests]


class MockServer(ThreadingHTTPServer):
    """Ignore the connection resets of closed websocket handshakes."""

    seen: Seen

    @override
    def handle_error(self, request: Any, client_address: Any) -> None:
        """Report only unexpected errors."""
        if not isinstance(sys.exc_info()[1], ConnectionError):
            super().handle_error(request, client_address)


class MockHandler(BaseHTTPRequestHandler):
    """Answer as the QDash UI, the QDash API (with its Prefect access check) or Prefect."""

    protocol_version = "HTTP/1.1"

    @override
    def log_message(self, format: str, *args: Any) -> None:
        """Keep mock output out of pytest logs."""

    def do_GET(self) -> None:
        """Handle GET."""
        self.respond()

    def do_HEAD(self) -> None:
        """Handle HEAD."""
        self.respond(send_body=False)

    def do_POST(self) -> None:
        """Handle POST."""
        self.respond()

    def respond(self, *, send_body: bool = True) -> None:
        """Record the request and answer for the configured service."""
        assert isinstance(self.server, MockServer)
        seen = self.server.seen
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length).decode() if length else ""
        with seen.lock:
            seen.requests.append({"path": self.path, "headers": dict(self.headers), "body": body})

        # Like FastAPI, route on the path alone: Caddy's rewrite keeps the query string.
        if seen.service == "api" and self.path.partition("?")[0] == "/auth/prefect-access":
            self.send_json(self.access_status(), {}, send_body=send_body)
            return

        if seen.service == "api" and self.path == CHAT_STREAM:
            self.stream_events(seen)
            return

        # Prefect's event streams, and the Vite dev server's HMR socket.
        if (
            seen.service in {"prefect", "ui"}
            and self.headers.get("Upgrade", "").lower() == "websocket"
        ):
            key = self.headers["Sec-WebSocket-Key"] + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
            accept = base64.b64encode(hashlib.sha1(key.encode(), usedforsecurity=False).digest())
            self.send_response(101)
            self.send_header("Upgrade", "websocket")
            self.send_header("Connection", "Upgrade")
            self.send_header("Sec-WebSocket-Accept", accept.decode())
            self.end_headers()
            self.close_connection = True
            return

        self.send_json(
            200,
            {
                "service": seen.service,
                "path": self.path,
                "body": body,
                "proto": self.headers.get("X-Forwarded-Proto"),
            },
            send_body=send_body,
        )

    def stream_events(self, seen: Seen) -> None:
        """Answer like the Agent chat stream: SSE events while the connection lasts."""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache, no-transform")
        # Chunked, as uvicorn sends a StreamingResponse, so Caddy sees each event's end
        # instead of an EOF-delimited body.
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        self.close_connection = True
        try:
            self.write_chunk(b"event: status\ndata: first\n\n")
            seen.release_stream.wait(timeout=30)
            # Keep writing, as the API's pings do, until the client is gone.
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                self.write_chunk(b": ping\n\n")
                time.sleep(0.05)
        except OSError as exc:
            seen.stream_error = exc
            seen.stream_cancelled.set()

    def write_chunk(self, payload: bytes) -> None:
        """Write and flush one HTTP/1.1 chunk."""
        self.wfile.write(f"{len(payload):x}\r\n".encode() + payload + b"\r\n")
        self.wfile.flush()

    def access_status(self) -> int:
        """Mimic GET /auth/prefect-access for the fixed test tokens."""
        if self.headers.get("Upgrade", "") or self.headers.get("Content-Length", ""):
            return 400  # The check must be a plain, bodiless request.
        authorization = self.headers.get("Authorization", "")
        allowed = is_prefect_read_request(
            self.headers.get("X-Forwarded-Method", ""),
            self.headers.get("X-Forwarded-Uri", ""),
            self.headers.get("X-Forwarded-Upgrade", ""),
        )
        statuses = {
            "Bearer admin": 204,
            "Bearer viewer": 204 if allowed else 403,
            "Bearer disabled": 403,
            "Bearer failure": 503,
        }
        return statuses.get(authorization, 401)

    def send_json(self, status: int, payload: dict[str, Any], *, send_body: bool) -> None:
        """Write a JSON response with a fixed length."""
        data = json.dumps(payload).encode() if status != 204 else b""
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if send_body:
            self.wfile.write(data)


def caddy_environment(
    port: int, upstreams: dict[str, int], *, static_root: Path | None = None
) -> dict[str, str]:
    """Return the variables that point a Caddyfile at local ports and directories.

    The container sets only the API and UI upstreams; the rest replaces the image's defaults,
    which ``test_caddyfile_defaults_are_those_of_the_image`` checks.
    """
    env = {
        "QDASH_LISTEN_ADDR": f":{port}",
        "QDASH_LISTEN_HOST": "127.0.0.1",
        "QDASH_API_UPSTREAM": f"127.0.0.1:{upstreams['api']}",
        "QDASH_UI_UPSTREAM": f"127.0.0.1:{upstreams['ui']}",
        "QDASH_PREFECT_UPSTREAM": f"127.0.0.1:{upstreams['prefect']}",
    }
    if static_root is not None:
        # As entrypoint.sh, which writes runtime-config.js beside the UI.
        env |= {
            "QDASH_STATIC_ROOT": str(static_root),
            "QDASH_RUNTIME_CONFIG_DIR": str(static_root),
        }
    return env


def caddy_executable() -> str:
    """Return the Caddy executable, or skip the test without one."""
    caddy = os.environ.get("CADDY_BIN") or shutil.which("caddy")
    if caddy is None:
        pytest.skip("Set CADDY_BIN or put caddy on PATH to run the proxy tests")
    return caddy


def free_port() -> int:
    """Return a currently unused local port."""
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        return cast("int", reservation.getsockname()[1])


def wait_until_listening(process: subprocess.Popen[bytes], port: int, log: Path) -> None:
    """Wait until the process accepts connections on the port."""
    deadline = time.monotonic() + 60
    while True:
        if process.poll() is not None:
            pytest.fail(f"{process.args!r} exited:\n{log.read_text()}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.1):
                return
        except OSError:
            if time.monotonic() > deadline:
                pytest.fail(f"{process.args!r} did not listen:\n{log.read_text()}")
            time.sleep(0.05)


@contextmanager
def running(
    command: list[str], port: int, log: Path, env: dict[str, str]
) -> Generator[None, None, None]:
    """Run a server process until the block exits."""
    with log.open("wb") as output:
        process = subprocess.Popen(  # noqa: S603
            command, env={**os.environ, **env}, stdout=output, stderr=subprocess.STDOUT
        )
        try:
            wait_until_listening(process, port, log)
            yield
        finally:
            process.terminate()
            process.wait(timeout=10)


@contextmanager
def caddy_proxy(
    tmp_path: Path,
    upstreams: dict[str, int],
    client_url: str,
    *,
    caddyfile: Path = DEV_CADDYFILE,
    static_root: Path | None = None,
    extra_env: dict[str, str] | None = None,
) -> Generator[int, None, None]:
    """Run Caddy with a repository Caddyfile in front of local upstreams."""
    caddy = caddy_executable()
    port = free_port()
    env = {
        **caddy_environment(port, upstreams, static_root=static_root),
        "CLIENT_URL": client_url,
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "XDG_DATA_HOME": str(tmp_path / "data"),
        **(extra_env or {}),
    }
    command = [caddy, "run", "--config", str(caddyfile), "--adapter", "caddyfile"]
    with running(command, port, tmp_path / "caddy.log", env):
        yield port


@pytest.fixture(scope="module")
def caddy(tmp_path_factory: pytest.TempPathFactory) -> Iterator[dict[str, Any]]:
    """Start Caddy in front of the mock upstreams, with an https:// CLIENT_URL."""
    caddy_executable()
    servers: dict[str, MockServer] = {}
    for service in ("api", "prefect", "ui"):
        server = MockServer(("127.0.0.1", 0), MockHandler)
        server.daemon_threads = True
        server.seen = Seen(service)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers[service] = server
    upstreams = {name: server.server_port for name, server in servers.items()}
    try:
        with caddy_proxy(tmp_path_factory.mktemp("caddy"), upstreams, PUBLIC_HTTPS_URL) as port:
            yield {"port": port, "seen": {name: s.seen for name, s in servers.items()}}
    finally:
        for server in servers.values():
            server.shutdown()
            server.server_close()


def compose_environment(service: dict[str, Any]) -> dict[str, str]:
    """Return a Compose service's environment, written as a mapping or as KEY=VALUE items."""
    environment = service.get("environment") or {}
    if isinstance(environment, dict):
        return {key: "" if value is None else str(value) for key, value in environment.items()}
    return dict(item.split("=", 1) if "=" in item else (item, "") for item in environment)


def compose_defaults(argument: str) -> str:
    """Resolve ``${NAME:-default}`` to its default, as Compose does when NAME is unset."""
    return re.sub(r"\$\{\w+:-([^}]*)\}", r"\1", argument)


API_SERVER_ENVS = ("API_PORT", "API_WORKERS", "API_LOG_LEVEL")


def image_api_command() -> list[str]:
    """The ``CMD`` of the Dockerfile's ``api`` stage, which compose.yaml does not replace."""
    text = (REPO_ROOT / "Dockerfile").read_text()
    stage = re.search(r"^FROM \S+ AS api$(.*?)(?=^FROM )", text, flags=re.MULTILINE | re.DOTALL)
    assert stage is not None
    (command,) = re.findall(r"^CMD (\[.*\])$", stage.group(1), flags=re.MULTILINE)
    return [str(argument) for argument in json.loads(command)]


def api_server_argv(environ: dict[str, str]) -> list[str]:
    """The gunicorn command the API image execs with only these API server variables set."""
    program, *arguments = image_api_command()
    assert program == "qdash"
    options = cli_server._server_options(cli._parser().parse_args(arguments))
    with pytest.MonkeyPatch.context() as patch:
        for name in API_SERVER_ENVS:
            patch.delenv(name, raising=False)
        for name, value in environ.items():
            patch.setenv(name, value)
        return gunicorn_argv(options)


def compose_server_argv() -> list[str]:
    """The gunicorn command compose.yaml's api service execs, with unset variables at defaults."""
    compose = yaml.safe_load((REPO_ROOT / "compose.yaml").read_text())
    settings = compose_environment(compose["services"]["api"])
    return api_server_argv({name: compose_defaults(settings[name]) for name in API_SERVER_ENVS})


def compose_api_command(module: str, port: int) -> list[str]:
    """That gunicorn command, without the migrations, for a local app module and port."""
    command = compose_server_argv()
    assert command[:2] == ["gunicorn", "qdash.api.main:app"], command
    command[command.index("--workers") + 1] = "1"
    command[command.index("--bind") + 1] = f"127.0.0.1:{port}"
    return [sys.executable, "-m", "gunicorn", module, *command[2:]]


def test_compose_api_command_runs_one_local_gunicorn_worker() -> None:
    command = compose_api_command("caddy_test_api:app", 8123)

    assert command[:4] == [sys.executable, "-m", "gunicorn", "caddy_test_api:app"]
    assert "--reload" not in command
    assert command[command.index("--workers") + 1] == "1"
    assert command[command.index("--bind") + 1] == "127.0.0.1:8123"
    assert "--forwarded-allow-ips=*" in command


def test_compose_api_server_runs_without_reload_at_info_level() -> None:
    """The deployed API neither watches files nor logs at debug unless configured to."""
    compose = yaml.safe_load((REPO_ROOT / "compose.yaml").read_text())
    api = compose["services"]["api"]
    settings = compose_environment(api)
    command = compose_server_argv()

    assert "command" not in api
    assert "--reload" not in image_api_command()
    assert settings["API_WORKERS"] == "${API_WORKERS:-4}"
    assert settings["API_LOG_LEVEL"] == "${API_LOG_LEVEL:-info}"
    assert command[command.index("--workers") + 1] == "4"
    assert command[command.index("--log-level") + 1] == "info"


def test_api_log_level_sets_the_level_of_the_image_command() -> None:
    """Without API_LOG_LEVEL, gunicorn keeps its own default, which is info too."""
    assert "--log-level" not in api_server_argv({})
    command = api_server_argv({"API_LOG_LEVEL": "debug"})
    assert command[command.index("--log-level") + 1] == "debug"


def test_compose_defaults_resolves_unset_variables() -> None:
    assert compose_defaults(":${API_PORT:-5715}") == ":5715"
    assert compose_defaults("*") == "*"


def test_compose_environment_reads_mappings_and_lists() -> None:
    assert compose_environment({"environment": {"A": "1", "B": True, "C": None}}) == {
        "A": "1",
        "B": "True",
        "C": "",
    }
    assert compose_environment({"environment": ["A=1", "B=x=y", "C"]}) == {
        "A": "1",
        "B": "x=y",
        "C": "",
    }
    assert compose_environment({}) == {}
    compose = yaml.safe_load((REPO_ROOT / "compose.yaml").read_text())
    prefect = compose_environment(compose["services"]["prefect-server"])
    assert prefect["PREFECT_SERVER_UI_SERVE_BASE"] == "/prefect"
    assert prefect["PREFECT_SERVER_UI_API_URL"] == "/prefect/api"


# The QDash API app without its database startup; routing and redirects are unchanged.
API_MODULE = """\
from contextlib import asynccontextmanager

from qdash.api.app.factory import create_app

app = create_app()


@asynccontextmanager
async def no_database(_app):
    yield


app.router.lifespan_context = no_database
"""


@pytest.fixture(scope="module")
def api_server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[int]:
    """Serve the QDash API with the image's server command and the settings of compose.yaml."""
    caddy_executable()
    tmp_path = tmp_path_factory.mktemp("api")
    (tmp_path / "caddy_test_api.py").write_text(API_MODULE)
    port = free_port()
    env = {
        "PYTHONPATH": os.pathsep.join([str(tmp_path), os.environ.get("PYTHONPATH", "")]),
        # Let gunicorn fork its worker on macOS.
        "OBJC_DISABLE_INITIALIZE_FORK_SAFETY": "YES",
        # In Compose, Caddy reaches the API from a custom_net address, not loopback, so
        # the default trust (127.0.0.1) must not cover the local Caddy here either.
        "FORWARDED_ALLOW_IPS": "192.0.2.1",
    }
    command = compose_api_command("caddy_test_api:app", port)
    with running(command, port, tmp_path / "api.log", env):
        yield port


@pytest.fixture(scope="module", params=["http://localhost:5714", PUBLIC_HTTPS_URL])
def api_proxy(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory, api_server: int
) -> Iterator[dict[str, Any]]:
    """Start Caddy in front of the QDash API with a local or an https:// CLIENT_URL."""
    # Only /api is requested, so the UI and Prefect upstreams can stay closed.
    upstreams = {"api": api_server, "prefect": free_port(), "ui": free_port()}
    client_url = cast("str", request.param)
    with caddy_proxy(tmp_path_factory.mktemp("caddy-api"), upstreams, client_url) as port:
        yield {"port": port, "client_url": client_url}


# The Prefect UI of the installed prefect package, served as `prefect server start` serves
# it: the UI app at /, the API at /api. A stub API stands in for Prefect's database-backed one.
PREFECT_UI_MODULE = """\
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from prefect.server.api.server import create_ui_app

api = FastAPI()


@api.get("/health")
def health():
    return True


@api.api_route("/{path:path}", methods=["GET", "POST"])
def missing(path: str):
    return JSONResponse({"detail": "Not Found"}, status_code=404)


app = FastAPI()
app.mount("/api", api)
app.mount("/", create_ui_app(ephemeral=False))
"""
# What a browser sends when it opens or reloads a page.
NAVIGATION = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Dest": "document",
}


@pytest.fixture(scope="module")
def prefect_ui_proxy(tmp_path_factory: pytest.TempPathFactory) -> Iterator[dict[str, Any]]:
    """Start Caddy in front of the real Prefect UI, with the settings of compose.yaml."""
    caddy_executable()
    tmp_path = tmp_path_factory.mktemp("prefect-ui")
    (tmp_path / "caddy_test_prefect.py").write_text(PREFECT_UI_MODULE)
    compose = yaml.safe_load((REPO_ROOT / "compose.yaml").read_text())
    settings = compose_environment(compose["services"]["prefect-server"])
    port = free_port()
    env = {
        "PYTHONPATH": os.pathsep.join([str(tmp_path), os.environ.get("PYTHONPATH", "")]),
        "PREFECT_HOME": str(tmp_path / "home"),
        # Build the base-path copy of the UI here, not inside the installed package.
        "PREFECT_SERVER_UI_STATIC_DIRECTORY": str(tmp_path / "ui"),
        "PREFECT_SERVER_UI_SERVE_BASE": settings["PREFECT_SERVER_UI_SERVE_BASE"],
        "PREFECT_SERVER_UI_API_URL": settings["PREFECT_SERVER_UI_API_URL"],
    }
    command = [sys.executable, "-m", "uvicorn", "caddy_test_prefect:app", "--port", str(port)]
    command += ["--host", "127.0.0.1"]
    api = MockServer(("127.0.0.1", 0), MockHandler)
    api.daemon_threads = True
    api.seen = Seen("api")
    threading.Thread(target=api.serve_forever, daemon=True).start()
    upstreams = {"api": api.server_port, "prefect": port, "ui": free_port()}
    try:
        with (
            running(command, port, tmp_path / "prefect.log", env),
            caddy_proxy(tmp_path_factory.mktemp("caddy-prefect"), upstreams, "") as proxy_port,
        ):
            yield {"port": proxy_port}
    finally:
        api.shutdown()
        api.server_close()


@pytest.fixture
def proxy(caddy: dict[str, Any]) -> dict[str, Any]:
    """Return the running proxy with empty request records."""
    for seen in caddy["seen"].values():
        with seen.lock:
            seen.requests.clear()
        seen.release_stream.clear()
        seen.stream_cancelled.clear()
        seen.stream_error = None
    return caddy


def request(
    proxy: dict[str, Any],
    path: str,
    *,
    token: str | None = None,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: str | None = None,
) -> tuple[int, dict[str, str], bytes]:
    """Send one request through Caddy."""
    request_headers = dict(headers or {})
    if token is not None:
        request_headers["Cookie"] = f"access_token={token}"
    connection = http.client.HTTPConnection("127.0.0.1", proxy["port"], timeout=15)
    try:
        connection.request(method, path, body=body, headers=request_headers)
        response = connection.getresponse()
        return response.status, dict(response.getheaders()), response.read()
    finally:
        connection.close()


def websocket_status(proxy: dict[str, Any], path: str, token: str | None) -> int:
    """Send a websocket handshake through Caddy and return the status."""
    headers = {
        "Connection": "Upgrade",
        "Upgrade": "websocket",
        "Sec-WebSocket-Key": base64.b64encode(os.urandom(16)).decode(),
        "Sec-WebSocket-Version": "13",
    }
    if token is not None:
        headers["Cookie"] = f"access_token={token}"
    connection = http.client.HTTPConnection("127.0.0.1", proxy["port"], timeout=15)
    try:
        connection.request("GET", path, headers=headers)
        response = connection.getresponse()
        status = response.status
        response.close()
        return status
    finally:
        connection.close()


@pytest.mark.parametrize(
    ("path", "service", "upstream_path"),
    [
        ("/", "ui", "/"),
        ("/execution/chip-1", "ui", "/execution/chip-1"),
        ("/apix", "ui", "/apix"),
        ("/prefect-other", "ui", "/prefect-other"),
        ("/api", "api", "/api"),
        ("/api/auth/me", "api", "/api/auth/me"),
        (
            "/api/executions/figure?path=a%2Fb.png",
            "api",
            "/api/executions/figure?path=a%2Fb.png",
        ),
    ],
)
def test_routes_ui_and_api(
    proxy: dict[str, Any], path: str, service: str, upstream_path: str
) -> None:
    """The UI gets everything but /api and /prefect; the API gets /api with its prefix."""
    status, _headers, body = request(proxy, path)

    assert status == 200
    assert json.loads(body)["service"] == service
    assert json.loads(body)["path"] == upstream_path


@pytest.mark.parametrize(
    ("path", "status", "location"),
    [
        ("/files", 308, "/config"),
        ("/files?path=a.yaml", 308, "/config?path=a.yaml"),
        ("/task-knowledge", 308, "/knowledge"),
        ("/task-knowledge/CheckRabi", 308, "/knowledge/CheckRabi"),
        ("/task-knowledge/CheckRabi?tab=notes", 308, "/knowledge/CheckRabi?tab=notes"),
        ("/provenance", 308, "/analysis"),
        ("/execution/durations", 308, "/execution"),
        ("/knowledge/files", 307, "/knowledge"),
    ],
)
def test_renamed_pages_redirect_before_the_ui(
    proxy: dict[str, Any], path: str, status: int, location: str
) -> None:
    """Bookmarks of renamed pages redirect, keeping the query, without reaching the UI."""
    received, headers, _body = request(proxy, path)

    assert received == status
    assert headers["Location"] == location
    assert proxy["seen"]["ui"].paths() == []


@pytest.mark.parametrize(
    "path", ["/files/settings.yaml", "/task-knowledge/a%3Fb", "/knowledge/CheckRabi"]
)
def test_other_paths_under_renamed_pages_reach_the_ui(proxy: dict[str, Any], path: str) -> None:
    """Only the renamed pages redirect; the UI redirects task names that need escaping."""
    status, _headers, body = request(proxy, path)

    assert status == 200
    assert json.loads(body) == {**json.loads(body), "service": "ui", "path": path}


@pytest.mark.parametrize("path", ["/api/auth/me", "/mcp"])
def test_delegated_credentials_stay_off_public_routes(proxy: dict[str, Any], path: str) -> None:
    status, _, _ = request(proxy, path, headers={"Authorization": "Bearer cfmcp.test.only.fixture"})
    assert status == 403


@pytest.mark.parametrize("cookie", ["cfmcp.test.only.fixture", '"cfmcp.test.only.fixture"'])
def test_delegated_cookie_never_reaches_the_prefect_check(
    proxy: dict[str, Any], cookie: str
) -> None:
    status, _, _ = request(
        proxy, "/prefect/api/health", headers={"Cookie": "access_token=" + cookie}
    )
    assert status == 403
    assert "/auth/prefect-access" not in proxy["seen"]["api"].paths()
    assert proxy["seen"]["prefect"].paths() == []


def test_api_post_body_reaches_the_api(proxy: dict[str, Any]) -> None:
    """API requests are not gated by Caddy and keep their body."""
    status, _headers, body = request(proxy, "/api/auth/login", method="POST", body="a=1")

    assert status == 200
    assert json.loads(body)["body"] == "a=1"


@pytest.mark.parametrize("path", ["/", "/api/auth/me", "/prefect/dashboard"])
@pytest.mark.parametrize(
    ("host", "client_proto", "proto"),
    [
        ("qdash.example.com", None, "https"),
        ("qdash.example.com", "http", "https"),
        ("localhost:5714", None, "http"),
        ("localhost:5714", "https", "http"),
        ("other.example.com", "https", "http"),
    ],
)
def test_upstreams_get_the_scheme_of_client_url(
    proxy: dict[str, Any], path: str, host: str, client_proto: str | None, proto: str
) -> None:
    """Upstreams get https only for the host of an https:// CLIENT_URL; clients cannot set it."""
    headers = {"Host": host}
    if client_proto is not None:
        headers["X-Forwarded-Proto"] = client_proto

    status, _headers, body = request(proxy, path, token="viewer", headers=headers)

    assert status == 200
    assert json.loads(body)["proto"] == proto


@pytest.mark.parametrize(
    ("path", "upstream_path"),
    [
        ("/prefect", "/prefect"),
        ("/prefect/dashboard", "/prefect/dashboard"),
        ("/prefect/runs/flow-run/abc", "/prefect/runs/flow-run/abc"),
        ("/prefect/api/health", "/api/health"),
        ("/prefect/api/flow_runs/abc?limit=1", "/api/flow_runs/abc?limit=1"),
    ],
)
def test_prefect_requires_sign_in_and_maps_its_api(
    proxy: dict[str, Any], path: str, upstream_path: str
) -> None:
    """Prefect is reached only after a successful check; /prefect/api maps to /api."""
    for token, expected in ((None, 401), ("bogus", 401), ("disabled", 403), ("failure", 503)):
        status, _headers, _body = request(proxy, path, token=token)
        assert status == expected, (path, token)
    assert proxy["seen"]["prefect"].paths() == []

    status, _headers, body = request(proxy, path, token="viewer")

    assert status == 200
    assert json.loads(body)["service"] == "prefect"
    assert json.loads(body)["path"] == upstream_path


def test_access_check_gets_the_original_request(proxy: dict[str, Any]) -> None:
    """The check sees the browser's method and URI, from the cookie only, without a body."""
    request(
        proxy,
        "/prefect/api/flow_runs/filter?limit=1",
        token="viewer",
        method="POST",
        body='{"limit": 1}',
        headers={
            "Authorization": "Bearer admin",
            "X-Forwarded-Method": "GET",
            "X-Forwarded-Uri": "/prefect/dashboard",
        },
    )

    check = proxy["seen"]["api"].requests[-1]
    assert check["path"].partition("?")[0] == "/auth/prefect-access"
    assert check["headers"]["Authorization"] == "Bearer viewer"
    assert check["headers"]["X-Forwarded-Method"] == "POST"
    assert check["headers"]["X-Forwarded-Uri"] == "/prefect/api/flow_runs/filter?limit=1"
    assert check["body"] == ""


def test_client_authorization_header_does_not_replace_the_cookie(proxy: dict[str, Any]) -> None:
    """Only the browser session cookie signs a Prefect request in."""
    status, _headers, _body = request(
        proxy, "/prefect/dashboard", headers={"Authorization": "Bearer admin"}
    )

    assert status == 401


def test_signed_out_page_navigation_redirects_to_login(proxy: dict[str, Any]) -> None:
    """HTML GET and HEAD navigations go to the login page; other requests get 401."""
    for method in ("GET", "HEAD"):
        status, headers, _body = request(
            proxy, "/prefect/dashboard", method=method, headers={"Accept": "text/html"}
        )
        assert status == 302
        assert headers["Location"] == "/login"

    status, _headers, _body = request(
        proxy, "/prefect/dashboard", method="POST", headers={"Accept": "text/html"}
    )
    assert status == 401


def test_viewer_queries_keep_their_body(proxy: dict[str, Any]) -> None:
    """An allowlisted POST query of a non-admin reaches Prefect with its body."""
    status, _headers, body = request(
        proxy, "/prefect/api/flow_runs/filter", token="viewer", method="POST", body='{"limit":5}'
    )

    assert status == 200
    assert json.loads(body)["path"] == "/api/flow_runs/filter"
    assert json.loads(body)["body"] == '{"limit":5}'


@pytest.mark.parametrize(
    "path",
    [CREATE_RUN, f"{CREATE_RUN}?x=/filter", "/prefect/api/flow_runs/filter/../../flows/x"],
)
def test_viewer_cannot_change_prefect_state(proxy: dict[str, Any], path: str) -> None:
    """A non-admin state change is denied before Prefect sees it."""
    status, _headers, _body = request(proxy, path, token="viewer", method="POST", body="{}")

    assert status == 403
    assert proxy["seen"]["prefect"].paths() == []


def test_admin_can_change_prefect_state(proxy: dict[str, Any]) -> None:
    """A system administrator's state change reaches Prefect with its body."""
    status, _headers, body = request(proxy, CREATE_RUN, token="admin", method="POST", body="{}")

    assert status == 200
    assert json.loads(body)["path"] == CREATE_RUN.removeprefix("/prefect")
    assert json.loads(body)["body"] == "{}"


def test_websockets_are_gated_by_direction(proxy: dict[str, Any]) -> None:
    """Viewers may open outbound event streams; inbound ones need an administrator."""
    assert websocket_status(proxy, "/prefect/api/events/out", None) == 401
    assert websocket_status(proxy, "/prefect/api/events/out", "viewer") == 101
    assert websocket_status(proxy, "/prefect/api/events/in", "viewer") == 403
    assert websocket_status(proxy, "/prefect/api/events/in", "admin") == 101
    assert "/api/events/out" in proxy["seen"]["prefect"].paths()


@pytest.mark.parametrize(
    "path",
    [
        # The Sidebar's Prefect link.
        "/prefect/dashboard",
        # The flow run links of QDash executions, under the /prefect path that
        # Settings.prefect_public_url names behind the Compose proxy.
        _flow_run_url("/prefect", DEPLOYMENT_ID),
    ],
)
def test_prefect_pages_load_on_direct_navigation(
    prefect_ui_proxy: dict[str, Any], path: str
) -> None:
    """Opening or reloading a Prefect page gets its UI and the UI's assets, under /prefect."""
    status, headers, body = request(prefect_ui_proxy, path, token="viewer", headers=NAVIGATION)

    assert status == 200, body[:200]
    assert headers["Content-Type"].startswith("text/html")
    html = body.decode()
    scripts = re.findall(r'<script[^>]*src="([^"]+)"', html)
    assert scripts
    for asset in scripts + re.findall(r'<link[^>]*href="([^"]+\.css)"', html):
        assert asset.startswith("/prefect/assets/"), asset
        status, _headers, _body = request(prefect_ui_proxy, asset, token="viewer")
        assert status == 200, asset

    status, _headers, body = request(prefect_ui_proxy, "/prefect/ui-settings", token="viewer")
    assert json.loads(body)["api_url"] == "/prefect/api"


def test_prefect_answers_non_page_requests_without_its_ui(
    prefect_ui_proxy: dict[str, Any],
) -> None:
    """Prefect API errors and missing assets reach the browser as they are, never as a page."""
    status, headers, body = request(
        prefect_ui_proxy, "/prefect/api/flow_runs/" + DEPLOYMENT_ID, token="viewer"
    )
    assert status == 404
    assert json.loads(body) == {"detail": "Not Found"}

    status, _headers, _body = request(
        prefect_ui_proxy, "/prefect/api/does-not-exist", token="viewer", headers=NAVIGATION
    )
    assert status == 404

    # Prefect serves its UI for page paths only to HTML navigations, so a missing asset or a
    # fetch of a page path without `Accept: text/html` is a 404, not the UI.
    for path in ("/prefect/assets/missing.js", "/prefect/dashboard"):
        status, headers, _body = request(
            prefect_ui_proxy, path, token="viewer", headers={"Accept": "*/*"}
        )
        assert status == 404, path
        assert not headers.get("Content-Type", "").startswith("text/html"), path

    status, headers, _body = request(prefect_ui_proxy, "/prefect/dashboard", headers=NAVIGATION)
    assert status == 302
    assert headers["Location"] == "/login"


@pytest.mark.parametrize(
    ("client_url", "host", "scheme"),
    [
        ("https://QDASH.EXAMPLE.COM", "qdash.example.com", "https"),
        ("https://qdash.example.com", "QDASH.EXAMPLE.COM", "https"),
        ("https://[::1]:8443", "[::1]:8443", "https"),
        ("https://[::1]", "[::1]", "https"),
        ("https://[2001:DB8::1]:8443", "[2001:db8::1]:8443", "https"),
        ("https://[::1]:8443", "[::2]:8443", "http"),
        ("https://qdash.example.com", "qdash.example.com.evil.test", "http"),
    ],
    # pytest-xdist's loadscope splits node ids on "::", so an IPv6 id would spread this
    # module, and its Caddy and API server fixtures, over several workers.
    ids=[
        "dns-upper-config",
        "dns-upper-host",
        "ipv6-loopback-port",
        "ipv6-loopback",
        "ipv6-case-port",
        "ipv6-mismatch",
        "dns-suffix-mismatch",
    ],
)
def test_api_redirect_host_matching(
    tmp_path: Path, api_server: int, client_url: str, host: str, scheme: str
) -> None:
    """DNS case and IPv6 brackets do not downgrade matching public HTTPS redirects."""
    upstreams = {"api": api_server, "prefect": free_port(), "ui": free_port()}
    with caddy_proxy(tmp_path, upstreams, client_url) as port:
        status, headers, _body = request(
            {"port": port},
            "/api/auth/me/",
            headers={"Host": host, "X-Forwarded-Proto": "http" if scheme == "https" else "https"},
        )

    assert status == 307
    assert headers["Location"] == f"{scheme}://{host}/api/auth/me"


@pytest.mark.parametrize("client_proto", [None, "http", "https"])
def test_api_redirects_keep_the_browser_scheme(
    api_proxy: dict[str, Any], client_proto: str | None
) -> None:
    """A trailing-slash redirect of the API points at the URL the browser used, under /api."""
    tunnel = api_proxy["client_url"] == PUBLIC_HTTPS_URL
    host = "qdash.example.com" if tunnel else "localhost:5714"
    headers = {"Host": host}
    if client_proto is not None:
        headers["X-Forwarded-Proto"] = client_proto

    status, response_headers, _body = request(api_proxy, "/api/auth/me/", headers=headers)

    assert status == 307
    scheme = "https" if tunnel else "http"
    assert response_headers["Location"] == f"{scheme}://{host}/api/auth/me"


def test_api_redirects_for_local_hosts_stay_http(api_proxy: dict[str, Any]) -> None:
    """With any CLIENT_URL, opening QDash at localhost keeps plain HTTP redirects."""
    status, response_headers, _body = request(
        api_proxy, "/api/auth/me/", headers={"Host": "localhost:5714", "X-Forwarded-Proto": "https"}
    )

    assert status == 307
    assert response_headers["Location"] == "http://localhost:5714/api/auth/me"


def test_api_routes_requests_under_its_prefix(api_proxy: dict[str, Any]) -> None:
    """The API routes /api paths and documents itself under /api."""
    status, _headers, _body = request(api_proxy, "/api/auth/me")
    assert status == 401

    status, _headers, body = request(api_proxy, "/api/openapi.json")
    assert status == 200
    assert {"url": "/api"} in json.loads(body)["servers"]


def test_vite_hmr_websocket_reaches_the_ui(proxy: dict[str, Any]) -> None:
    """The Vite dev server's HMR socket (/?token=...) upgrades with the browser's Host."""
    assert websocket_status(proxy, "/?token=hmr-token", None) == 101

    hmr = proxy["seen"]["ui"].requests[-1]
    assert hmr["path"] == "/?token=hmr-token"
    assert hmr["headers"]["Host"] == f"127.0.0.1:{proxy['port']}"
    assert proxy["seen"]["api"].paths() == []


def read_until(
    sock: socket.socket,
    marker: bytes,
    received: bytes = b"",
    diagnostics: Callable[[], str] | None = None,
) -> bytes:
    """Read from the socket until the marker arrives, failing on timeout or EOF."""

    def failure(reason: str) -> AssertionError:
        context = f"\n{diagnostics()}" if diagnostics is not None else ""
        return AssertionError(f"{reason} before {marker!r}: {received!r}{context}")

    while marker not in received:
        try:
            chunk = sock.recv(4096)
        except TimeoutError as exc:
            raise failure("timed out") from exc
        if not chunk:
            raise failure("connection closed")
        received += chunk
    return received


def test_chat_stream_events_arrive_while_the_api_holds_the_connection(tmp_path: Path) -> None:
    """Caddy forwards each SSE event at once, and a closed browser connection stops the API."""
    caddy_executable()
    # Its own API and Caddy: the shared proxy's pooled upstream connections and log would
    # make an early close here hard to tell from the other tests' traffic.
    api = MockServer(("127.0.0.1", 0), MockHandler)
    api.daemon_threads = True
    api.seen = seen = Seen("api")
    threading.Thread(target=api.serve_forever, daemon=True).start()
    upstreams = {"api": api.server_port, "prefect": free_port(), "ui": free_port()}
    log = tmp_path / "caddy.log"

    def diagnostics() -> str:
        return (
            f"stream_cancelled={seen.stream_cancelled.is_set()} "
            f"stream_error={seen.stream_error!r}\ncaddy.log:\n{log.read_text()}"
        )

    body = b'{"message": "hi"}'
    try:
        with (
            caddy_proxy(tmp_path, upstreams, PUBLIC_HTTPS_URL) as port,
            socket.create_connection(("127.0.0.1", port), timeout=15) as sock,
        ):
            # Disable downstream keep-alive on this single-request socket so Go's HTTP/1 server
            # does not drain and close the request body while the upstream writer still checks it.
            sock.sendall(
                f"POST {CHAT_STREAM} HTTP/1.1\r\nHost: localhost:5714\r\n"
                "Connection: close\r\n"
                # As browsers send it; the stream must still arrive uncompressed.
                "Accept-Encoding: gzip, zstd\r\n"
                "Authorization: Bearer user-token\r\nX-Project-Id: project-1\r\n"
                f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n".encode()
                + body
            )
            # The first event arrives while the API still holds the stream open.
            received = read_until(sock, b"data: first\n\n", diagnostics=diagnostics)
            assert b"200 OK" in received.split(b"\r\n", 1)[0]
            headers = received.split(b"\r\n\r\n", 1)[0].lower()
            assert b"text/event-stream" in headers
            assert b"content-encoding" not in headers
            assert not seen.release_stream.is_set()

            with seen.lock:
                chat = seen.requests[-1]
            assert chat["headers"]["Authorization"] == "Bearer user-token"
            assert chat["headers"]["X-Project-Id"] == "project-1"
            assert chat["body"] == body.decode()

            seen.release_stream.set()
            read_until(sock, b": ping\n\n", diagnostics=diagnostics)
            # Stop in the browser closes its connection; Caddy then closes the API's.
            sock.close()
            assert seen.stream_cancelled.wait(timeout=10), diagnostics()
    finally:
        # Unblock the handler thread if an assertion fired before the release.
        seen.release_stream.set()
        api.shutdown()
        api.server_close()


INDEX_HTML = b"<!doctype html><title>QDash</title>\n"
RUNTIME_CONFIG = b'window.__QDASH_CONFIG__ = {"env":"staging"};\n'
# Longer than Caddy's minimum for compression.
ASSET = b"export const chunk = 1;\n" * 64
FAVICON = b"\x89PNG\r\n"
# Sidecars ui/Dockerfile writes. Caddy sends them unchanged, so marker bytes stand in for the
# compressed data and show which file answered.
PRECOMPRESSED_ASSET = b"export const vendor = 2;\n" * 64
PRECOMPRESSED_ZSTD = b"zstd sidecar"
PRECOMPRESSED_GZIP = b"gzip sidecar"
IMMUTABLE = "public, max-age=31536000, immutable"


@pytest.fixture(scope="module")
def spa_proxy(tmp_path_factory: pytest.TempPathFactory) -> Iterator[dict[str, Any]]:
    """Start the production Caddyfile over a stand-in build, with a mock API."""
    caddy_executable()
    root = tmp_path_factory.mktemp("srv")
    (root / "assets").mkdir()
    (root / "index.html").write_bytes(INDEX_HTML)
    (root / "runtime-config.js").write_bytes(RUNTIME_CONFIG)
    (root / "assets/index-abc123.js").write_bytes(ASSET)
    (root / "assets/vendor-def456.js").write_bytes(PRECOMPRESSED_ASSET)
    (root / "assets/vendor-def456.js.zst").write_bytes(PRECOMPRESSED_ZSTD)
    (root / "assets/vendor-def456.js.gz").write_bytes(PRECOMPRESSED_GZIP)
    (root / "favicon.png").write_bytes(FAVICON)
    api = MockServer(("127.0.0.1", 0), MockHandler)
    api.daemon_threads = True
    api.seen = Seen("api")
    threading.Thread(target=api.serve_forever, daemon=True).start()
    # No UI upstream: the production Caddyfile serves the UI from the root directory.
    upstreams = {"api": api.server_port, "prefect": free_port(), "ui": free_port()}
    try:
        with caddy_proxy(
            tmp_path_factory.mktemp("caddy-spa"),
            upstreams,
            PUBLIC_HTTPS_URL,
            caddyfile=SPA_CADDYFILE,
            static_root=root,
        ) as port:
            yield {"port": port, "seen": {"api": api.seen}}
    finally:
        api.shutdown()
        api.server_close()


@pytest.mark.parametrize(
    ("path", "body", "cache_control"),
    [
        ("/", INDEX_HTML, "no-store"),
        ("/index.html", INDEX_HTML, "no-store"),
        # Pages of the app are index.html, whose router reads the path.
        ("/home", INDEX_HTML, "no-store"),
        ("/execution/chip-1?tab=tasks", INDEX_HTML, "no-store"),
        ("/apix", INDEX_HTML, "no-store"),
        ("/prefect-other", INDEX_HTML, "no-store"),
        ("/runtime-config.js", RUNTIME_CONFIG, "no-store"),
        ("/assets/index-abc123.js", ASSET, IMMUTABLE),
        ("/favicon.png", FAVICON, None),
    ],
)
def test_spa_serves_the_build_and_its_pages(
    spa_proxy: dict[str, Any], path: str, body: bytes, cache_control: str | None
) -> None:
    """Built files are served as they are; any other path is the app page."""
    status, headers, received = request(spa_proxy, path)

    assert status == 200
    assert received == body
    assert headers.get("Cache-Control") == cache_control


def test_spa_answers_a_missing_asset_with_404(spa_proxy: dict[str, Any]) -> None:
    """A chunk of an older build is not found, rather than the app page under a .js name."""
    status, headers, body = request(spa_proxy, "/assets/index-old.js")

    assert status == 404
    assert "Cache-Control" not in headers
    assert body != INDEX_HTML


def test_spa_compresses_assets(spa_proxy: dict[str, Any]) -> None:
    """Assets are compressed for browsers that accept it."""
    status, headers, _body = request(
        spa_proxy, "/assets/index-abc123.js", headers={"Accept-Encoding": "gzip"}
    )

    assert status == 200
    assert headers["Content-Encoding"] == "gzip"
    assert headers["Cache-Control"] == IMMUTABLE


@pytest.mark.parametrize(
    ("accept_encoding", "encoding", "body"),
    [
        ("zstd, gzip", "zstd", PRECOMPRESSED_ZSTD),
        ("gzip", "gzip", PRECOMPRESSED_GZIP),
        (None, None, PRECOMPRESSED_ASSET),
    ],
)
def test_spa_serves_precompressed_sidecars(
    spa_proxy: dict[str, Any], accept_encoding: str | None, encoding: str | None, body: bytes
) -> None:
    """An asset with sidecars from ui/Dockerfile is served from the sidecar the browser accepts."""
    headers = {"Accept-Encoding": accept_encoding} if accept_encoding is not None else {}
    status, received_headers, received = request(
        spa_proxy, "/assets/vendor-def456.js", headers=headers
    )

    assert status == 200
    assert received_headers.get("Content-Encoding") == encoding
    assert received == body
    assert received_headers["Cache-Control"] == IMMUTABLE


def test_spa_keeps_the_shared_routes(spa_proxy: dict[str, Any]) -> None:
    """The production Caddyfile imports the API proxy and the redirects of renamed pages."""
    status, _headers, body = request(spa_proxy, "/api/auth/me")
    assert status == 200
    assert json.loads(body)["service"] == "api"
    assert json.loads(body)["proto"] == "http"

    status, headers, _body = request(spa_proxy, "/task-knowledge/CheckRabi?tab=notes")
    assert status == 308
    assert headers["Location"] == "/knowledge/CheckRabi?tab=notes"


def adapted(caddyfile: Path, tmp_path: Path, env: dict[str, str]) -> dict[str, Any]:
    """Return the JSON configuration Caddy derives from a Caddyfile and ``env`` alone."""
    result = subprocess.run(  # noqa: S603 - the caddy under test with fixed arguments
        [caddy_executable(), "adapt", "--config", str(caddyfile), "--adapter", "caddyfile"],
        env={"HOME": str(tmp_path), **env},
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    return json.loads(result.stdout)["apps"]["http"]["servers"]["srv0"]


def values_of(node: Any, key: str) -> set[str]:
    """Return every string stored under ``key`` anywhere in ``node``."""
    found: set[str] = set()
    children: list[Any] = [node]
    while children:
        child = children.pop()
        if isinstance(child, dict):
            if isinstance(child.get(key), str):
                found.add(str(child[key]))
            children.extend(child.values())
        elif isinstance(child, list):
            children.extend(child)
    return found


@pytest.mark.parametrize("caddyfile", [SPA_CADDYFILE, DEV_CADDYFILE], ids=lambda path: path.name)
def test_caddyfile_defaults_are_those_of_the_image(tmp_path: Path, caddyfile: Path) -> None:
    """With only the variables compose.yaml sets, Caddy serves /srv on every interface's :80."""
    env = {"QDASH_API_UPSTREAM": "api:5715", "QDASH_UI_UPSTREAM": "ui:5713"}
    config = adapted(caddyfile, tmp_path, env)

    assert config["listen"] == [":80"]
    assert values_of(config, "root") == ({"/srv"} if caddyfile == SPA_CADDYFILE else set())
    dials = values_of(config, "dial")
    assert {"api:5715", "prefect-server:4200", "agent-runtime:8002"} <= dials


@pytest.fixture(scope="module")
def native_proxy(tmp_path_factory: pytest.TempPathFactory) -> Iterator[dict[str, Any]]:
    """Start the production Caddyfile with the environment ``qdash server start`` gives it.

    The home and the UI directory have a space in their path, as under macOS's
    ``Application Support``, and the UI directory is read-only, as in an installed wheel.
    """
    base = tmp_path_factory.mktemp("native instance")
    caddy_executable()
    web = base / "read only web"
    web.mkdir()
    (web / "index.html").write_bytes(INDEX_HTML)
    # A wheel's UI has no runtime-config.js; this one must never be served.
    (web / "runtime-config.js").write_bytes(RUNTIME_CONFIG)
    web.chmod(0o555)
    layout = InstanceLayout(base / "home dir")
    layout.create()
    layout.state_file.write_text('{"secret": true}')
    write_runtime_config(layout, {"ENV": "native"})
    servers = {name: MockServer(("127.0.0.1", 0), MockHandler) for name in ("api", "prefect")}
    for name, server in servers.items():
        server.daemon_threads = True
        server.seen = Seen(name)
        threading.Thread(target=server.serve_forever, daemon=True).start()
    port = free_port()
    env = caddy_env(
        {},
        layout,
        host="127.0.0.1",
        port=port,
        api_port=servers["api"].server_port,
        prefect_port=servers["prefect"].server_port,
        ui_dir=web,
        vite_port=None,
    )
    command = [caddy_executable(), "run", "--config", str(SPA_CADDYFILE), "--adapter", "caddyfile"]
    try:
        with running(command, port, base / "caddy.log", env):
            yield {"port": port, "seen": {name: s.seen for name, s in servers.items()}}
    finally:
        web.chmod(0o755)
        for server in servers.values():
            server.shutdown()
            server.server_close()


def test_native_serves_the_ui_and_the_runtime_config_of_the_instance(
    native_proxy: dict[str, Any],
) -> None:
    status, headers, body = request(native_proxy, "/execution/chip-1")
    assert (status, body, headers["Cache-Control"]) == (200, INDEX_HTML, "no-store")

    status, headers, body = request(native_proxy, "/runtime-config.js")
    assert status == 200
    assert b'"env":"native"' in body
    assert headers["Cache-Control"] == "no-store"


@pytest.mark.parametrize(
    "path",
    ["/server.json", "/run/server.json", "/runtime-config.js/../server.json", "/server.lock"],
)
def test_native_never_serves_the_run_directory(native_proxy: dict[str, Any], path: str) -> None:
    """runtime-config.js shares its directory with the state file of the instance."""
    _status, _headers, body = request(native_proxy, path)
    assert b"secret" not in body


def test_native_routes_the_api_and_prefect_to_the_instance(native_proxy: dict[str, Any]) -> None:
    status, _headers, body = request(native_proxy, "/api/auth/me")
    assert (status, json.loads(body)["service"]) == (200, "api")

    status, headers, _body = request(
        native_proxy, "/prefect/dashboard", headers={"Accept": "text/html"}
    )
    assert (status, headers["Location"]) == (302, "/login")
    admin = {"Cookie": "access_token=admin"}
    status, _headers, body = request(native_proxy, "/prefect/api/health", headers=admin)
    assert status == 200
    assert json.loads(body)["service"] == "prefect"
    assert json.loads(body)["path"] == "/api/health"


def test_native_sends_mcp_requests_to_its_own_api(native_proxy: dict[str, Any]) -> None:
    """Without an Agent Runtime, a bearer token must not reach another host."""
    _status, _headers, body = request(native_proxy, "/mcp")
    assert json.loads(body)["service"] == "api"


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "qdash.example.com"])
def test_native_answers_any_host_header(native_proxy: dict[str, Any], host: str) -> None:
    """A TLS proxy in front of the instance forwards its own host name."""
    status, _headers, body = request(native_proxy, "/", headers={"Host": host})
    assert (status, body) == (200, INDEX_HTML)


@pytest.mark.parametrize(
    ("host", "listen"),
    [("127.0.0.1", "127.0.0.1:5715"), ("0.0.0.0", "0.0.0.0:5715"), ("::1", "[::1]:5715")],  # noqa: S104
)
@pytest.mark.parametrize("caddyfile", [SPA_CADDYFILE, DEV_CADDYFILE], ids=lambda path: path.name)
def test_native_binds_only_the_chosen_interface(
    tmp_path: Path, caddyfile: Path, host: str, listen: str
) -> None:
    env = caddy_env(
        {},
        InstanceLayout(tmp_path),
        host=host,
        port=5715,
        api_port=6715,
        prefect_port=4200,
        ui_dir=None,
        vite_port=5713,
    )
    config = adapted(caddyfile, tmp_path, env)
    assert config["listen"] == [listen]
    # A site address with a host would add a host matcher and answer only that Host.
    assert '"host": [' not in json.dumps(config)


@pytest.mark.parametrize("dev", [False, True], ids=["built-ui", "vite"])
def test_two_homes_never_share_a_public_port(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dev: bool
) -> None:
    """Both instances prepare before either Caddy listens, with no directory in common."""
    monkeypatch.setattr(port_lock, "LOCKS_PARENT", tmp_path)
    with _two_instances(tmp_path, dev=dev) as (port, specs):
        first, second = (spec.before_start for spec in specs)
        assert first is not None
        assert second is not None
        first()
        with _running(specs[0]) as process:
            assert _becomes_ready(specs[0], process)
            with pytest.raises(PortReservedError, match=f"port {port} is already in use"):
                second()


def test_readiness_detects_a_caddy_the_reservation_missed(tmp_path: Path) -> None:
    """Without a common lock directory both Caddys run (``SO_REUSEPORT``); one start fails."""
    with _two_instances(tmp_path, separate_locks=True) as (_port, specs):
        for spec in specs:
            assert spec.before_start is not None
            spec.before_start()
        with _running(specs[0]) as first, _running(specs[1]) as second:
            ready = [_becomes_ready(specs[0], first), _becomes_ready(specs[1], second)]
        assert ready.count(True) <= 1


def test_without_caddy_no_mock_server_is_started(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CADDY_BIN", raising=False)
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    started: list[object] = []
    monkeypatch.setattr(sys.modules[__name__], "MockServer", lambda *args: started.append(args))
    with pytest.raises(pytest.skip.Exception), _two_instances(tmp_path):
        pytest.fail("the block must not run")
    assert started == []


@contextmanager
def _two_instances(
    tmp_path: Path, *, dev: bool = False, separate_locks: bool = False
) -> Generator[tuple[int, list[ServiceSpec]]]:
    """Caddy of two instances with their own home, cache, and API, on one public port."""
    # Before any server starts: without Caddy this skips, and nothing would stop them.
    caddy = Path(caddy_executable())
    port = free_port()
    specs = []
    apis = []
    for name in ("a", "b"):
        api = MockServer(("127.0.0.1", 0), MockHandler)
        api.daemon_threads = True
        api.seen = Seen(name)
        threading.Thread(target=api.serve_forever, daemon=True).start()
        apis.append(api)
        layout = InstanceLayout(tmp_path / name)
        layout.create()
        specs.append(
            caddy_service(
                ProxyPlan(caddy, "test", DEV_CADDYFILE if dev else SPA_CADDYFILE),
                layout,
                base_env={"HOME": str(layout.home), "XDG_CACHE_HOME": str(layout.home / "cache")},
                host="127.0.0.1",
                public_url=f"http://127.0.0.1:{port}",
                port=port,
                api_port=api.server_port,
                prefect_port=1,
                ui_dir=None,
                vite_port=api.server_port if dev else None,
                ready=http_ready,
                port_lock=PortLock(port, tmp_path / f"locks-{name}") if separate_locks else None,
            )
        )
    try:
        yield port, specs
    finally:
        for api in apis:
            api.shutdown()
            api.server_close()


@contextmanager
def _running(spec: ServiceSpec) -> Generator[subprocess.Popen[bytes]]:
    process = subprocess.Popen(  # noqa: S603 - the caddy under test with fixed arguments
        spec.argv, env=spec.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    try:
        yield process
    finally:
        process.terminate()
        process.wait(10)


def _becomes_ready(spec: ServiceSpec, process: subprocess.Popen[bytes]) -> bool:
    """Poll as the supervisor does: False when Caddy exits or a foreign one answers."""
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if process.poll() is not None:
            return False
        try:
            if spec.ready():
                return True
        except StartupError:
            return False
        time.sleep(0.1)
    raise AssertionError("neither ready nor refused")
