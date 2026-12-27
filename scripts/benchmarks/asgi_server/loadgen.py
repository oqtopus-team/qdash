"""A closed-loop HTTP/1.1 keep-alive load generator in plain asyncio.

Each connection sends its next request as soon as the last response is complete. Connections are
spread over client processes, because one Python process saturates before a multi-worker server
does; every result carries the busiest client's CPU share, so saturation is visible. Responses
are parsed just enough to find their end, and the body is counted, not kept.
"""

from __future__ import annotations

import asyncio
import multiprocessing
import random
import re
import time
from array import array
from collections import Counter
from dataclasses import dataclass, field
from itertools import accumulate
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from multiprocessing.connection import Connection

DECK_SIZE = 4096
RECONNECT_DELAY = 0.05
START_DELAY = 0.3
TIMING_SAMPLE_EVERY = 10
SATURATED_CPU = 0.85
"""Above this CPU share of one core, a client process may be what limits the throughput."""

_LENGTH = re.compile(rb"\r\ncontent-length:[ \t]*(\d+)")
_TIMING = re.compile(rb"\r\nserver-timing:([^\r]*)")
_APP = re.compile(rb"app;dur=([\d.]+)")
_DB = re.compile(rb"db;dur=([\d.]+)")


class ProtocolError(ValueError):
    """The server sent something this client cannot read."""


class ResponseParser:
    """Finds the end of one response at a time in the bytes of a connection."""

    def __init__(self) -> None:
        self.status = 0
        self.keep_alive = True
        self.timing = b""
        self._buffer = bytearray()
        self._in_body = False
        self._chunked = False
        self._remaining = 0

    def feed(self, data: bytes) -> bool:
        """Take ``data``; True when it completes the response."""
        if not self._in_body:
            self._buffer += data
            end = self._buffer.find(b"\r\n\r\n")
            if end < 0:
                return False
            self._read_head(bytes(self._buffer[:end]))
            data = bytes(self._buffer[end + 4 :])
            self._buffer.clear()
            self._in_body = True
        complete = self._feed_chunks(data) if self._chunked else self._feed_length(len(data))
        if complete:
            self._in_body = False
        return complete

    def _read_head(self, head: bytes) -> None:
        if not head.startswith(b"HTTP/1.1 "):
            raise ProtocolError(f"unexpected response {head[:40]!r}")
        self.status = int(head[9:12])
        lower = head.lower()
        self.keep_alive = b"\r\nconnection: close" not in lower
        timing = _TIMING.search(lower)
        self.timing = timing.group(1) if timing else b""
        self._chunked = b"\r\ntransfer-encoding: chunked" in lower
        length = _LENGTH.search(lower)
        if self.status in {204, 304}:
            self._chunked, self._remaining = False, 0
        elif length is not None:
            self._remaining = int(length.group(1))
        elif self._chunked:
            self._remaining = -1
        else:
            raise ProtocolError("the response has neither Content-Length nor chunks")

    def _feed_length(self, received: int) -> bool:
        self._remaining -= received
        if self._remaining < 0:
            raise ProtocolError("the body is longer than its Content-Length")
        return self._remaining == 0

    def _feed_chunks(self, data: bytes) -> bool:
        # _remaining: bytes left of the current chunk with its CRLF, or -1 before a size line.
        self._buffer += data
        while True:
            if self._remaining < 0:
                end = self._buffer.find(b"\r\n")
                if end < 0:
                    return False
                size = int(self._buffer[:end].split(b";", 1)[0], 16)
                if size == 0:
                    if len(self._buffer) < end + 4:
                        return False
                    if self._buffer[end:] != b"\r\n\r\n":
                        raise ProtocolError("trailers are not supported")
                    self._buffer.clear()
                    return True
                del self._buffer[: end + 2]
                self._remaining = size + 2
            taken = min(self._remaining, len(self._buffer))
            del self._buffer[:taken]
            self._remaining -= taken
            if self._remaining > 0:
                return False
            self._remaining = -1


@dataclass(frozen=True)
class Load:
    """One measurement of one client process."""

    host: str
    port: int
    requests: tuple[tuple[str, bytes, float], ...]
    """Name, the whole request as sent, and weight."""
    connections: int
    warmup: float
    duration: float
    timeout: float
    seed: int


@dataclass
class Tally:
    """What one client process, or all of them, counted during the measured window."""

    latencies: dict[str, array[float]] = field(default_factory=dict)
    """Seconds from sending a request to the last byte of its 200 response, by request name."""
    statuses: Counter[int] = field(default_factory=Counter)
    errors: Counter[str] = field(default_factory=Counter)
    warmup_failures: int = 0
    received: int = 0
    app_ms: array[float] = field(default_factory=lambda: array("d"))
    db_ms: array[float] = field(default_factory=lambda: array("d"))
    client_cpu: float = 0.0

    def merge(self, other: Tally) -> None:
        for name, values in other.latencies.items():
            self.latencies.setdefault(name, array("d")).extend(values)
        self.statuses += other.statuses
        self.errors += other.errors
        self.warmup_failures += other.warmup_failures
        self.received += other.received
        self.app_ms.extend(other.app_ms)
        self.db_ms.extend(other.db_ms)
        self.client_cpu = max(self.client_cpu, other.client_cpu)


class _Client:
    def __init__(self, load: Load, starts_at: float) -> None:
        self.load = load
        self.window = (starts_at + load.warmup, starts_at + load.warmup + load.duration)
        self.tally = Tally({name: array("d") for name, _request, _weight in load.requests})
        # The same seed deals every server the same sequence of requests.
        rng = random.Random(load.seed)  # noqa: S311 - reproducible, not secret
        weights = list(accumulate(weight for _name, _request, weight in load.requests))
        self.deck = rng.choices(load.requests, cum_weights=weights, k=DECK_SIZE)
        self.stopping = False
        self.connections: set[_Connection] = set()
        self.opening: set[asyncio.Task[None]] = set()

    def measured(self) -> bool:
        return self.window[0] <= time.monotonic() < self.window[1]

    def fail(self, reason: str) -> None:
        if self.measured():
            self.tally.errors[reason] += 1
        elif not self.stopping:
            self.tally.warmup_failures += 1

    def open(self, offset: int, delay: float = 0) -> None:
        if not self.stopping:
            task = asyncio.get_running_loop().create_task(self._open(offset, delay))
            self.opening.add(task)
            task.add_done_callback(self.opening.discard)

    async def _open(self, offset: int, delay: float) -> None:
        await asyncio.sleep(delay)
        try:
            await asyncio.wait_for(
                asyncio.get_running_loop().create_connection(
                    lambda: _Connection(self, offset), self.load.host, self.load.port
                ),
                self.load.timeout,
            )
        except (OSError, TimeoutError):
            self.fail("connect")
            self.open(offset, RECONNECT_DELAY)

    async def run(self, starts_at: float) -> Tally:
        await asyncio.sleep(max(0, starts_at - time.monotonic()))
        for index in range(self.load.connections):
            self.open(index * DECK_SIZE // self.load.connections)
        await self._until(self.window[0])
        cpu = time.process_time()
        await self._until(self.window[1])
        self.tally.client_cpu = (time.process_time() - cpu) / self.load.duration
        self.stopping = True
        for task in self.opening:
            task.cancel()
        for connection in list(self.connections):
            connection.transport.abort()
        await asyncio.sleep(0)
        return self.tally

    async def _until(self, moment: float) -> None:
        """Wait for ``moment``, ending requests that take longer than the timeout."""
        while (left := moment - time.monotonic()) > 0:
            await asyncio.sleep(min(left, 0.25))
            oldest = time.monotonic() - self.load.timeout
            for connection in list(self.connections):
                if connection.sent_at < oldest:
                    connection.fail("timeout")


class _Connection(asyncio.Protocol):
    def __init__(self, client: _Client, offset: int) -> None:
        self.client = client
        self.offset = offset
        self.parser = ResponseParser()
        self.name = ""
        self.sent_at = 0.0
        self.waiting = False
        self.completed = 0
        self.transport = cast("asyncio.Transport", None)

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = cast("asyncio.Transport", transport)
        self.client.connections.add(self)
        self.send()

    def send(self) -> None:
        self.name, request, _weight = self.client.deck[self.offset % DECK_SIZE]
        self.offset += 1
        self.waiting = True
        self.sent_at = time.monotonic()
        self.transport.write(request)

    def data_received(self, data: bytes) -> None:
        client = self.client
        if client.stopping:
            return
        now = time.monotonic()
        measured = client.window[0] <= now < client.window[1]
        if measured:
            client.tally.received += len(data)
        try:
            complete = self.waiting and self.parser.feed(data)
        except ValueError:
            self.fail("protocol")
            return
        if not complete:
            return
        self.waiting = False
        self.record(now, measured=measured)
        if self.parser.keep_alive:
            self.send()
        else:
            self.transport.close()

    def record(self, now: float, *, measured: bool) -> None:
        tally, parser = self.client.tally, self.parser
        if not measured:
            if parser.status != 200:
                tally.warmup_failures += 1
            return
        tally.statuses[parser.status] += 1
        if parser.status != 200:
            return
        tally.latencies[self.name].append(now - self.sent_at)
        self.completed += 1
        if self.completed % TIMING_SAMPLE_EVERY == 1:
            app, db = _APP.search(parser.timing), _DB.search(parser.timing)
            if app is not None and db is not None:
                tally.app_ms.append(float(app.group(1)))
                tally.db_ms.append(float(db.group(1)))

    def fail(self, reason: str) -> None:
        self.waiting = False
        self.client.fail(reason)
        self.transport.abort()

    def connection_lost(self, exc: Exception | None) -> None:
        self.client.connections.discard(self)
        if self.waiting:
            self.waiting = False
            self.client.fail("disconnect")
        self.client.open(self.offset)


def _client_process(load: Load, pipe: Connection) -> None:
    try:
        import uvloop

        new_loop: Any = uvloop.new_event_loop
    except ImportError:
        new_loop = asyncio.new_event_loop
    pipe.send("ready")
    starts_at: float = pipe.recv()
    client = _Client(load, starts_at)
    with asyncio.Runner(loop_factory=new_loop) as runner:
        pipe.send(runner.run(client.run(starts_at)))


def encode_request(host: str, port: int, path: str, headers: dict[str, str]) -> bytes:
    lines = [f"GET {path} HTTP/1.1", f"Host: {host}:{port}", "Accept: */*"]
    lines += [f"{name}: {value}" for name, value in headers.items()]
    return ("\r\n".join(lines) + "\r\n\r\n").encode("ascii")


def run_load(
    port: int,
    requests: Sequence[dict[str, Any]],
    headers: dict[str, str],
    *,
    connections: int,
    warmup: float,
    duration: float,
    processes: int,
    timeout: float,
    seed: int,
    observe: Callable[[float], Any] | None = None,
) -> tuple[Tally, Any]:
    """Load the server and return the merged tally and what ``observe(duration)`` returned.

    ``observe`` runs in this process during the measured window and should take that long.
    """
    host = "127.0.0.1"
    encoded = tuple(
        (item["name"], encode_request(host, port, item["path"], headers), float(item["weight"]))
        for item in requests
    )
    processes = min(processes, connections)
    context = multiprocessing.get_context("spawn")
    clients = []
    try:
        for index in range(processes):
            share = connections // processes + (index < connections % processes)
            load = Load(host, port, encoded, share, warmup, duration, timeout, seed + index)
            pipe, child = context.Pipe()
            process = context.Process(target=_client_process, args=(load, child), daemon=True)
            process.start()
            child.close()
            clients.append((process, pipe))
        for _process, pipe in clients:
            pipe.recv()
        starts_at = time.monotonic() + START_DELAY
        for _process, pipe in clients:
            pipe.send(starts_at)
        time.sleep(max(0, starts_at + warmup - time.monotonic()))
        observed = observe(duration) if observe is not None else None
        merged = Tally()
        for _process, pipe in clients:
            merged.merge(pipe.recv())
    except BaseException:
        # Interrupted: their results have no reader any more.
        for process, _pipe in clients:
            process.kill()
        raise
    finally:
        for process, pipe in clients:
            pipe.close()
            process.join(timeout=5)
            if process.is_alive():
                process.kill()
                process.join()
    return merged, observed
