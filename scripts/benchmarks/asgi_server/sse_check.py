"""Measures event streams: first event, delivery, cancellation, and what others notice."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from loadgen import encode_request, run_load
from report import percentile, percentiles_ms, summarize
from sse_app import STREAM_PATH

if TYPE_CHECKING:
    from pathlib import Path

ENDLESS = 1_000_000
FINITE_EVENTS = 20
CANCEL_TIMEOUT = 10.0
PROBE_CONNECTIONS = 4
WARMUP_ROUNDS = 3


@dataclass
class Stream:
    """One open stream and when its events arrived."""

    reader: asyncio.StreamReader
    writer: asyncio.StreamWriter
    first_event: float
    arrivals: list[float] = field(default_factory=list)
    delays: list[float] = field(default_factory=list)
    finished: bool = False

    async def read(self) -> None:
        """Note each event until the terminating chunk or the end of the connection."""
        while line := await self.reader.readline():
            if line.startswith(b"data: "):
                now = time.time()
                self.arrivals.append(now)
                self.delays.append(now - float(line.split()[2]))
            elif line == b"0\r\n":
                self.finished = True
                return


async def _open(port: int, headers: dict[str, str], count: int, interval: float) -> Stream:
    path = f"/api{STREAM_PATH}?count={count}&interval={interval}"
    started = time.monotonic()
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(encode_request("127.0.0.1", port, path, headers))
    head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 30)
    if not head.startswith(b"HTTP/1.1 200 ") or b"content-encoding" in head.lower():
        raise RuntimeError(f"unexpected stream response: {head!r}")
    line = b""
    while not line.startswith(b"data: "):
        line = await asyncio.wait_for(reader.readline(), 30)
        if not line:
            raise RuntimeError("the stream ended before its first event")
    return Stream(reader, writer, time.monotonic() - started)


def _outcomes(events: Path, outcome: str) -> int:
    return events.read_text(encoding="utf-8").split().count(outcome)


async def _measure(
    port: int,
    headers: dict[str, str],
    probes: dict[str, dict[str, Any]],
    events: Path,
    *,
    streams: int,
    interval: float,
    seconds: float,
    seed: int,
) -> dict[str, Any]:
    async def probe() -> dict[str, Any]:
        results = {}
        for name, request in probes.items():
            tally, _none = await asyncio.to_thread(
                run_load,
                port,
                [request],
                headers,
                connections=PROBE_CONNECTIONS,
                warmup=0.5,
                duration=seconds,
                processes=1,
                timeout=10,
                seed=seed,
            )
            results[name] = summarize(tally, seconds)
        return results

    # The first streams of a worker pay for building the route, which is not what is compared.
    for _ in range(WARMUP_ROUNDS):
        warm = await asyncio.gather(*(_open(port, headers, 1, interval) for _ in range(streams)))
        for stream in warm:
            stream.writer.close()
    alone = await probe()
    opened = await asyncio.gather(
        *(_open(port, headers, ENDLESS, interval) for _ in range(streams))
    )
    readers = [asyncio.create_task(stream.read()) for stream in opened]
    beside = await probe()
    dropped = sum(reader.done() for reader in readers)

    cancelled_before = _outcomes(events, "cancelled")
    closed_at = time.monotonic()
    for reader, stream in zip(readers, opened, strict=True):
        reader.cancel()
        stream.writer.close()
    while (cancelled := _outcomes(events, "cancelled") - cancelled_before) < streams:
        if time.monotonic() - closed_at > CANCEL_TIMEOUT:
            break
        await asyncio.sleep(0.005)
    cancel_seconds = time.monotonic() - closed_at
    await asyncio.gather(*readers, return_exceptions=True)

    finite = await _open(port, headers, FINITE_EVENTS, interval)
    await asyncio.wait_for(finite.read(), 30 + FINITE_EVENTS * interval)
    finite.writer.close()
    complete = finite.finished and len(finite.arrivals) == FINITE_EVENTS - 1

    gaps = [
        later - earlier
        for stream in opened
        for earlier, later in zip(stream.arrivals, stream.arrivals[1:], strict=False)
    ]
    delays = [delay for stream in opened for delay in stream.delays]
    failed_probes = sum(result["failed"] for result in (*alone.values(), *beside.values()))
    # An event held back until the next one is written arrives a whole interval late.
    incremental = bool(delays) and percentile(sorted(delays), 0.95) < interval / 2
    return {
        "streams": streams,
        "interval_ms": interval * 1000,
        "first_event_ms": percentiles_ms([stream.first_event for stream in opened]),
        "delivery_ms": percentiles_ms(delays),
        "gap_ms": percentiles_ms(gaps),
        "events": len(delays),
        "incremental": incremental,
        "dropped": dropped,
        "cancelled": cancelled,
        "cancel_ms": round(cancel_seconds * 1000, 1),
        "finite_stream_complete": complete,
        "without_streams": alone,
        "with_streams": beside,
        "ok": incremental
        and complete
        and dropped == 0
        and cancelled == streams
        and failed_probes == 0,
    }


def measure_streams(port: int, headers: dict[str, str], **options: Any) -> dict[str, Any]:
    """Run the check against the server on ``port``; see :func:`_measure`."""
    return asyncio.run(_measure(port, headers, **options))
