#!/usr/bin/env python3
"""Compare the ASGI servers that can run the QDash API, on a disposable database.

    uv run python scripts/benchmarks/asgi_server/run_benchmark.py --output-dir /tmp/qdash-bench

See README.md in this directory for the matrix, the output, and what the numbers do not show.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import random
import signal
import sys
import tempfile
import time
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

from loadgen import run_load
from report import SCHEMA_VERSION, environment, markdown, summarize
from seed import (
    BenchmarkSetupError,
    SeedSpec,
    add_seed_arguments,
    disposable_mongod,
    find_binary,
    prepare_database,
    say,
    service_environment,
)
from servers import SERVERS, TOPOLOGIES, observe_usage, serving

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

WORKLOADS = ("health", "chips", "task_results", "execution", "artifact", "mixed")


@dataclass(frozen=True)
class Block:
    """One start of one server, and the cells measured on it in this order."""

    kind: str
    repeat: int
    server: str
    topology: str
    cells: tuple[tuple[str, int], ...]
    """Workload and connections; empty for the stream check."""


def plan_blocks(args: argparse.Namespace) -> list[Block]:
    """Every block of the run, shuffled by ``--seed`` within each repeat."""
    rng = random.Random(args.seed)  # noqa: S311 - a reproducible order
    blocks: list[Block] = []
    for repeat in range(1, args.repeats + 1):
        round_: list[Block] = []
        for server in args.servers:
            for topology in args.topologies:
                if args.mode in {"all", "http"}:
                    cells = [
                        (load, number) for load in args.workloads for number in args.concurrency
                    ]
                    rng.shuffle(cells)
                    round_.append(Block("http", repeat, server, topology, tuple(cells)))
                if args.mode in {"all", "sse"}:
                    round_.append(Block("sse", repeat, server, topology, ()))
        rng.shuffle(round_)
        blocks += round_
    return blocks


class Benchmark:
    """The state of a run; every finished block is saved."""

    def __init__(self, args: argparse.Namespace, directory: Path) -> None:
        self.args = args
        self.directory = directory
        self.bodies: dict[str, tuple[str, str]] = {}
        self.env: dict[str, str] = {}
        self.manifest: dict[str, Any] = {}
        self.record: dict[str, Any] = {}
        self.stem = ""
        self.mongod_pid = 0

    def prepare(self, mongod_version: str, mongod_pid: int, spec: SeedSpec) -> None:
        self.mongod_pid = mongod_pid
        self.manifest = prepare_database(self.directory, self.env, spec)
        caddy = str(find_binary("caddy", "CADDY_BIN")) if "caddy" in self.args.topologies else None
        started = datetime.now(UTC)
        metadata = environment(mongod_version, caddy)
        self.stem = f"asgi-benchmark-{started:%Y%m%dT%H%M%SZ}-{metadata['git_sha'][:7]}"
        self.record = {
            "schema_version": SCHEMA_VERSION,
            "started_at": started.isoformat(timespec="seconds"),
            "complete": False,
            "environment": metadata,
            "settings": {
                name: getattr(self.args, name)
                for name in (
                    "mode",
                    "servers",
                    "topologies",
                    "workloads",
                    "concurrency",
                    "warmup",
                    "duration",
                    "repeats",
                    "timeout",
                    "client_processes",
                    "sse_streams",
                    "sse_interval",
                    "seed",
                )
            },
            "server_configs": {name: asdict(SERVERS[name]) for name in self.args.servers},
            "seed_spec": self.manifest["spec"],
            "counts": self.manifest["counts"],
            "workload_requests": {
                name: self.manifest["workloads"][name] for name in self.args.workloads
            },
            "run_order": [],
            "runs": [],
            "sse": [],
            "body_mismatches": [],
        }

    def preflight(self, port: int, label: str, requests: Sequence[dict[str, Any]]) -> None:
        """Require a 200 for every distinct request, and compare its body between servers."""
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
        try:
            for path in dict.fromkeys(request["path"] for request in requests):
                connection.request("GET", path, headers=self.manifest["headers"])
                response = connection.getresponse()
                body = response.read()
                if response.status != 200:
                    raise BenchmarkSetupError(
                        f"{label}: GET {path} answered {response.status}: {body[:300]!r}"
                    )
                digest = hashlib.sha256(body).hexdigest()
                expected, first = self.bodies.setdefault(path, (digest, label))
                if digest != expected:
                    mismatch = f"GET {path} differs between {first} and {label}"
                    if mismatch not in self.record["body_mismatches"]:
                        self.record["body_mismatches"].append(mismatch)
        finally:
            connection.close()

    def run_block(self, block: Block) -> None:
        config, label = SERVERS[block.server], f"{block.server}/{block.topology}"
        where = {"server": block.server, "topology": block.topology, "repeat": block.repeat}
        self.record["run_order"].append(asdict(block))
        env, events = self.env, self.directory / "stream-events"
        if block.kind == "sse":
            events.write_text("", encoding="utf-8")
            env = {**env, "QDASH_BENCH_EVENTS": str(events)}
        workloads = self.manifest["workloads"]
        started = time.monotonic()
        with serving(
            config, block.topology, self.directory, env, sse=block.kind == "sse"
        ) as server:
            startup = round(time.monotonic() - started, 2)
            if block.kind == "sse":
                from sse_check import measure_streams

                read = workloads["task_results"][0]
                probes = {"health": workloads["health"][0], "read": read}
                self.preflight(server.port, label, list(probes.values()))
                result = measure_streams(
                    server.port,
                    self.manifest["headers"],
                    probes=probes,
                    events=events,
                    streams=self.args.sse_streams,
                    interval=self.args.sse_interval,
                    seconds=self.args.duration,
                    seed=self.args.seed,
                )
                self.record["sse"].append({**where, "result": result})
                say(f"{label} streams: {'ok' if result['ok'] else 'FAILED'}")
                return
            used = [request for name, _ in block.cells for request in workloads[name]]
            self.preflight(server.port, label, used)
            trees = {**server.pids, "mongod": self.mongod_pid}
            for workload, concurrency in block.cells:
                tally, usage = run_load(
                    server.port,
                    workloads[workload],
                    self.manifest["headers"],
                    connections=concurrency,
                    warmup=self.args.warmup,
                    duration=self.args.duration,
                    processes=self.args.client_processes,
                    timeout=self.args.timeout,
                    seed=self.args.seed,
                    observe=partial(observe_usage, trees),
                )
                result = summarize(tally, self.args.duration)
                self.record["runs"].append(
                    {
                        **where,
                        "workload": workload,
                        "concurrency": concurrency,
                        "startup_seconds": startup,
                        "result": result,
                        "usage": usage,
                    }
                )
                say(
                    f"{label} {workload} c={concurrency}: {result['rps']:,.0f} rps, "
                    f"p95 {result['latency_ms']['p95']} ms, {result['failed']} failed"
                )

    def save(self) -> tuple[Path, Path]:
        output: Path = self.args.output_dir
        output.mkdir(parents=True, exist_ok=True)
        paths = output / f"{self.stem}.json", output / f"{self.stem}.md"
        for path, text in zip(
            paths, (json.dumps(self.record, indent=2) + "\n", markdown(self.record)), strict=True
        ):
            temporary = path.with_suffix(path.suffix + ".tmp")
            temporary.write_text(text, encoding="utf-8")
            temporary.replace(path)
        return paths

    def problems(self) -> list[str]:
        found = [
            f"{run['server']}/{run['topology']} {run['workload']} c={run['concurrency']}: "
            f"{run['result']['failed']} failed requests, {run['result']['requests']} successful"
            for run in self.record["runs"]
            if run["result"]["failed"] or not run["result"]["requests"]
        ]
        found += [
            f"{run['server']}/{run['topology']}: the stream check failed"
            for run in self.record["sse"]
            if not run["result"]["ok"]
        ]
        return [*found, *self.record["body_mismatches"]]


def _choices(known: Sequence[str]) -> Callable[[str], list[str]]:
    def parse(text: str) -> list[str]:
        names = list(dict.fromkeys(name.strip() for name in text.split(",")))
        unknown = [name for name in names if name not in known]
        if unknown:
            raise argparse.ArgumentTypeError(
                f"unknown {', '.join(map(repr, unknown))}; choose from {', '.join(known)}"
            )
        return names

    return parse


def _counts(text: str) -> list[int]:
    try:
        numbers = sorted({int(part) for part in text.split(",")})
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"not a list of integers: {text!r}") from exc
    if numbers[0] < 1:
        raise argparse.ArgumentTypeError("concurrency must be at least 1")
    return numbers


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(__doc__ or "").split("\n\n", 1)[0],
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    lists = (("servers", tuple(SERVERS)), ("topologies", TOPOLOGIES), ("workloads", WORKLOADS))
    for name, known in lists:
        parser.add_argument(
            f"--{name}", type=_choices(known), default=",".join(known), help="comma-separated"
        )
    parser.add_argument("--mode", choices=("all", "http", "sse"), default="all")
    parser.add_argument("--concurrency", type=_counts, default="1,8,32", help="connections")
    parser.add_argument("--warmup", type=float, default=15, help="seconds before each measurement")
    parser.add_argument("--duration", type=float, default=60, help="measured seconds")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--timeout", type=float, default=30, help="seconds per request")
    parser.add_argument("--client-processes", type=int, default=4)
    parser.add_argument("--sse-streams", type=int, default=20)
    parser.add_argument("--sse-interval", type=float, default=0.1, help="seconds between events")
    parser.add_argument("--seed", type=int, default=1, help="of the run order and the data")
    parser.add_argument("--output-dir", type=Path, required=True)
    add_seed_arguments(parser)
    args = parser.parse_args(argv)
    if args.warmup < 0 or min(args.duration, args.timeout, args.sse_interval) <= 0:
        parser.error("the times must be positive")
    counts = (args.repeats, args.client_processes, args.sse_streams)
    if min(*counts, args.task_results, args.executions, args.artifacts) < 1:
        parser.error("every count must be at least 1")
    return args


def _terminated(_signum: int, _frame: object) -> None:
    raise SystemExit(143)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    # Unwinds the context managers, so nothing outlives the run.
    signal.signal(signal.SIGTERM, _terminated)
    blocks = plan_blocks(args)
    spec = SeedSpec(args.task_results, args.executions, args.artifacts, args.seed)
    try:
        with tempfile.TemporaryDirectory(prefix="qdash-bench-") as temporary:
            directory = Path(temporary)
            benchmark = Benchmark(args, directory)
            with disposable_mongod(directory) as mongo:
                say(f"Seeding a temporary MongoDB {mongo.version}")
                benchmark.env = service_environment(directory, mongo)
                benchmark.prepare(mongo.version, mongo.pid, spec)
                for number, block in enumerate(blocks, 1):
                    say(f"[{number}/{len(blocks)}] repeat {block.repeat}: {block.kind}")
                    benchmark.run_block(block)
                    benchmark.save()
            benchmark.record["complete"] = True
            paths = benchmark.save()
    except BenchmarkSetupError as exc:
        say(f"error: {exc}", error=True)
        return 1
    except KeyboardInterrupt:
        say("interrupted; finished blocks are saved", error=True)
        return 130
    say(f"Wrote {paths[0]} and {paths[1]}")
    problems = benchmark.problems()
    for problem in problems:
        say(f"problem: {problem}", error=True)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
