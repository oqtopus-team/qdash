"""Statistics, the environment record, and the Markdown summary."""

from __future__ import annotations

import math
import os
import platform
import statistics
import subprocess
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import TYPE_CHECKING, Any

from loadgen import SATURATED_CPU, Tally

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

SCHEMA_VERSION = 1
PACKAGES = (
    "uvicorn", "gunicorn", "granian", "httptools", "uvloop", "fastapi", "starlette", "pydantic",
    "pymongo",
)  # fmt: skip
ROOT = Path(__file__).resolve().parents[3]


def percentile(ordered: Sequence[float], share: float) -> float:
    """The nearest-rank percentile of sorted values."""
    return ordered[max(0, math.ceil(share * len(ordered)) - 1)]


def percentiles_ms(seconds: Iterable[float]) -> dict[str, float | None]:
    """p50, p95, p99, and max in milliseconds; None without values, never 0."""
    ordered = sorted(seconds)
    if not ordered:
        return {"p50": None, "p95": None, "p99": None, "max": None}
    points = {"p50": 0.5, "p95": 0.95, "p99": 0.99, "max": 1.0}
    return {name: round(percentile(ordered, at) * 1000, 3) for name, at in points.items()}


def summarize(tally: Tally, duration: float) -> dict[str, Any]:
    """The JSON record of one measurement."""
    successes = tally.statuses[200]
    failed = sum(tally.statuses.values()) - successes + sum(tally.errors.values())
    attempts = successes + failed
    return {
        "requests": successes,
        "failed": failed + tally.warmup_failures,
        "error_rate": failed / attempts if attempts else None,
        "statuses": {str(status): count for status, count in sorted(tally.statuses.items())},
        "errors": dict(tally.errors),
        "warmup_failures": tally.warmup_failures,
        "rps": round(successes / duration, 2),
        "bytes_per_second": round(tally.received / duration),
        "latency_ms": percentiles_ms(
            value for values in tally.latencies.values() for value in values
        ),
        "latency_ms_by_request": {
            name: {"requests": len(values), **percentiles_ms(values)}
            for name, values in tally.latencies.items()
        },
        "server_timing_ms": {
            "samples": len(tally.app_ms),
            # The header is in milliseconds already.
            "app": percentiles_ms(value / 1000 for value in tally.app_ms),
            "db": percentiles_ms(value / 1000 for value in tally.db_ms),
        },
        "client_cpu_percent": round(100 * tally.client_cpu, 1),
        "client_saturated": tally.client_cpu > SATURATED_CPU,
    }


def _output(*command: str) -> str | None:
    try:
        result = subprocess.run(  # noqa: S603 - fixed commands
            command, capture_output=True, text=True, timeout=30, check=False, cwd=ROOT
        )
    except OSError:
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def _cpu_model() -> str:
    if platform.system() == "Darwin":
        return _output("sysctl", "-n", "machdep.cpu.brand_string") or platform.processor()
    cpuinfo = Path("/proc/cpuinfo")
    if cpuinfo.is_file():
        for line in cpuinfo.read_text(encoding="utf-8").splitlines():
            if line.startswith("model name"):
                return line.partition(":")[2].strip()
    return platform.processor() or platform.machine()


def _version(package: str) -> str | None:
    try:
        return version(package)
    except PackageNotFoundError:
        return None


def git_sha() -> str:
    return _output("git", "rev-parse", "HEAD") or "unknown"


def environment(mongod: str, caddy: str | None) -> dict[str, Any]:
    """What a reader needs to judge or repeat the run; no host or user name."""
    return {
        "git_sha": git_sha(),
        "git_dirty": bool(_output("git", "status", "--porcelain")),
        "os": f"{platform.system()} {platform.release()}",
        "machine": platform.machine(),
        "cpu": _cpu_model(),
        "logical_cpus": os.cpu_count(),
        "usable_cpus": len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else None,
        "memory_gib": round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30, 1),
        "load_average": [round(value, 2) for value in os.getloadavg()],
        "python": platform.python_version(),
        "mongod": mongod,
        "caddy": (_output(caddy, "version") or "").split(" ")[0] if caddy is not None else None,
        "packages": {package: _version(package) for package in PACKAGES},
    }


def _table(header: Sequence[str], rows: Iterable[Sequence[str]]) -> list[str]:
    lines = ["| " + " | ".join(header) + " |", "|" + " --- |" * len(header)]
    return lines + ["| " + " | ".join(row) + " |" for row in rows]


def _number(value: float | None, digits: int = 2) -> str:
    return "-" if value is None else f"{value:,.{digits}f}"


def _median(values: Iterable[float | None]) -> float | None:
    known = [value for value in values if value is not None]
    return statistics.median(known) if known else None


def _load_row(runs: list[dict[str, Any]]) -> list[str]:
    results = [run["result"] for run in runs]
    server = [run["usage"]["server"] for run in runs]
    rps = [result["rps"] for result in results]
    spread = f" ({min(rps):,.0f} to {max(rps):,.0f})" if len(rps) > 1 else ""
    flags = "client" if any(result["client_saturated"] for result in results) else ""
    return [
        runs[0]["server"],
        f"{statistics.median(rps):,.0f}{spread}",
        *(_number(_median(r["latency_ms"][key] for r in results)) for key in ("p50", "p95", "p99")),
        _number(_median(r["latency_ms"]["max"] for r in results)),
        _number(statistics.median(r["bytes_per_second"] for r in results) / 2**20),
        str(sum(result["failed"] for result in results)),
        _number(_median(r["server_timing_ms"]["app"]["p50"] for r in results), 1),
        _number(_median(r["server_timing_ms"]["db"]["p50"] for r in results), 1),
        _number(_median(usage["cpu_percent"] for usage in server), 0),
        _number(_median(usage["rss_mib_max"] for usage in server), 0),
        str(max(usage["processes"] for usage in server)),
        flags,
    ]


def markdown(record: dict[str, Any]) -> str:
    """The summary of a JSON record: the median over the repeats of each cell."""
    env, settings = record["environment"], record["settings"]
    packages = ", ".join(f"{name} {found}" for name, found in env["packages"].items() if found)
    lines = [
        "# QDash ASGI server benchmark",
        "",
        f"- Started {record['started_at']}; "
        + ("complete" if record["complete"] else "**interrupted: partial results**"),
        f"- Commit `{env['git_sha'][:12]}`" + (" with local changes" if env["git_dirty"] else ""),
        f"- {env['os']} on {env['cpu']} ({env['logical_cpus']} logical CPUs, "
        f"{env['memory_gib']} GiB), load average {env['load_average'][0]} at the start",
        f"- Python {env['python']}, {packages}, MongoDB {env['mongod']}, "
        f"Caddy {env['caddy'] or 'not used'}",
        f"- Warm-up {settings['warmup']} s, measured {settings['duration']} s, "
        f"{settings['repeats']} repeat(s), {settings['client_processes']} client process(es), "
        f"seed {settings['seed']}",
        "- Seeded: " + ", ".join(f"{count:,} {name}" for name, count in record["counts"].items()),
        "",
        "Values are medians over the repeats, with the range of RPS in parentheses. CPU is in "
        "percent of one core and RSS a sum over the server's processes that counts shared pages "
        "repeatedly. `client` marks cells where a load generator process was near one full core, "
        "so the server may be faster than shown.",
    ]
    header = [
        "Server", "RPS", "p50 ms", "p95 ms", "p99 ms", "max ms", "MiB/s", "Failed",
        "app p50 ms", "db p50 ms", "CPU %", "RSS MiB", "Processes", "Limited by",
    ]  # fmt: skip
    cells: dict[tuple[str, str, int], dict[str, list[dict[str, Any]]]] = {}
    for run in record["runs"]:
        key = (run["topology"], run["workload"], run["concurrency"])
        cells.setdefault(key, {}).setdefault(run["server"], []).append(run)
    order = {name: index for index, name in enumerate(settings["workloads"])}
    servers = {name: index for index, name in enumerate(settings["servers"])}
    for topology, workload, concurrency in sorted(
        cells, key=lambda key: (settings["topologies"].index(key[0]), order[key[1]], key[2])
    ):
        by_server = cells[topology, workload, concurrency]
        lines += ["", f"## {topology}, {workload}, {concurrency} connection(s)", ""]
        lines += _table(
            header,
            (_load_row(by_server[name]) for name in sorted(by_server, key=servers.__getitem__)),
        )
    if record["sse"]:
        lines += ["", "## Event streams", "", _sse_note(record["sse"][0]["result"]), ""]
        lines += _table(
            [
                "Topology",
                "Server",
                "First event p50 / max ms",
                "Delivery p50 / p95 ms",
                "Cancelled",
                "Cancel ms",
                "Health p95 ms, without → with",
                "Read p95 ms, without → with",
                "OK",
            ],
            (_sse_row(run) for run in record["sse"]),
        )
    if record["body_mismatches"]:
        lines += ["", "## Response differences", ""]
        lines += [f"- {mismatch}" for mismatch in record["body_mismatches"]]
    return "\n".join(lines) + "\n"


def _sse_note(result: dict[str, Any]) -> str:
    return (
        f"{result['streams']} streams with an event every {result['interval_ms']:.0f} ms, and "
        "four connections reading beside them. Delivery is the time from sending an event to "
        "receiving it; Cancel is the time until every generator had ended after its client left."
    )


def _sse_row(run: dict[str, Any]) -> list[str]:
    result = run["result"]

    def pair(name: str) -> str:
        return " → ".join(
            _number(result[when][name]["latency_ms"]["p95"])
            for when in ("without_streams", "with_streams")
        )

    first, delivery = result["first_event_ms"], result["delivery_ms"]
    return [
        run["topology"],
        run["server"],
        f"{_number(first['p50'])} / {_number(first['max'])}",
        f"{_number(delivery['p50'])} / {_number(delivery['p95'])}",
        f"{result['cancelled']}/{result['streams']}",
        _number(result["cancel_ms"], 1),
        pair("health"),
        pair("read"),
        "yes" if result["ok"] else "**no**",
    ]
