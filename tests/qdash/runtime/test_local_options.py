"""Local-runtime options and lifecycle edges: API_PORT, IPv6 hosts, prepare failures, status."""

from __future__ import annotations

import contextlib
import io
import subprocess
import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from qdash.runtime import console as ui
from qdash.runtime import instance as inst
from qdash.runtime.binaries import mongod
from qdash.runtime.local import env as local_env
from qdash.runtime.local import plan as local_plan
from qdash.runtime.local import ports as local_ports
from qdash.runtime.local import runner as local
from qdash.runtime.local.mongo import MongoCredentials
from qdash.runtime.local.plan import Plan
from qdash.runtime.local.ports import Ports
from qdash.runtime.local.runner import LocalOptions
from qdash.runtime.processes import free_port
from qdash.runtime.server import ServerOptions, ServerOptionsError
from qdash.runtime.supervisor import ServiceSpec


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("API_PORT", "NO_COLOR", "QDASH_MONGOD_PATH"):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)


def _console() -> tuple[io.StringIO, Any]:
    stream = io.StringIO()
    return stream, ui.make_console(stream, colour=False)


def test_ephemeral_mode_honours_api_port() -> None:
    picks = iter([6000, 7000, 8000, 6000, 9000, 9500])
    env = {"API_PORT": "6000"}
    ports = local_ports.resolve_ports(
        ServerOptions(), LocalOptions(ephemeral=True), env, pick=picks.__next__
    )
    assert ports == Ports(
        api=6000, prefect=7000, mongo=8000, api_internal=9000, mcp_internal=9500
    ), "API_PORT is never picked again"
    assert "api" in local.explicit_ports(ServerOptions(), LocalOptions(ephemeral=True), env)


def test_the_port_option_wins_over_api_port() -> None:
    ports = local_ports.resolve_ports(
        ServerOptions(port=1234), LocalOptions(), {"API_PORT": "6000"}
    )
    assert ports.api == 1234


@pytest.mark.parametrize("value", ["", "   "])
def test_a_blank_api_port_is_unset(value: str) -> None:
    assert local_env.api_port_from_env({"API_PORT": value}) is None
    assert local_env.public_port_from_env({"QDASH_PORT": value, "API_PORT": value}) is None
    assert (
        local_ports.resolve_ports(ServerOptions(), LocalOptions(), {"API_PORT": value}).api == 5714
    )
    assert local.explicit_ports(ServerOptions(), LocalOptions(), {"API_PORT": value}) == set()


@pytest.mark.parametrize(
    ("environ", "expected"),
    [
        ({"QDASH_PORT": "6100"}, 6100),
        ({"QDASH_PORT": "6100", "API_PORT": "6000"}, 6100),
        ({"QDASH_PORT": " ", "API_PORT": "6000"}, 6000),
        ({"API_PORT": "6000"}, 6000),
        ({}, 5714),
    ],
)
def test_qdash_port_wins_over_api_port(environ: dict[str, str], expected: int) -> None:
    ports = local_ports.resolve_ports(ServerOptions(), LocalOptions(), environ)
    assert ports.api == expected
    assert ("api" in local.explicit_ports(ServerOptions(), LocalOptions(), environ)) is (
        expected != 5714
    )


def test_the_port_option_wins_over_qdash_port() -> None:
    environ = {"QDASH_PORT": "6100", "API_PORT": "6000"}
    assert local_ports.resolve_ports(ServerOptions(port=1234), LocalOptions(), environ).api == 1234


@pytest.mark.parametrize("name", ["QDASH_PORT", "API_PORT"])
def test_the_port_option_wins_over_an_invalid_port_variable(tmp_path: Path, name: str) -> None:
    """`--port 7777` starts even when the variable it replaces is not a port."""
    environ = {name: "invalid"}
    server = ServerOptions(port=7777)
    ports = local_ports.resolve_ports(server, LocalOptions(), environ)
    assert ports.api == 7777
    assert local.explicit_ports(server, LocalOptions(), environ) == {"api"}
    child = local.service_env(inst.InstanceLayout(tmp_path), ports, None, environ, proxy=True)
    assert child["QDASH_PORT"] == "7777"
    assert child["API_PORT"] == "7777"


def test_an_invalid_qdash_port_is_refused() -> None:
    with pytest.raises(ServerOptionsError, match="QDASH_PORT"):
        local_env.public_port_from_env({"QDASH_PORT": "http://x"})


def test_a_managed_instance_reads_api_port_in_any_case(tmp_path: Path) -> None:
    env = {"api_port": "6001"}
    ports = local_ports.resolve_ports(ServerOptions(), LocalOptions(), env)
    assert ports.api == 6001
    assert "api" in local.explicit_ports(ServerOptions(), LocalOptions(), env)
    # The children get one spelling, or their settings could read the inherited value.
    child = local.service_env(inst.InstanceLayout(tmp_path), replace(ports, api=6002), None, env)
    assert {k: v for k, v in child.items() if k.upper() == "API_PORT"} == {"API_PORT": "6002"}


@pytest.mark.parametrize("value", ["-1", "invalid", "70000", "0", "5715.0", "0x10"])
@pytest.mark.parametrize("ephemeral", [False, True])
def test_an_invalid_api_port_is_an_options_error(value: str, ephemeral: bool) -> None:
    env = {"API_PORT": value}
    options = LocalOptions(ephemeral=ephemeral)
    with pytest.raises(ServerOptionsError, match="API_PORT must be a port between 1 and 65535"):
        local_ports.resolve_ports(ServerOptions(), options, env, pick=lambda: 9999)
    with pytest.raises(ServerOptionsError):
        local.explicit_ports(ServerOptions(), options, env)


def test_an_invalid_api_port_is_a_usage_error_on_the_command_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from qdash.cli import main as cli

    monkeypatch.setenv("API_PORT", "invalid")
    assert cli.main(["server", "start", "--home", str(tmp_path)]) == cli.EXIT_USAGE
    assert "API_PORT must be a port" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("::1", "[::1]"),
        ("fe80::1", "[fe80::1]"),
        ("[::1]", "[::1]"),
        ("::", "127.0.0.1"),
        ("0.0.0.0", "127.0.0.1"),  # noqa: S104 - a bind address, compared only
        ("192.0.2.1", "192.0.2.1"),
        ("localhost", "localhost"),
    ],
)
def test_url_host_brackets_ipv6_literals(host: str, expected: str) -> None:
    assert local_ports.url_host(host) == expected


def test_an_ipv6_api_host_gets_a_bracketed_url_but_a_bare_bind_address(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    probed: list[str] = []
    monkeypatch.setattr(local_plan, "http_ready", lambda url: probed.append(url) or (lambda: True))
    plan = Plan(
        layout=inst.InstanceLayout(tmp_path / "home"),
        ports=Ports(api=15715, prefect=14200, mongo=17018),
        mongod=Path("/m/mongod"),
        mongod_version="9.0.8",
        credentials=MongoCredentials("qdash-local", "x"),
        ui_dir=None,
    )
    steps = local_plan.build_steps(plan, ServerOptions(host="::1"), LocalOptions(worker=False))
    api = steps[-1]
    assert isinstance(api, ServiceSpec)
    assert api.address == "http://[::1]:15715"
    assert "http://[::1]:15715/api/health" in probed
    assert api.argv[list(api.argv).index("--host") + 1] == "::1"


def test_the_external_banner_brackets_an_ipv6_host(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from qdash.cli import main as cli

    monkeypatch.setattr("qdash.runtime.server.start_server", lambda _options: None)
    assert cli.main(["server", "start", "--external", "--host", "::1", "--port", "8080"]) == 0
    assert "http://[::1]:8080/api" in capsys.readouterr().out


def _free_options(tmp_path: Path) -> tuple[ServerOptions, LocalOptions]:
    ports = set()
    while len(ports) < 3:
        ports.add(free_port())
    api, prefect, mongo = sorted(ports)
    return (
        ServerOptions(port=api, ui=False),
        LocalOptions(home=tmp_path / "home", prefect_port=prefect, mongo_port=mongo),
    )


@pytest.mark.parametrize(
    ("where", "error"),
    [
        ("resolve_mongod", OSError(28, "No space left on device")),
        ("mongod_version", subprocess.TimeoutExpired(["mongod", "--version"], 60)),
    ],
)
def test_operational_prepare_errors_are_reported_as_status_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str, error: Exception
) -> None:
    def fail(*_args: Any, **_kwargs: Any) -> Any:
        raise error

    if where == "mongod_version":
        binary = tmp_path / "mongod"
        binary.write_text("#!/bin/sh\n")
        binary.chmod(0o755)
        monkeypatch.setenv("QDASH_MONGOD_PATH", str(binary))
    monkeypatch.setattr(mongod, where, fail)
    server, options = _free_options(tmp_path)
    stream, console = _console()
    assert local.run_local_server(server, options, console, stop_event=threading.Event()) == 1
    out = stream.getvalue()
    assert "[xx]" in out
    assert ("No space left" in out) if where == "resolve_mongod" else ("timed out" in out)
    assert not (tmp_path / "home" / "run" / "server.json").exists()


def test_invalid_options_still_raise_from_prepare(tmp_path: Path) -> None:
    server, options = _free_options(tmp_path)
    bad = ServerOptions(port=server.port, reload=True, workers=2)
    _stream, console = _console()
    with pytest.raises(ServerOptionsError, match="--reload"):
        local.run_local_server(bad, options, console, stop_event=threading.Event())


def test_ctrl_c_during_the_mongod_download_aborts_promptly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[float] = []

    def slow_download(*_args: Any, cancelled: Any, **_kwargs: Any) -> Any:
        while not cancelled():
            asked.append(time.monotonic())
            time.sleep(0.05)
            if len(asked) > 400:
                pytest.fail("the download ignored the stop request")
        raise mongod.DownloadCancelledError("the download of mongod was cancelled")

    monkeypatch.setattr(mongod, "resolve_mongod", slow_download)
    server, options = _free_options(tmp_path)
    event = threading.Event()
    threading.Timer(0.3, event.set).start()
    stream, console = _console()
    started = time.monotonic()
    assert local.run_local_server(server, options, console, stop_event=event) == 1
    assert time.monotonic() - started < 5
    assert "cancelled" in stream.getvalue()


def test_status_and_stop_while_an_instance_is_starting(tmp_path: Path) -> None:
    layout = inst.InstanceLayout(tmp_path)
    with inst.instance_lock(layout):
        stream, console = _console()
        assert local.server_status(tmp_path, console) == 0
        assert local.server_stop(tmp_path, console) == 1
    out = stream.getvalue()
    assert "is starting" in out
    assert "No local QDash server is recorded" not in out


@pytest.mark.parametrize("held", [False, True])
def test_status_and_stop_with_a_corrupt_state_file(tmp_path: Path, held: bool) -> None:
    layout = inst.InstanceLayout(tmp_path)
    layout.run_dir.mkdir(parents=True)
    layout.state_file.write_text("{not json")
    stream, console = _console()
    lock = inst.instance_lock(layout) if held else None
    if lock is not None:
        lock.__enter__()
    try:
        assert local.server_status(tmp_path, console) == 1
        assert local.server_stop(tmp_path, console) == 1
    finally:
        if lock is not None:
            lock.__exit__(None, None, None)
    out = stream.getvalue()
    assert "is corrupt" in out
    assert ("holds" in out) is held
    assert "No local QDash server is recorded" not in out
    assert layout.state_file.exists()


def test_status_and_stop_report_a_state_file_that_is_not_utf8(tmp_path: Path) -> None:
    layout = inst.InstanceLayout(tmp_path)
    layout.run_dir.mkdir(parents=True)
    layout.state_file.write_bytes(b"\xff\xfe{")
    with pytest.raises(inst.StateReadError, match="not UTF-8"):
        inst.read_state(layout.state_file)
    stream, console = _console()
    assert local.server_status(tmp_path, console) == 1
    assert local.server_stop(tmp_path, console) == 1
    assert stream.getvalue().count("is corrupt (not UTF-8)") == 2
    assert layout.state_file.exists()


def test_a_migration_that_outlives_sigkill_keeps_the_state_and_the_ephemeral_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os
    import signal
    import sys

    from qdash.runtime import supervisor as sv
    from qdash.runtime.supervisor import TaskSpec

    home = tmp_path / "ephemeral-home"
    home.mkdir()
    monkeypatch.setattr(local.tempfile, "mkdtemp", lambda prefix: str(home))

    def prepare(_server: Any, _options: Any, layout: inst.InstanceLayout, ports: Ports,
                _reporter: Any, cancelled: Any = None) -> Plan:  # fmt: skip
        layout.create()
        credentials = MongoCredentials("qdash-local", "x")
        return Plan(layout, ports, Path("/m/mongod"), "9.0.8", credentials, None)

    task = TaskSpec(
        name="Database migrations",
        argv=[sys.executable, "-c", "import time; time.sleep(60)"],
        env=dict(os.environ),
        log_name="migrations.log",
        timeout=0.5,
    )
    monkeypatch.setattr(local, "prepare", prepare)
    monkeypatch.setattr(local, "build_steps", lambda *_args: [task])
    # The task's process group outlives SIGKILL, as one stuck in uninterruptible I/O would.
    monkeypatch.setattr(sv, "terminate", lambda *_args, **_kwargs: sv.STILL_ALIVE)
    server, _options = _free_options(tmp_path)
    stream, console = _console()
    status = local.run_local_server(
        server, LocalOptions(ephemeral=True), console, stop_event=threading.Event()
    )
    state_file = home / "run" / "server.json"
    try:
        assert status == 1
        assert state_file.exists(), "server.json keeps the surviving task"
        state = inst.read_state(state_file)
        assert state is not None
        assert [record.name for record in state.services] == ["Database migrations"]
        assert home.is_dir(), "the ephemeral home is kept while the task is alive"
        out = stream.getvalue()
        assert "Database migrations still running" in out
        assert "Ephemeral data kept" in out
        assert "Ephemeral data deleted" not in out
    finally:
        state = inst.read_state(state_file) if state_file.exists() else None
        for record in state.services if state else []:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(record.pid, signal.SIGKILL)


def test_dev_without_bun_fails_before_any_service_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from qdash.runtime import server as server_module

    checkout = tmp_path / "checkout"
    (checkout / "ui").mkdir(parents=True)
    (checkout / "ui" / "package.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(server_module, "checkout_root", lambda: checkout)
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    resolved: list[Any] = []
    monkeypatch.setattr(mongod, "resolve_mongod", lambda *a, **k: resolved.append(a))
    server, options = _free_options(tmp_path)
    stream, console = _console()
    dev = ServerOptions(port=server.port, dev=True)
    assert local.run_local_server(dev, options, console, stop_event=threading.Event()) == 1
    out = stream.getvalue()
    assert "bun is not on PATH" in out
    assert "--no-ui" in out
    assert resolved == [], "mongod is never resolved"
    assert not (tmp_path / "home" / "run" / "server.json").exists()
