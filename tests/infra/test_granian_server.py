"""Serve the QDash API with real Granian processes, directly and behind Caddy.

The command line, environment, and application factory are those of ``qdash server start
--server granian``. Only the API's database lifespan is replaced, by one that records each
event, and a few test routes are added for streams and files. The module is skipped without the
``granian`` extra, and the Caddy tests without a Caddy executable: ``CADDY_BIN``, ``caddy`` on
``PATH``, or one ``qdash server start`` downloaded.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import pytest

from qdash.runtime.processes import free_port, pid_alive
from qdash.runtime.server import (
    GRANIAN_APP_FACTORY,
    GRANIAN_WORKERS_KILL_TIMEOUT,
    ServerOptions,
    granian_argv,
    granian_env,
    granian_executable,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterator

pytest.importorskip("granian")

# Module-scoped servers are built once per xdist worker.
pytestmark = pytest.mark.xdist_group("granian_server")

REPO_ROOT = Path(__file__).resolve().parents[2]
CADDYFILE = REPO_ROOT / "config/caddy/Caddyfile.dev"
PUBLIC_HOST = "qdash.example.com"
FILE_BYTES = bytes(range(256)) * 4096
SPOOFED = {"X-Forwarded-For": "203.0.113.7", "X-Forwarded-Proto": "https"}

APP_MODULE = """\
import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Request
from fastapi.responses import FileResponse, StreamingResponse

import qdash.api.app as api
from qdash.runtime.granian_app import create_granian_app

HOME = Path(os.environ["QDASH_TEST_HOME"])
create_api = api.create_app


def record(event):
    with (HOME / "events").open("a") as events:
        events.write(f"{event} {os.getpid()}\\n")


@asynccontextmanager
async def lifespan(_app):
    if (HOME / "fail-startup").exists():
        raise RuntimeError("no database")
    record("startup")
    yield
    record("shutdown")


def create_app():
    app = create_api()
    app.router.lifespan_context = lifespan

    @app.get("/t/scope", tags=["t"])
    async def scope(request: Request):
        return {
            "scheme": request.scope["scheme"],
            "client": request.scope["client"][0],
            "root_path": request.scope["root_path"],
            "pid": os.getpid(),
        }

    @app.get("/t/slow", tags=["t"])
    async def slow():
        record("slow")
        await asyncio.sleep(1.5)
        return "finished"

    @app.get("/t/file", tags=["t"])
    async def file():
        return FileResponse(
            HOME / "data.bin",
            media_type="application/x-qdash-test",
            headers={"Cache-Control": "private, max-age=60"},
        )

    @app.get("/t/stream", tags=["t"])
    async def stream():
        async def events():
            try:
                yield "data: first\\n\\n"
                while not (HOME / "release").exists():
                    await asyncio.sleep(0.02)
                yield "data: second\\n\\n"
                while True:
                    await asyncio.sleep(0.02)
            finally:
                record("stream-closed")

        return StreamingResponse(
            events(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache, no-transform"},
        )

    return app


api.create_app = create_app
"""


@dataclass
class Granian:
    """A running Granian and the directory its workers record events in."""

    process: subprocess.Popen[bytes]
    port: int
    home: Path
    workers: int

    def log(self) -> str:
        return (self.home / "granian.log").read_text(errors="replace")

    def events(self, name: str) -> list[int]:
        """The worker PIDs that recorded ``name``."""
        path = self.home / "events"
        lines = path.read_text().splitlines() if path.exists() else []
        return [int(line.split()[1]) for line in lines if line.split()[0] == name]


def wait_for(condition: Callable[[], bool], context: Callable[[], str], timeout: float) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            pytest.fail(f"timed out:\n{context()}")
        time.sleep(0.05)


def request(
    port: int, path: str, headers: dict[str, str] | None = None
) -> tuple[int, dict[str, str], bytes]:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    try:
        connection.request("GET", path, headers=headers or {})
        response = connection.getresponse()
        fields = {name.lower(): value for name, value in response.getheaders()}
        return response.status, fields, response.read()
    finally:
        connection.close()


def descendants(pid: int) -> list[int]:
    """The live processes ``pid`` started, directly or not."""
    ps = shutil.which("ps")
    assert ps is not None
    table = subprocess.run(  # noqa: S603 - fixed arguments
        [ps, "-A", "-o", "pid=,ppid="], capture_output=True, text=True, check=True
    ).stdout
    children: dict[int, list[int]] = {}
    for line in table.splitlines():
        child, parent = (int(value) for value in line.split())
        children.setdefault(parent, []).append(child)
    found: list[int] = []
    pending = [pid]
    while pending:
        for child in children.get(pending.pop(), []):
            found.append(child)
            pending.append(child)
    return found


@contextmanager
def launched(
    home: Path,
    workers: int = 1,
    *,
    trusted: str | None = None,
    fail_startup: bool = False,
    kill_timeout: int = GRANIAN_WORKERS_KILL_TIMEOUT,
) -> Generator[Granian, None, None]:
    """Start Granian as ``qdash server start`` execs it, without waiting for it to serve."""
    (home / "granian_test_app.py").write_text(APP_MODULE)
    (home / "data.bin").write_bytes(FILE_BYTES)
    if fail_startup:
        (home / "fail-startup").touch()
    port = free_port()
    options = ServerOptions(
        server="granian", ui=False, port=port, workers=workers, forwarded_allow_ips=trusted
    )
    argv = granian_argv(options)
    argv[argv.index(GRANIAN_APP_FACTORY)] = "granian_test_app:create_granian_app"
    argv[argv.index("--workers-kill-timeout") + 1] = str(kill_timeout)
    ambient = {name: value for name, value in os.environ.items() if name != "FORWARDED_ALLOW_IPS"}
    env = granian_env(
        options,
        {
            **ambient,
            "PYTHONPATH": os.pathsep.join([str(home), os.environ.get("PYTHONPATH", "")]),
            "QDASH_TEST_HOME": str(home),
            # Either would break the requests below if it reached Granian.
            "GRANIAN_URL_PATH_PREFIX": "/api",
            "GRANIAN_INTERFACE": "wsgi",
        },
    )
    with (home / "granian.log").open("wb") as log:
        process = subprocess.Popen(  # noqa: S603 - the installed granian
            argv,
            executable=granian_executable(),
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    try:
        yield Granian(process, port, home, workers)
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
        process.wait(timeout=10)


@contextmanager
def serving(
    home: Path,
    workers: int = 1,
    *,
    trusted: str | None = None,
    kill_timeout: int = GRANIAN_WORKERS_KILL_TIMEOUT,
) -> Generator[Granian, None, None]:
    """Start Granian and wait until every worker has finished its startup."""
    with launched(home, workers, trusted=trusted, kill_timeout=kill_timeout) as granian:

        def ready() -> bool:
            if granian.process.poll() is not None:
                pytest.fail(f"granian exited:\n{granian.log()}")
            return len(granian.events("startup")) >= workers

        wait_for(ready, granian.log, 90)
        yield granian


def stop(granian: Granian, timeout: float = 20) -> int:
    """SIGTERM the main process alone, as a container runtime does, and return its status."""
    granian.process.send_signal(signal.SIGTERM)
    return granian.process.wait(timeout=timeout)


@pytest.fixture(scope="module", params=[1, 2], ids=["1-worker", "2-workers"])
def server(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[Granian]:
    with serving(tmp_path_factory.mktemp("granian"), cast("int", request.param)) as granian:
        yield granian


def test_the_api_answers_under_its_prefix(server: Granian) -> None:
    status, headers, _body = request(server.port, "/api/health")
    assert status == 200, server.log()
    assert re.fullmatch(r"\S+", headers["x-request-id"])
    assert re.search(r"\bapp;dur=[\d.]+", headers["server-timing"])

    status, headers, _body = request(server.port, "/api/health", {"X-Request-Id": "test-id"})
    assert (status, headers["x-request-id"]) == (200, "test-id")

    status, _headers, body = request(server.port, "/api/openapi.json")
    assert status == 200
    schema = json.loads(body)
    assert schema["servers"] == [{"url": "/api"}]
    assert "/auth/me" in schema["paths"]

    status, _headers, body = request(server.port, "/api/no-such-route")
    assert status == 404
    assert json.loads(body)["detail"]


def test_redirects_keep_one_api_prefix(server: Granian) -> None:
    status, headers, _body = request(server.port, "/api/auth/me/", {"Host": "localhost:5714"})
    assert status == 307
    assert headers["location"] == "http://localhost:5714/api/auth/me"


def test_a_trusted_peer_forwards_the_client_and_scheme(server: Granian) -> None:
    scope = json.loads(request(server.port, "/api/t/scope", SPOOFED)[2])
    assert (scope["scheme"], scope["client"]) == ("https", "203.0.113.7")
    assert scope["root_path"] == "/api"

    headers = {**SPOOFED, "Host": PUBLIC_HOST}
    location = request(server.port, "/api/auth/me/", headers)[1]["location"]
    assert location == f"https://{PUBLIC_HOST}/api/auth/me"


def test_a_file_download_is_complete(server: Granian) -> None:
    status, headers, body = request(server.port, "/api/t/file")
    assert status == 200
    assert headers["content-type"] == "application/x-qdash-test"
    assert headers["content-length"] == str(len(FILE_BYTES))
    assert headers["cache-control"] == "private, max-age=60"
    assert hashlib.sha256(body).digest() == hashlib.sha256(FILE_BYTES).digest()

    status, headers, body = request(server.port, "/api/t/file", {"Range": "bytes=100-299"})
    assert status == 206
    assert headers["content-range"] == f"bytes 100-299/{len(FILE_BYTES)}"
    assert body == FILE_BYTES[100:300]


def read_until(sock: socket.socket, marker: bytes, received: bytes = b"") -> bytes:
    while marker not in received:
        chunk = sock.recv(4096)
        assert chunk, f"connection closed before {marker!r}: {received!r}"
        received += chunk
    return received


@contextmanager
def open_stream(port: int) -> Generator[tuple[socket.socket, bytes], None, None]:
    """An SSE response whose first event has arrived, on a socket of its own."""
    with socket.create_connection(("127.0.0.1", port), timeout=15) as sock:
        sock.sendall(
            b"GET /api/t/stream HTTP/1.1\r\nHost: localhost\r\nAccept: text/event-stream\r\n"
            b"Accept-Encoding: gzip, zstd\r\n\r\n"
        )
        yield sock, read_until(sock, b"data: first\n\n")


def check_stream(granian: Granian, port: int) -> None:
    """Events arrive as they are sent, others are served meanwhile, and a disconnect ends it."""
    release = granian.home / "release"
    release.unlink(missing_ok=True)
    closed = len(granian.events("stream-closed"))
    with open_stream(port) as (sock, received):
        headers = received.split(b"\r\n\r\n", 1)[0].lower()
        assert b" 200 " in headers.split(b"\r\n", 1)[0] + b" "
        assert b"content-type: text/event-stream" in headers
        assert b"content-encoding" not in headers
        assert b"data: second" not in received

        assert request(port, "/api/health")[0] == 200
        assert len(granian.events("stream-closed")) == closed

        release.touch()
        read_until(sock, b"data: second\n\n", received)
    # The generator sends nothing more, so only the disconnect itself can end it.
    wait_for(lambda: len(granian.events("stream-closed")) == closed + 1, granian.log, 10)


def test_an_event_stream_is_not_buffered_and_ends_with_its_client(server: Granian) -> None:
    check_stream(server, server.port)


def test_each_worker_runs_the_lifespan(server: Granian) -> None:
    workers = server.events("startup")
    assert len(set(workers)) == len(workers) == server.workers
    assert server.process.pid not in workers
    assert set(workers) <= set(descendants(server.process.pid))
    assert json.loads(request(server.port, "/api/t/scope")[2])["pid"] in workers


@pytest.mark.parametrize("workers", [1, 2])
def test_sigterm_drains_requests_and_leaves_no_process(tmp_path: Path, workers: int) -> None:
    with serving(tmp_path, workers) as granian:
        started = granian.events("startup")
        processes = {granian.process.pid, *started, *descendants(granian.process.pid)}
        answers: list[tuple[int, dict[str, str], bytes]] = []
        client = threading.Thread(
            target=lambda: answers.append(request(granian.port, "/api/t/slow")), daemon=True
        )
        client.start()
        wait_for(lambda: bool(granian.events("slow")), granian.log, 10)

        assert stop(granian) == 0, granian.log()

        client.join(timeout=10)
        assert [(status, body) for status, _headers, body in answers] == [(200, b'"finished"')]
        assert sorted(granian.events("shutdown")) == sorted(started)
        wait_for(lambda: not any(map(pid_alive, processes)), granian.log, 10)


def test_a_stop_waits_for_an_open_stream_and_ends_with_its_client(tmp_path: Path) -> None:
    with serving(tmp_path) as granian:
        with open_stream(granian.port):
            granian.process.send_signal(signal.SIGTERM)
            with pytest.raises(subprocess.TimeoutExpired):
                granian.process.wait(timeout=2)
        assert granian.process.wait(timeout=20) == 0, granian.log()
        assert granian.events("shutdown") == granian.events("startup")


@pytest.mark.parametrize("workers", [1, 2])
def test_a_stop_is_bounded_while_a_client_keeps_its_stream(tmp_path: Path, workers: int) -> None:
    """The workers a stream holds are killed at the timeout, here shortened from 30 seconds."""
    with serving(tmp_path, workers, kill_timeout=2) as granian:
        processes = {granian.process.pid, *descendants(granian.process.pid)}
        with open_stream(granian.port):
            started = time.monotonic()
            stop(granian, timeout=20)
            elapsed = time.monotonic() - started
        assert 1.5 < elapsed < 10, granian.log()
        assert "refused to gracefully stop" in granian.log()
        wait_for(lambda: not any(map(pid_alive, processes)), granian.log, 10)


@pytest.mark.parametrize("workers", [1, 2])
def test_a_failed_startup_serves_nothing(tmp_path: Path, workers: int) -> None:
    with launched(tmp_path, workers, fail_startup=True) as granian:
        statuses: list[int] = []
        deadline = time.monotonic() + 90
        while granian.process.poll() is None:
            assert time.monotonic() < deadline, granian.log()
            # The main process listens before its workers start, so a request may be accepted
            # and then dropped.
            try:
                statuses.append(request(granian.port, "/api/health")[0])
            except (OSError, http.client.HTTPException):
                time.sleep(0.05)
        assert statuses == []
        assert granian.process.returncode != 0
        assert granian.events("startup") == []
        assert "no database" in granian.log()


def caddy_executable() -> str:
    """The Caddy to test with, or skip the test without one."""
    found = os.environ.get("CADDY_BIN") or shutil.which("caddy")
    if found is None:
        downloads = sorted(Path("~/.cache/qdash/caddy").expanduser().glob("*/*/caddy"))
        found = next((str(path) for path in reversed(downloads) if path.is_file()), None)
    if found is None:
        pytest.skip("Set CADDY_BIN or put caddy on PATH to run the proxy tests")
    return found


@contextmanager
def caddy(tmp_path: Path, api_port: int) -> Generator[int, None, None]:
    """Run the repository's Caddyfile.dev in front of the API; return its port."""
    port = free_port()
    env = {
        **os.environ,
        "QDASH_LISTEN_ADDR": f":{port}",
        "QDASH_LISTEN_HOST": "127.0.0.1",
        "QDASH_API_UPSTREAM": f"127.0.0.1:{api_port}",
        # Only /api is requested, so the other upstreams can stay closed.
        "QDASH_UI_UPSTREAM": f"127.0.0.1:{free_port()}",
        "QDASH_PREFECT_UPSTREAM": f"127.0.0.1:{free_port()}",
        "CLIENT_URL": f"https://{PUBLIC_HOST}",
        "XDG_CONFIG_HOME": str(tmp_path / "caddy-config"),
        "XDG_DATA_HOME": str(tmp_path / "caddy-data"),
    }
    log = tmp_path / "caddy.log"
    with log.open("wb") as output:
        process = subprocess.Popen(  # noqa: S603 - the Caddy named above
            [caddy_executable(), "run", "--config", str(CADDYFILE), "--adapter", "caddyfile"],
            env=env,
            stdout=output,
            stderr=subprocess.STDOUT,
        )

    def listening() -> bool:
        if process.poll() is not None:
            pytest.fail(f"caddy exited:\n{log.read_text()}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return True
        except OSError:
            return False

    try:
        wait_for(listening, log.read_text, 60)
        yield port
    finally:
        process.terminate()
        process.wait(timeout=10)


def served_scope(port: int, headers: dict[str, str]) -> dict[str, Any]:
    status, _headers, body = request(port, "/api/t/scope", headers)
    assert status == 200
    return cast("dict[str, Any]", json.loads(body))


def test_caddy_forwards_the_browser_scheme_prefix_and_streams(
    server: Granian, tmp_path: Path
) -> None:
    with caddy(tmp_path, server.port) as port:
        assert request(port, "/api/health")[0] == 200
        status, headers, _body = request(port, "/api/auth/me/", {"Host": PUBLIC_HOST})
        assert status == 307
        assert headers["location"] == f"https://{PUBLIC_HOST}/api/auth/me"

        # Caddy sets the headers itself: a client chooses neither its scheme nor its address.
        local = served_scope(port, {**SPOOFED, "Host": "localhost:5714"})
        assert (local["scheme"], local["client"]) == ("http", "127.0.0.1")
        assert local["root_path"] == "/api"

        check_stream(server, port)


def test_forwarded_headers_of_an_untrusted_peer_are_ignored(tmp_path: Path) -> None:
    """Loopback is not trusted here, so neither a direct client nor Caddy changes the scope."""
    with serving(tmp_path, trusted="192.0.2.1, 2001:db8::/32") as granian:
        scope = served_scope(granian.port, SPOOFED)
        assert (scope["scheme"], scope["client"]) == ("http", "127.0.0.1")
        headers = {**SPOOFED, "Host": PUBLIC_HOST}
        location = request(granian.port, "/api/auth/me/", headers)[1]["location"]
        assert location == f"http://{PUBLIC_HOST}/api/auth/me"


def test_sigterm_stops_granian_while_caddy_keeps_connections(tmp_path: Path) -> None:
    with serving(tmp_path) as granian, caddy(tmp_path, granian.port) as port:
        assert request(port, "/api/health")[0] == 200
        assert stop(granian) == 0, granian.log()
