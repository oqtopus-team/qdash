"""The server configurations compared, Caddy in front of them, and their resource use."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from seed import BenchmarkSetupError, find_binary, wait_until

if TYPE_CHECKING:
    from collections.abc import Generator, Mapping

HERE = Path(__file__).resolve().parent
CADDYFILE = HERE.parents[2] / "config/caddy/Caddyfile.dev"
STOP_TIMEOUT = 40
IDLE_CPU = 0.05


@dataclass(frozen=True)
class ServerConfig:
    """One way to serve the API; the QDash launcher's own options unless noted."""

    name: str
    server: str
    workers: int
    runtime_threads: int | None = None
    """Granian's Rust threads per worker, which the launcher leaves at Granian's default, 1."""


SERVERS = {
    config.name: config
    for config in (
        ServerConfig("uvicorn-1w", "uvicorn", 1),
        ServerConfig("gunicorn-1w", "gunicorn", 1),
        ServerConfig("gunicorn-4w", "gunicorn", 4),
        ServerConfig("granian-1w", "granian", 1, 1),
        ServerConfig("granian-4w", "granian", 4, 1),
        ServerConfig("granian-4w-rt2", "granian", 4, 2),
    )
}
TOPOLOGIES = ("direct", "caddy")


@dataclass(frozen=True)
class RunningServer:
    """A server that answers its health check, and the port the client uses."""

    port: int
    pids: dict[str, int]
    """The root of each process tree to sample: ``server``, and ``caddy`` when it runs."""


def server_command(
    config: ServerConfig, port: int, base_env: Mapping[str, str], *, sse: bool = False
) -> tuple[str, list[str], dict[str, str]]:
    """The executable, arguments, and environment of ``config``.

    gunicorn and Granian are the command lines ``qdash server start`` execs. ``sse`` serves
    ``sse_app``, the same API with a test stream.
    """
    from qdash.runtime import server as launcher

    env = dict(base_env)
    options = launcher.ServerOptions(
        server=config.server,  # ty: ignore[invalid-argument-type]
        ui=False,
        port=port,
        workers=config.workers,
        forwarded_allow_ips="127.0.0.1",
        log_level=None if config.server == "uvicorn" else "info",
    )
    if sse:
        env["PYTHONPATH"] = str(HERE)
    if config.server == "uvicorn":
        app = "sse_app:app" if sse else launcher.APP_IMPORT_STRING
        # What uvicorn's "auto" picks with uvicorn[standard], stated so a run cannot differ.
        argv = [
            sys.executable, "-m", "uvicorn", app, "--host", "127.0.0.1", "--port", str(port),
            "--workers", str(config.workers), "--loop", "uvloop", "--http", "httptools",
        ]  # fmt: skip
        return sys.executable, argv, env
    if config.server == "gunicorn":
        argv = launcher.gunicorn_argv(options)
        if sse:
            argv[argv.index(launcher.APP_IMPORT_STRING)] = "sse_app:app"
        return launcher.gunicorn_executable(), argv, env
    argv = launcher.granian_argv(options)
    if sse:
        argv[argv.index(launcher.GRANIAN_APP_FACTORY)] = "sse_app:create_granian_app"
    argv += ["--runtime-threads", str(config.runtime_threads)]
    return launcher.granian_executable(), argv, launcher.granian_env(options, env)


@contextmanager
def _running(
    executable: str, argv: list[str], env: Mapping[str, str], log: Path, port: int
) -> Generator[int, None, None]:
    from qdash.runtime.local.plan import http_ready
    from qdash.runtime.processes import terminate

    with log.open("ab") as output:
        process = subprocess.Popen(  # noqa: S603 - the server commands above
            argv,
            executable=executable,
            env=dict(env),
            stdout=output,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    try:
        wait_until(http_ready(f"http://127.0.0.1:{port}/api/health"), process, log, 120)
        yield process.pid
    finally:
        terminate(process.pid, STOP_TIMEOUT, popen=process)


@contextmanager
def serving(
    config: ServerConfig,
    topology: str,
    directory: Path,
    base_env: Mapping[str, str],
    *,
    sse: bool = False,
) -> Generator[RunningServer, None, None]:
    """Run ``config``, behind the repository's Caddyfile for the ``caddy`` topology."""
    from qdash.runtime.processes import free_port

    port = free_port()
    executable, argv, env = server_command(config, port, base_env, sse=sse)
    with _running(executable, argv, env, directory / f"{config.name}.log", port) as pid:
        # One worker can answer while the others still import the application.
        _wait_idle(pid)
        if topology == "direct":
            yield RunningServer(port, {"server": pid})
            return
        caddy = str(find_binary("caddy", "CADDY_BIN"))
        public = free_port()
        caddy_env = {
            **base_env,
            "QDASH_LISTEN_ADDR": f":{public}",
            "QDASH_LISTEN_HOST": "127.0.0.1",
            "QDASH_API_UPSTREAM": f"127.0.0.1:{port}",
            # Only /api is requested.
            "QDASH_UI_UPSTREAM": "127.0.0.1:9",
            "QDASH_PREFECT_UPSTREAM": "127.0.0.1:9",
            "CLIENT_URL": "",
            "XDG_CONFIG_HOME": str(directory / "caddy-config"),
            "XDG_DATA_HOME": str(directory / "caddy-data"),
        }
        command = [caddy, "run", "--config", str(CADDYFILE), "--adapter", "caddyfile"]
        with _running(caddy, command, caddy_env, directory / "caddy.log", public) as caddy_pid:
            yield RunningServer(public, {"server": pid, "caddy": caddy_pid})


def parse_cpu_time(text: str) -> float:
    """Seconds of ``ps``'s cumulative CPU time: ``[[dd-]hh:]mm:ss[.cc]``."""
    days, _, clock = text.rpartition("-")
    seconds = 0.0
    for part in clock.split(":"):
        seconds = seconds * 60 + float(part)
    return seconds + 86400 * int(days or 0)


@dataclass(frozen=True)
class Usage:
    """The processes of one tree at one moment."""

    at: float
    cpu: dict[int, float]
    rss_mib: float


def sample(pids: Mapping[str, int]) -> dict[str, Usage]:
    """The memory and CPU time of each tree, with every descendant of its root."""
    table = subprocess.run(
        ["ps", "-A", "-o", "pid=,ppid=,rss=,time="],  # noqa: S607 - ps from PATH
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, "LC_ALL": "C"},
    ).stdout
    now = time.monotonic()
    rows: dict[int, tuple[int, float]] = {}
    children: dict[int, list[int]] = {}
    for line in table.splitlines():
        pid, parent, rss, cpu = line.split()
        rows[int(pid)] = (int(rss), parse_cpu_time(cpu))
        children.setdefault(int(parent), []).append(int(pid))
    usage = {}
    for name, root in pids.items():
        tree, pending = [], [root]
        while pending:
            pid = pending.pop()
            if pid in rows:
                tree.append(pid)
            pending.extend(children.get(pid, []))
        usage[name] = Usage(
            now, {pid: rows[pid][1] for pid in tree}, sum(rows[pid][0] for pid in tree) / 1024
        )
    return usage


def cpu_percent(first: Usage, last: Usage) -> float:
    """CPU use between two samples in percent of one core."""
    spent = sum(seconds - first.cpu.get(pid, 0) for pid, seconds in last.cpu.items())
    return 100 * max(0.0, spent) / max(last.at - first.at, 1e-9)


def observe_usage(pids: Mapping[str, int], duration: float) -> dict[str, Any]:
    """Sample the trees for ``duration`` seconds.

    CPU is the difference of cumulative CPU times, not ``ps``'s own ``%cpu``, which means
    something else on each system.
    """
    ends = time.monotonic() + duration
    samples = [sample(pids)]
    while (left := ends - time.monotonic()) > 0:
        time.sleep(min(left, 1.0))
        samples.append(sample(pids))
    result = {}
    for name in pids:
        usages = [one[name] for one in samples]
        result[name] = {
            "cpu_percent": round(cpu_percent(usages[0], usages[-1]), 1),
            "rss_mib_max": round(max(usage.rss_mib for usage in usages), 1),
            "processes": max(len(usage.cpu) for usage in usages),
        }
    return result


def _wait_idle(pid: int, timeout: float = 60) -> None:
    deadline = time.monotonic() + timeout
    previous = sample({"server": pid})["server"]
    calm = 0
    while calm < 2:
        if time.monotonic() > deadline:
            raise BenchmarkSetupError("the server never became idle after its start")
        time.sleep(0.5)
        current = sample({"server": pid})["server"]
        calm = calm + 1 if cpu_percent(previous, current) < 100 * IDLE_CPU else 0
        previous = current
