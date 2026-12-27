"""The ASGI server benchmark: its HTTP client, statistics, plan, and safety checks."""

import asyncio
import json
import sys
import threading
from array import array
from collections import Counter
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from typing_extensions import override

BENCHMARK = Path(__file__).resolve().parents[2] / "scripts/benchmarks/asgi_server"
MODULES = ("loadgen", "report", "run_benchmark", "seed", "servers")


@pytest.fixture
def bench(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """The benchmark's modules, which import each other as scripts do."""
    import importlib
    from types import SimpleNamespace

    monkeypatch.syspath_prepend(str(BENCHMARK))
    yield SimpleNamespace(**{name: importlib.import_module(name) for name in MODULES})
    for name in MODULES:
        sys.modules.pop(name, None)


FIXED = (
    b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\n"
    b'Server-Timing: app;dur=1.5, db;dur=0.5;desc="queries=2"\r\n\r\nhello'
)
CHUNKED = (
    b"HTTP/1.1 200 OK\r\ntransfer-encoding: chunked\r\n\r\n"
    b"5\r\nhello\r\n10\r\n0\r\n\r\n0123456789a\r\n0\r\n\r\n"
)


@pytest.mark.parametrize("response", [FIXED, CHUNKED], ids=["length", "chunked"])
@pytest.mark.parametrize("size", [1, 3, 7, 1000])
def test_the_parser_finds_the_end_wherever_the_bytes_are_split(
    bench: Any, response: bytes, size: int
) -> None:
    parser = bench.loadgen.ResponseParser()
    for _ in range(2):  # a kept-alive connection carries one after another
        parts = [response[at : at + size] for at in range(0, len(response), size)]
        assert [parser.feed(part) for part in parts] == [False] * (len(parts) - 1) + [True]
        assert parser.status == 200
        assert parser.keep_alive


def test_the_parser_reads_errors_and_closing_connections(bench: Any) -> None:
    parser = bench.loadgen.ResponseParser()
    assert parser.feed(b"HTTP/1.1 503 Busy\r\nConnection: close\r\nContent-Length: 0\r\n\r\n")
    assert (parser.status, parser.keep_alive) == (503, False)
    assert parser.feed(b"HTTP/1.1 204 No Content\r\n\r\n")


@pytest.mark.parametrize(
    "response",
    [
        b"HTTP/1.1 200 OK\r\n\r\nunbounded",
        b"HTTP/1.1 200 OK\r\nContent-Length: 1\r\n\r\ntoo long",
        b"garbage\r\n\r\n",
    ],
)
def test_the_parser_refuses_what_it_cannot_count(bench: Any, response: bytes) -> None:
    with pytest.raises(bench.loadgen.ProtocolError):
        bench.loadgen.ResponseParser().feed(response)


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    @override
    def log_message(self, format: str, *args: Any) -> None:
        """Keep the requests out of the test output."""

    def do_GET(self) -> None:
        if self.path == "/hang":
            threading.Event().wait(3)
        status = 200 if self.path == "/ok" else 500
        self.send_response(status)
        self.send_header("Content-Length", "2")
        self.send_header("Server-Timing", 'app;dur=2.0, db;dur=1.0;desc="queries=1"')
        self.end_headers()
        self.wfile.write(b"ok")


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    @override
    def handle_error(self, request: Any, client_address: Any) -> None:
        """The client aborts its connections at the end of a measurement."""
        if not isinstance(sys.exc_info()[1], ConnectionError):
            super().handle_error(request, client_address)


@pytest.fixture
def http_port() -> Iterator[int]:
    server = _Server(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_port
    server.shutdown()
    server.server_close()


def _load(bench: Any, port: int, path: str, *, timeout: float = 5) -> Any:
    import time

    request = bench.loadgen.encode_request("127.0.0.1", port, path, {})
    load = bench.loadgen.Load("127.0.0.1", port, (("one", request, 1.0),), 2, 0.1, 0.6, timeout, 1)
    starts_at = time.monotonic()
    return asyncio.run(bench.loadgen._Client(load, starts_at).run(starts_at))


def test_successes_are_timed_and_server_timing_is_sampled(bench: Any, http_port: int) -> None:
    result = bench.report.summarize(_load(bench, http_port, "/ok"), 0.6)
    assert result["requests"] > 0
    assert result["failed"] == 0
    assert result["statuses"] == {"200": result["requests"]}
    assert result["latency_ms"]["p50"] > 0
    assert result["server_timing_ms"]["app"]["p50"] == 2.0
    assert result["server_timing_ms"]["db"]["p50"] == 1.0


def test_error_responses_are_failures_without_a_latency(bench: Any, http_port: int) -> None:
    result = bench.report.summarize(_load(bench, http_port, "/broken"), 0.6)
    assert result["requests"] == 0
    assert result["failed"] > 0
    assert result["error_rate"] == 1.0
    assert result["latency_ms"]["p95"] is None


def test_a_hanging_request_is_a_timeout(bench: Any, http_port: int) -> None:
    tally = _load(bench, http_port, "/hang", timeout=0.2)
    assert tally.errors["timeout"] > 0
    assert not tally.statuses


def test_a_closed_port_is_counted_not_raised(bench: Any) -> None:
    from qdash.runtime.processes import free_port

    assert _load(bench, free_port(), "/ok").errors["connect"] > 0


def test_percentiles_use_the_nearest_rank(bench: Any) -> None:
    values = [number / 1000 for number in range(1, 101)]
    assert bench.report.percentiles_ms(reversed(values)) == {
        "p50": 50, "p95": 95, "p99": 99, "max": 100,
    }  # fmt: skip
    assert bench.report.percentiles_ms([0.0])["p50"] == 0
    assert bench.report.percentiles_ms([])["p50"] is None


def test_tallies_of_client_processes_add_up(bench: Any) -> None:
    tally = bench.loadgen.Tally
    merged = tally()
    merged.merge(tally({"a": array("d", [1.0])}, Counter({200: 1}), client_cpu=0.2))
    merged.merge(tally({"a": array("d", [2.0])}, Counter({200: 1, 500: 1}), client_cpu=0.9))
    assert list(merged.latencies["a"]) == [1.0, 2.0]
    assert merged.statuses == {200: 2, 500: 1}
    result = bench.report.summarize(merged, 1.0)
    assert (result["failed"], result["client_saturated"]) == (1, True)


@pytest.mark.parametrize(
    ("text", "seconds"),
    [("0:01.50", 1.5), ("12:03.25", 723.25), ("01:00:02", 3602), ("2-01:00:00", 176400)],
)
def test_ps_cpu_times_of_macos_and_linux(bench: Any, text: str, seconds: float) -> None:
    assert bench.servers.parse_cpu_time(text) == seconds


def test_the_plan_is_random_but_repeatable_and_complete(bench: Any) -> None:
    def plan(seed: int) -> list[Any]:
        argv = ["--output-dir", "x", "--repeats", "2", "--concurrency", "8,1", "--seed", str(seed)]
        return bench.run_benchmark.plan_blocks(bench.run_benchmark.parse_args(argv))

    blocks = plan(1)
    assert blocks == plan(1)
    assert blocks != plan(2)
    http = [block for block in blocks if block.kind == "http"]
    assert len(http) == 2 * 6 * 2
    assert len({(b.repeat, b.server, b.topology) for b in http}) == len(http)
    assert all(len(set(block.cells)) == 6 * 2 for block in http)
    assert [block.repeat for block in blocks] == sorted(block.repeat for block in blocks)


@pytest.mark.parametrize(
    "argv",
    [["--servers", "hypercorn"], ["--concurrency", "0"], ["--duration", "0"], ["--repeats", "0"]],
)
def test_unusable_options_are_refused(bench: Any, argv: list[str]) -> None:
    with pytest.raises(SystemExit):
        bench.run_benchmark.parse_args(["--output-dir", "x", *argv])


@pytest.mark.parametrize(
    ("host", "name"),
    [
        ("mongo", "qdash_bench_asgi"),
        ("127.0.0.1.example.com", "qdash_bench_asgi"),
        ("127.0.0.1", "qdash"),
        ("127.0.0.1", "qdash_benchmark"),
        (None, "qdash_bench_asgi"),
        ("127.0.0.1", None),
    ],
)
def test_another_database_is_refused_before_connecting(
    bench: Any, monkeypatch: pytest.MonkeyPatch, host: str | None, name: str | None
) -> None:
    connected: list[bool] = []
    monkeypatch.setattr("qdash.api.db.session.init_db", lambda: connected.append(True))
    for variable, value in (("MONGO_HOST", host), ("MONGO_DB_NAME", name)):
        monkeypatch.delenv(variable, raising=False)
        if value is not None:
            monkeypatch.setenv(variable, value)
    with pytest.raises(bench.seed.BenchmarkSetupError, match="refusing to seed"):
        bench.seed.seed_database(bench.seed.SeedSpec())
    assert connected == []


def test_a_database_with_users_is_refused_after_connecting(
    bench: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    connected: list[bool] = []
    monkeypatch.setattr("qdash.api.db.session.init_db", lambda: connected.append(True))
    monkeypatch.setattr("qdash.repository.user.MongoUserRepository.count", lambda _self: 1)
    monkeypatch.setenv("MONGO_HOST", "127.0.0.1")
    monkeypatch.setenv("MONGO_DB_NAME", bench.seed.DB_NAME)
    with pytest.raises(bench.seed.BenchmarkSetupError, match="already has users"):
        bench.seed.seed_database(bench.seed.SeedSpec())
    assert connected == [True]


def test_the_newest_downloaded_binary_is_used(
    bench: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    monkeypatch.delenv("CADDY_BIN", raising=False)
    for version in ("2.9.1", "2.11.9"):
        path = tmp_path / "qdash/caddy" / version / "any/caddy"
        path.parent.mkdir(parents=True)
        path.write_text("")
        path.chmod(0o755)
    assert "2.11.9" in str(bench.seed.find_binary("caddy", "CADDY_BIN"))
    monkeypatch.setenv("CADDY_BIN", str(tmp_path / "missing"))
    with pytest.raises(bench.seed.BenchmarkSetupError, match="CADDY_BIN"):
        bench.seed.find_binary("caddy", "CADDY_BIN")


def test_servers_inherit_no_setting_of_the_user(
    bench: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from qdash.runtime.local.mongo import MongoCredentials

    monkeypatch.setenv("QDASH_ADMIN_PASSWORD", "mine")
    monkeypatch.setenv("MONGO_HOST", "production")
    mongo = bench.seed.MongoInstance(27099, 1, "9.0.8", MongoCredentials("bench", "generated"))
    env = bench.seed.service_environment(tmp_path, mongo)
    assert "QDASH_ADMIN_PASSWORD" not in env
    assert (env["MONGO_HOST"], env["MONGO_DB_NAME"]) == ("127.0.0.1", "qdash_bench_asgi")
    assert env["HOME"].startswith(str(tmp_path))


def test_every_workload_names_get_routes_of_the_api(bench: Any) -> None:
    loads = bench.seed.workloads(bench.seed.SeedSpec(), ["20260101-000"], ["a.png"], ["a.json"])
    assert tuple(loads) == bench.run_benchmark.WORKLOADS
    assert all(item["path"].startswith("/api/") for load in loads.values() for item in load)
    assert "{" not in json.dumps([item["path"] for load in loads.values() for item in load])
    assert sum(item["weight"] for item in loads["mixed"]) == pytest.approx(1)
