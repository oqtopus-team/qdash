"""``qdash server`` for scripts: ``--detach``, ``--json``, ``exec``, ``status --json``, ``logs``.

The background process is :mod:`tests.qdash.runtime.fake_qdash`: the real command, supervisor, and
handshake, with sleeping services.
"""

from __future__ import annotations

import contextlib
import json
import os
import shlex
import signal
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from qdash.cli import main as cli
from qdash.runtime.instance import (
    HANDOFF_ENV,
    InstanceLayout,
    InstanceState,
    instance_lock,
    read_state,
    write_state,
)
from qdash.runtime.local import background
from qdash.runtime.local import logs as log_reader
from qdash.runtime.local.runner import LocalOptions
from qdash.runtime.processes import ProcessRecord, owns, pid_alive, process_started
from qdash.runtime.server import ServerOptions
from tests.qdash.runtime import fake_qdash
from tests.qdash.runtime.conftest import wait_dead

if TYPE_CHECKING:
    from collections.abc import Iterator

ROOT = Path(__file__).resolve().parents[3]
REPORT_KEYS = {
    "home", "url", "api_url", "ui_url", "prefect_url", "mcp_url", "ports", "pid", "instance_id",
    "ephemeral", "credentials_file", "logs_dir",
}  # fmt: skip
SHOW_ENV = (
    "import json, os, pathlib, sys\n"
    "names = [n for n in os.environ if n.startswith('QDASH_')]\n"
    "pathlib.Path(sys.argv[1]).write_text(json.dumps({n: os.environ[n] for n in names}))\n"
    "sys.exit(int(sys.argv[2]))\n"
)


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Keep temporary homes and settings of the host out, and find leftovers of a test."""
    for name in ("QDASH_LOG_DIR", "CALIB_DATA_PATH", "QDASH_CONFIG_DIR", "QDASH_PORT", "API_PORT",
                 "QDASH_CONFIG_OVERRIDE_DIR", HANDOFF_ENV, "FAKE_QDASH"):  # fmt: skip
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    temporary = tmp_path / "tmp"
    temporary.mkdir()
    monkeypatch.setenv("TMPDIR", str(temporary))
    monkeypatch.setattr(tempfile, "tempdir", None)


@pytest.fixture
def fake_server(monkeypatch: pytest.MonkeyPatch) -> None:
    command = (sys.executable, str(Path(fake_qdash.__file__)))
    monkeypatch.setattr(background, "QDASH_COMMAND", command)


@pytest.fixture
def home(tmp_path: Path) -> Iterator[Path]:
    """A persistent home whose instance is stopped after the test, whatever happened."""
    path = tmp_path / "home"
    yield path
    cli.main(["server", "stop", "--home", str(path)])


def _leftovers(tmp_path: Path) -> list[str]:
    return sorted(path.name for path in (tmp_path / "tmp").glob("qdash-*"))


@pytest.mark.usefixtures("fake_server")
def test_a_detached_start_returns_the_ready_report(
    home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ready_file = tmp_path / "ready.json"
    ready_file.write_text(json.dumps(dict.fromkeys(REPORT_KEYS)))
    argv = ["server", "start", "--home", str(home), "--no-proxy", "--detach", "--json"]

    assert cli.main([*argv, "--ready-file", str(ready_file)]) == 0

    out, err = capsys.readouterr()
    report = json.loads(out)
    assert set(report) == REPORT_KEYS
    assert "Starting QDash" in err
    assert json.loads(ready_file.read_text()) == report
    state = read_state(InstanceLayout(home).state_file)
    assert state is not None
    assert state.ready
    assert (report["pid"], report["instance_id"]) == (state.supervisor.pid, state.instance_id)
    assert pid_alive(report["pid"]), "it outlives the command that started it"
    assert os.getsid(report["pid"]) != os.getsid(0), "a Ctrl-C here does not reach it"
    assert report["url"] == f"http://127.0.0.1:{report['ports']['api']}"
    assert report["api_url"] == f"{report['url']}/api"
    assert report["ephemeral"] is False
    assert Path(report["credentials_file"]).is_file()
    supervisor_log = Path(report["logs_dir"]) / "supervisor.log"
    assert "QDash is running" in supervisor_log.read_text()
    for text in (out, err, state.to_json(), supervisor_log.read_text()):
        assert fake_qdash.PASSWORD not in text
    assert _leftovers(tmp_path) == []
    assert ready_file.stat().st_mode & 0o777 == 0o600


@pytest.mark.usefixtures("fake_server")
@pytest.mark.parametrize("second", ["detach", "exec"])
def test_a_start_on_a_running_home_leaves_that_instance_alone(
    home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], second: str
) -> None:
    options = ["--home", str(home), "--no-proxy"]
    assert cli.main(["server", "start", *options, "--detach"]) == 0
    state_file = InstanceLayout(home).state_file
    before = read_state(state_file)
    assert before is not None
    capsys.readouterr()

    marker = tmp_path / "ran"
    if second == "detach":
        status = cli.main(["server", "start", *options, "--detach"])
    else:
        status = cli.main(["server", "exec", *options, "--", "touch", str(marker)])

    assert status == 1
    assert "already running" in capsys.readouterr().err
    assert not marker.exists()
    after = read_state(state_file)
    assert after == before
    # The supervisor may be a zombie child of this process; its services are not.
    assert all(owns(record) for record in before.services)
    assert _leftovers(tmp_path) == []


def test_cleanup_leaves_an_instance_that_replaced_its_own(
    tmp_path: Path, sleeper: subprocess.Popen[bytes]
) -> None:
    """The home is claimed, but ``server.json`` is of another run or another supervisor."""
    layout = InstanceLayout(tmp_path / "home")
    service = ProcessRecord("MongoDB", sleeper.pid, process_started(sleeper.pid))
    for instance_id, same_pid in (("theirs", True), ("ours", False)):
        handoff = tmp_path / f"handoff-{instance_id}"
        handoff.mkdir()
        process = subprocess.Popen([sys.executable, "-c", ""])
        process.wait()
        background.record_owner(handoff, layout.home, "ours", ephemeral=False)
        supervisor = ProcessRecord("Supervisor", process.pid if same_pid else 0, None)
        state = _state(
            layout.home, instance_id=instance_id, supervisor=supervisor, services=[service]
        )
        write_state(layout.state_file, state)

        assert background.BackgroundServer(process, handoff).stop()

        assert owns(service)
        assert read_state(layout.state_file) == state


@pytest.mark.parametrize("replacement", ["other-run", "other-supervisor", "starting", "none"])
def test_cleanup_deletes_an_ephemeral_home_only_while_it_is_unused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replacement: str
) -> None:
    layout = InstanceLayout(tmp_path / "home")
    layout.create()
    handoff = tmp_path / "handoff"
    handoff.mkdir()
    process = subprocess.Popen([sys.executable, "-c", ""])
    process.wait()
    background.record_owner(handoff, layout.home, "ours", ephemeral=True)
    deleted: list[Path] = []

    def delete(home: Path) -> bool:
        deleted.append(home)
        return True

    monkeypatch.setattr(background, "delete_home", delete)
    if replacement.startswith("other"):
        changes: dict[str, Any] = {"instance_id": "theirs"}
        if replacement == "other-supervisor":
            changes = {"instance_id": "ours"}
        write_state(layout.state_file, _state(layout.home, ephemeral=True, **changes))
    lock = instance_lock(layout) if replacement == "starting" else contextlib.nullcontext()

    with lock:
        assert background.BackgroundServer(process, handoff).stop()

    assert deleted == ([layout.home] if replacement == "none" else [])


@pytest.mark.usefixtures("fake_server")
def test_a_detached_start_without_json_says_how_to_stop_it(
    home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["server", "start", "--home", str(home), "--no-proxy", "--detach"]) == 0
    out = capsys.readouterr().out
    assert "running in the background" in out
    assert f"qdash server stop --home {home}" in out


@pytest.mark.usefixtures("fake_server")
def test_a_failed_detached_start_reports_why_and_leaves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("FAKE_QDASH", "crash")
    assert cli.main(["server", "start", "--ephemeral", "--no-proxy", "--detach", "--json"]) == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert "QDash API/UI exited with status 3" in err
    assert "no space left on device" in err
    assert _leftovers(tmp_path) == []


@pytest.mark.usefixtures("fake_server")
def test_a_detached_start_that_takes_too_long_is_stopped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("FAKE_QDASH", "hang")
    argv = ["server", "start", "--ephemeral", "--no-proxy", "--detach", "--start-timeout", "3"]
    assert cli.main(argv) == 1
    assert "not ready within 3 s" in capsys.readouterr().err
    assert _leftovers(tmp_path) == []


def test_a_killed_supervisor_does_not_leave_its_services_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_server: None
) -> None:
    server = background.BackgroundServer.launch(
        ["server", "start", "--ephemeral", "--no-proxy"], os.environ
    )
    report = server.wait_ready(60, [])
    state = read_state(InstanceLayout(Path(report["home"])).state_file)
    assert state is not None
    server.process.kill()
    server.process.wait()

    assert server.stop()
    assert not any(pid_alive(record.pid) for record in state.services)
    assert _leftovers(tmp_path) == []


@pytest.mark.usefixtures("fake_server")
def test_exec_passes_the_instance_and_returns_the_status_of_the_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("QDASH_URL", "http://another.instance")
    seen = tmp_path / "env.json"
    argv = ["server", "exec", "--dev", "--no-ui", "--no-proxy", "--"]

    assert cli.main([*argv, sys.executable, "-c", SHOW_ENV, str(seen), "7"]) == 7

    env = json.loads(seen.read_text())
    assert env["QDASH_URL"].startswith("http://127.0.0.1:")
    assert env["QDASH_API_URL"] == f"{env['QDASH_URL']}/api"
    assert env["QDASH_LOGS_DIR"] == f"{env['QDASH_HOME']}/logs"
    assert env["QDASH_CREDENTIALS_FILE"].startswith(env["QDASH_HOME"])
    assert not Path(env["QDASH_HOME"]).exists(), "an instance without --home is ephemeral"
    assert _leftovers(tmp_path) == []
    assert capfd.readouterr().out == "", "stdout belongs to the command"


@pytest.mark.usefixtures("fake_server")
def test_exec_with_a_home_keeps_its_data_but_stops_it(home: Path, tmp_path: Path) -> None:
    argv = ["server", "exec", "--home", str(home), "--no-proxy", "--"]
    assert cli.main([*argv, sys.executable, "-c", "print('done')"]) == 0
    assert (home / "config").is_dir()
    assert not InstanceLayout(home).state_file.exists()


@pytest.mark.parametrize(("signum", "code"), [(signal.SIGTERM, 143), (signal.SIGINT, 130)])
def test_exec_stops_the_command_and_the_server_on_a_signal(
    tmp_path: Path, signum: int, code: int
) -> None:
    started = tmp_path / "started"
    command = (
        "import os, pathlib, signal, sys, time\n"
        "signal.signal(signal.SIGINT, signal.SIG_DFL)\n"
        "pathlib.Path(sys.argv[1]).write_text(os.environ['QDASH_HOME'])\n"
        "time.sleep(60)\n"
    )
    wrapper = (
        "import sys\n"
        "from qdash.cli import main\n"
        "from qdash.runtime.local import background\n"
        f"background.QDASH_COMMAND = (sys.executable, {str(fake_qdash.__file__)!r})\n"
        "sys.exit(main.main(sys.argv[1:]))\n"
    )
    process = subprocess.Popen(  # noqa: S603 - this interpreter, fixed code
        [sys.executable, "-c", wrapper, "server", "exec", "--no-proxy", "--",
         sys.executable, "-c", command, str(started)],
        stdin=subprocess.DEVNULL,
        start_new_session=True,
    )  # fmt: skip
    try:
        deadline = time.monotonic() + 60
        while not (started.exists() and started.read_text()):
            assert process.poll() is None
            assert time.monotonic() < deadline
            time.sleep(0.05)
        process.send_signal(signum)
        assert process.wait(60) == code
    finally:
        process.kill()
        process.wait()
    assert not Path(started.read_text()).exists()
    assert _leftovers(tmp_path) == []


@pytest.mark.usefixtures("fake_server")
def test_exec_does_not_run_the_command_when_the_start_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_QDASH", "crash")
    marker = tmp_path / "ran"
    argv = ["server", "exec", "--no-proxy", "--", "touch", str(marker)]
    assert cli.main(argv) == 1
    assert not marker.exists()
    assert _leftovers(tmp_path) == []


PROCESS_TREE = """
import pathlib, subprocess, sys, time
pids, wait, ignore = pathlib.Path(sys.argv[1]), sys.argv[2] == "wait", sys.argv[3] == "ignore"
code = "import pathlib, signal, sys, time\\n"
if ignore:
    code += "[signal.signal(s, signal.SIG_IGN) for s in (signal.SIGTERM, signal.SIGINT)]\\n"
code += "pathlib.Path(sys.argv[1]).touch(); time.sleep(120)"
ready = pids.with_suffix(".ready")
child = subprocess.Popen([sys.executable, "-c", code, str(ready)])
while not ready.exists():
    time.sleep(0.02)
pids.with_suffix(".tmp").write_text(str(child.pid))
pids.with_suffix(".tmp").rename(pids)
if wait:
    time.sleep(120)
"""


@pytest.mark.parametrize("descendant", ["stops", "ignore"])
@pytest.mark.parametrize("signum", [None, signal.SIGTERM, signal.SIGINT])
def test_no_descendant_outlives_the_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, signum: int | None, descendant: str
) -> None:
    monkeypatch.setattr(background, "COMMAND_STOP_TIMEOUT", 1.0)
    pids = tmp_path / "pids"
    signals: list[int] = []

    def interrupt() -> None:
        while not pids.exists():
            time.sleep(0.02)
        if signum is not None:
            signals.append(signum)

    watcher = threading.Thread(target=interrupt, daemon=True)
    watcher.start()
    mode = "exit" if signum is None else "wait"
    command = [sys.executable, "-c", PROCESS_TREE, str(pids), mode, descendant]
    code = background.run_command(command, os.environ, signals)
    watcher.join(timeout=10)

    assert wait_dead(int(pids.read_text()))
    if signum == signal.SIGINT:
        assert code != 0, "Python reports a KeyboardInterrupt"
    else:
        assert code == (0 if signum is None else 128 + signum)


def _never_launch(monkeypatch: pytest.MonkeyPatch) -> None:
    def launch(*_args: Any, **_kwargs: Any) -> None:
        pytest.fail("nothing may start")

    monkeypatch.setattr(background.BackgroundServer, "launch", launch)


@pytest.mark.parametrize(
    ("argv", "status", "message"),
    [
        (["exec", "--dev"], 2, "give the command after --"),
        (["exec", "--dev", "--"], 2, "give the command after --"),
        (["exec", "--ephemeral", "--home", "h", "--", "true"], 2, "--ephemeral uses a temporary"),
        (["exec", "--start-timeout", "0", "--", "true"], 2, "--start-timeout must be greater"),
        (["exec", "--", "no-such-command-of-qdash"], 127, "command not found"),
        (["start", "--external", "--detach"], 2, "--detach cannot be combined with --external"),
        (["start", "--external", "--json"], 2, "--json cannot be combined with --external"),
        (["start", "--external", "--ready-file", "r"], 2, "--ready-file cannot be combined"),
        (["start", "--external", "--demo-seeded"], 2, "--demo-seeded cannot be combined"),
        (["start", "--ready-file", "missing/r"], 2, "--ready-file must name a file"),
        (["logs", "--tail", "-1"], 2, "--tail must be 0 or more"),
    ],
)
def test_usage_errors_start_nothing(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
    status: int,
    message: str,
) -> None:
    _never_launch(monkeypatch)
    assert cli.main(["server", *argv]) == status
    assert message in capsys.readouterr().err


@pytest.mark.parametrize("option", ["--external", "--detach", "--json", "--ready-file=r"])
def test_exec_does_not_take_the_options_it_controls(
    monkeypatch: pytest.MonkeyPatch, option: str
) -> None:
    _never_launch(monkeypatch)
    with pytest.raises(SystemExit) as exc:
        cli.main(["server", "exec", option, "--", "true"])
    assert exc.value.code == 2


def _record_start(monkeypatch: pytest.MonkeyPatch) -> list[tuple[ServerOptions, LocalOptions, Any]]:
    calls: list[tuple[ServerOptions, LocalOptions, Any]] = []

    def run(server: ServerOptions, local: LocalOptions, console: Any, *, version: str) -> int:
        calls.append((server, local, console.file))
        return 0

    monkeypatch.setattr("qdash.runtime.local.runner.run_local_server", run)
    monkeypatch.setattr("qdash.runtime.bootstrap.demo_backend_problem", lambda: None)
    return calls


def test_a_foreground_json_start_keeps_stdout_for_the_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _record_start(monkeypatch)
    ready = tmp_path / "ready.json"
    assert cli.main(["server", "start", "--ephemeral", "--json", "--ready-file", str(ready)]) == 0
    [(_, local, stream)] = calls
    assert local == LocalOptions(ephemeral=True, ready_json=True, ready_file=ready)
    assert stream is sys.stderr


@pytest.mark.parametrize("options", [["--demo-seeded"], ["--demo", "--demo-seeded"]])
def test_demo_seeded_implies_the_demo(monkeypatch: pytest.MonkeyPatch, options: list[str]) -> None:
    calls = _record_start(monkeypatch)
    assert cli.main(["server", "start", "--ephemeral", *options]) == 0
    assert calls[0][1] == LocalOptions(ephemeral=True, demo=True, demo_seeded=True)


def _mise_command(task: str) -> list[str]:
    config = tomllib.loads((ROOT / "mise.toml").read_text())
    command = shlex.split(config["tasks"][task]["run"])
    entry = command.index("qdash")
    assert {"--all-packages", "--all-extras"} <= set(command[:entry])
    return command[entry + 1 :]


def test_mise_dev_api_runs_only_the_api(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _record_start(monkeypatch)
    assert cli.main(_mise_command("dev-api")) == 0
    server, local, _stream = calls[0]
    assert server == ServerOptions(dev=True, ui=False)
    assert local == LocalOptions(
        ephemeral=True, demo=True, worker=False, mcp=False, agent=False, show_login=True
    )


def test_mise_dev_agent_starts_a_seeded_demo_in_the_background(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls = _record_start(monkeypatch)
    # As in the background process, which is given the same arguments.
    monkeypatch.setenv(HANDOFF_ENV, str(tmp_path))
    assert cli.main(_mise_command("dev-agent")) == 0
    server, local, stream = calls[0]
    assert server == ServerOptions(dev=True)
    assert local == LocalOptions(
        ephemeral=True, demo=True, demo_seeded=True, show_login=False, handoff=tmp_path
    )
    assert stream is sys.stdout, "it is the start log; the waiting process prints the JSON"
    assert HANDOFF_ENV not in os.environ, "the services do not inherit it"


def _state(home: Path, **changes: Any) -> InstanceState:
    pid = os.getpid()
    logs = InstanceLayout(home).logs_dir
    values: dict[str, Any] = {
        "mode": "local persistent",
        "home": str(home),
        "ephemeral": False,
        "started_at": 1.0,
        "supervisor": ProcessRecord("Supervisor", pid, process_started(pid)),
        "services": [
            ProcessRecord("MongoDB", pid, process_started(pid), "127.0.0.1:3", f"{logs}/mongod.log")
        ],
        "ports": {"api": 1, "mongo": 3},
        "instance_id": "id",
        **changes,
    }
    return InstanceState(**values)


def _status(home: Path, capsys: pytest.CaptureFixture[str]) -> tuple[int, dict[str, Any]]:
    status = cli.main(["server", "status", "--home", str(home), "--json"])
    return status, json.loads(capsys.readouterr().out)


def test_status_json_of_each_state(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    layout = InstanceLayout((tmp_path / "home").resolve())
    status, absent = _status(layout.home, capsys)
    assert (status, absent["running"], absent["starting"]) == (3, False, False)
    assert absent["error"] is None

    with instance_lock(layout):
        status, early = _status(layout.home, capsys)
        assert (status, early["running"], early["starting"]) == (0, False, True)

        write_state(layout.state_file, _state(layout.home, ready=False))
        status, starting = _status(layout.home, capsys)
        assert (status, starting["running"], starting["starting"]) == (0, False, True)

        write_state(layout.state_file, _state(layout.home, dev=True))
        status, running = _status(layout.home, capsys)
        assert (status, running["running"], running["starting"]) == (0, True, False)
        assert running["mode"] == "persistent"
        assert running["supervisor"] == {"pid": os.getpid(), "status": "running"}
        assert running["services"] == [
            {
                "name": "MongoDB",
                "pid": os.getpid(),
                "status": "running",
                "log_file": f"{layout.logs_dir}/mongod.log",
            }
        ]
        assert running["urls"]["api_url"] == "http://127.0.0.1:1/api"

        layout.state_file.write_text("{")
        status, corrupt = _status(layout.home, capsys)
        assert status == 1
        assert "corrupt" in corrupt["error"]
    assert set(absent) == set(early) == set(running) == set(corrupt)

    gone = ProcessRecord("Supervisor", 0, None)
    write_state(layout.state_file, _state(layout.home, supervisor=gone, services=[]))
    status, stale = _status(layout.home, capsys)
    assert (status, stale["running"], stale["urls"]["url"]) == (3, False, None)


@pytest.fixture
def logged_home(tmp_path: Path) -> Path:
    home = (tmp_path / "home").resolve()
    layout = InstanceLayout(home)
    layout.logs_dir.mkdir(parents=True)
    write_state(layout.state_file, _state(home))
    (layout.logs_dir / "mongod.log").write_text("".join(f"line {n}\n" for n in range(150)))
    (layout.logs_dir / "server.log").write_bytes(b"started\nbroken \xff byte\n")
    (home / "secret.log").write_text("top secret\n")
    (layout.logs_dir / "link.log").symlink_to(home / "secret.log")
    return home


def _logs(home: Path, capsys: pytest.CaptureFixture[str], *options: str) -> tuple[int, str, str]:
    status = cli.main(["server", "logs", "--home", str(home), *options])
    return status, *capsys.readouterr()


def test_logs_show_the_end_of_each_log(
    logged_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    status, out, _err = _logs(logged_home, capsys)
    assert status == 0
    assert f"==> mongod ({logged_home}/logs/mongod.log) <==\nline 50\n" in out
    assert "started\nbroken � byte\n" in out
    assert "secret" not in out, "a symbolic link is not followed"

    status, out, _err = _logs(logged_home, capsys, "--list")
    assert [line.split()[0] for line in out.splitlines()] == ["mongod", "server"]


@pytest.mark.parametrize("name", ["mongod", "mongod.log", "MongoDB"])
def test_logs_of_one_service_as_json(
    logged_home: Path, capsys: pytest.CaptureFixture[str], name: str
) -> None:
    _status, out, _err = _logs(logged_home, capsys, "--service", name, "--tail", "2", "--json")
    assert json.loads(out) == {
        "home": str(logged_home),
        "logs_dir": f"{logged_home}/logs",
        "services": {
            "mongod": {
                "path": f"{logged_home}/logs/mongod.log",
                "lines": ["line 148", "line 149"],
            }
        },
    }


@pytest.mark.parametrize("name", ["../secret", "../secret.log", "/etc/passwd", "link", "", "nope"])
def test_logs_never_leave_the_logs_directory(
    logged_home: Path, capsys: pytest.CaptureFixture[str], name: str
) -> None:
    status, out, err = _logs(logged_home, capsys, "--service", name)
    assert status == 1
    assert out == ""
    assert "available: mongod, server" in err


def test_a_linked_logs_directory_is_refused(
    logged_home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    logs = logged_home / "logs"
    outside = tmp_path / "outside"
    logs.rename(outside)
    logs.symlink_to(outside)
    for options in ([], ["--list"], ["--json"], ["--service", "mongod"]):
        status, out, err = _logs(logged_home, capsys, *options)
        assert (status, out) == (1, "")
        assert "not a readable directory of its own" in err


@pytest.mark.parametrize("swap", ["link", "fifo"])
def test_a_log_swapped_after_it_was_listed_is_refused(
    logged_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    swap: str,
) -> None:
    list_names = log_reader._log_names

    def swapped(directory: int) -> list[str]:
        names = list_names(directory)
        log = logged_home / "logs" / "mongod.log"
        log.unlink()
        if swap == "link":
            log.symlink_to(logged_home / "secret.log")
        else:
            os.mkfifo(log)
        return names

    monkeypatch.setattr(log_reader, "_log_names", swapped)
    status, out, err = _logs(logged_home, capsys, "--service", "mongod")
    assert (status, out) == (1, "")
    assert "mongod.log" in err


@pytest.mark.parametrize("options", [[], ["--json"]])
def test_logs_hide_credentials_and_terminal_sequences(
    logged_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    options: list[str],
) -> None:
    layout = InstanceLayout(logged_home)
    layout.config_dir.mkdir()
    secrets = {
        "mongo": "m0ngo-generated", "admin": "adm1n-generated", "agent": "agent-shared-value",
        "shell": "synthetic-shell-value", "env-file": "synthetic-file-value",
    }  # fmt: skip
    for path, name in (
        (layout.credentials_file, "mongo"),
        (layout.admin_credentials_file, "admin"),
    ):
        path.write_text(json.dumps({"username": "u", "password": secrets[name]}))
    layout.agent_token_file.write_text(secrets["agent"])
    monkeypatch.setenv("OPENAI_API_KEY", secrets["shell"])
    (logged_home / ".env").write_text(f"SLACK_BOT_TOKEN={secrets['env-file']}\n")
    lines = [
        *(f"value {secret} in use" for secret in secrets.values()),
        "Authorization: Bearer abc.def",
        "GET http://user:pw@db.example/x",
        "\x1b[31mred\x1b[0m alert\x07",
        "plain line",
    ]
    (layout.logs_dir / "server.log").write_text("\n".join(lines) + "\n")

    status, out, _err = _logs(logged_home, capsys, "--service", "server", *options)

    assert status == 0
    for hidden in (*secrets.values(), "abc.def", "pw@", "\x1b", "\\u001b", "\x07", "\\u0007"):
        assert hidden not in out
    assert out.count("<redacted>") == 7
    assert "red alert" in out
    assert "plain line" in out


def test_logs_without_an_instance(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    status, out, err = _logs(tmp_path / "none", capsys, "--json")
    assert (status, out) == (1, "")
    assert "no logs in" in err


def test_a_foreground_json_start_prints_one_line_once_ready(tmp_path: Path) -> None:
    process = subprocess.Popen(  # noqa: S603 - this interpreter, fixed arguments
        [sys.executable, str(Path(fake_qdash.__file__)),
         "server", "start", "--ephemeral", "--no-proxy", "--json"],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )  # fmt: skip
    try:
        assert process.stdout is not None
        report = json.loads(process.stdout.readline())
        assert set(report) == REPORT_KEYS
        assert report["pid"] == process.pid
        process.send_signal(signal.SIGTERM)
        out, err = process.communicate(timeout=60)
    finally:
        process.kill()
        process.wait()
    assert (process.returncode, out) == (0, "")
    assert "QDash is running" in err
    assert fake_qdash.PASSWORD not in err
    assert _leftovers(tmp_path) == []
