"""The local runtime: ports, child environments, steps, credentials, and a full foreground run."""

from __future__ import annotations

import io
import json
import os
import signal
import socket
import sys
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from typing_extensions import override

from qdash.runtime import console as ui
from qdash.runtime.bootstrap import AdminCredentials, write_admin_credentials
from qdash.runtime.instance import InstanceLayout, read_state
from qdash.runtime.local import env as local_env
from qdash.runtime.local import mongo as local_mongo
from qdash.runtime.local import plan as local_plan
from qdash.runtime.local import ports as local_ports
from qdash.runtime.local import runner as local
from qdash.runtime.local.caddy import ProxyPlan
from qdash.runtime.local.mcp import McpPlan
from qdash.runtime.local.mongo import MongoCredentials
from qdash.runtime.local.plan import Plan
from qdash.runtime.local.ports import Ports
from qdash.runtime.local.runner import LocalOptions
from qdash.runtime.processes import pid_alive
from qdash.runtime.server import ServerOptions
from qdash.runtime.supervisor import ServiceSpec, Step

PASSWORD = "pa55-Wo4d-never-printed"  # noqa: S105 - a test value checked to stay hidden
CREDENTIALS = MongoCredentials("qdash-local", PASSWORD)

_ENV_NAMES = (
    "API_PORT",
    "CALIB_DATA_PATH",
    "QDASH_LOG_DIR",
    "QDASH_HOME",
    "MONGO_DB_NAME",
    "MONGO_INITDB_ROOT_USERNAME",
    "MONGO_INITDB_ROOT_PASSWORD",
    "NO_COLOR",
    "CLIENT_URL",
    "QDASH_PREFECT_PUBLIC_URL",
    "QDASH_CONFIG_OVERRIDE_DIR",
    "DEFAULT_BACKEND",
    "CI",
)


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _ENV_NAMES:
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)


def _plan(tmp_path: Path, ui_dir: Path | None = None) -> Plan:
    return Plan(
        layout=InstanceLayout(tmp_path / "home"),
        ports=Ports(api=15715, prefect=14200, mongo=17018),
        mongod=Path("/opt/mongodb/bin/mongod"),
        mongod_version="9.0.8",
        credentials=CREDENTIALS,
        ui_dir=ui_dir,
    )


def test_persistent_ports_use_defaults_and_api_port() -> None:
    direct = LocalOptions(proxy=False)
    assert local_ports.resolve_ports(ServerOptions(), direct, {}) == Ports(5714, 4200, 27018)
    pick = iter([6715, 8003]).__next__
    proxied = local_ports.resolve_ports(ServerOptions(), LocalOptions(), {}, pick=pick)
    assert proxied == Ports(5714, 4200, 27018, api_internal=6715, mcp_internal=8003)
    assert (
        local_ports.resolve_ports(ServerOptions(), LocalOptions(), {"API_PORT": "6000"}).api == 6000
    )
    assert local_ports.resolve_ports(
        ServerOptions(port=1),
        LocalOptions(mongo_port=2, prefect_port=3, proxy=False),
        {"MONGO_PORT": "9"},
    ) == Ports(1, 3, 2)


def test_ephemeral_ports_are_free_and_distinct() -> None:
    picks = iter([5000, 5000, 5000, 6000, 7000, 6000, 8000, 5000, 9000])
    ports = local_ports.resolve_ports(
        ServerOptions(), LocalOptions(ephemeral=True), {}, pick=lambda: next(picks)
    )
    assert ports == Ports(api=5000, prefect=6000, mongo=7000, api_internal=8000, mcp_internal=9000)
    explicit = local_ports.resolve_ports(
        ServerOptions(port=8000),
        LocalOptions(ephemeral=True, proxy=False),
        {},
        pick=iter([8000, 1, 2]).__next__,
    )
    assert explicit == Ports(api=8000, prefect=1, mongo=2)


def test_service_env_points_every_child_at_the_local_services(tmp_path: Path) -> None:
    plan = _plan(tmp_path)
    inherited = {
        "PATH": "/usr/bin",
        "MONGO_INITDB_ROOT_PASSWORD": "compose-password",
        "PREFECT_API_URL": "http://prefect-server:4200/api",
    }
    plain = local.service_env(plan.layout, plan.ports, None, inherited)
    assert "MONGO_INITDB_ROOT_PASSWORD" not in plain, "mongod and Prefect never get credentials"
    assert plain["MONGO_HOST"] == "127.0.0.1"
    assert plain["MONGO_PORT"] == "17018"
    assert plain["PREFECT_API_URL"] == "http://127.0.0.1:14200/api"
    assert plain["PREFECT_HOME"] == str(plan.layout.prefect_dir)
    assert plain["PREFECT_API_DATABASE_CONNECTION_URL"] == (
        f"sqlite+aiosqlite:///{plan.layout.prefect_dir / 'prefect.db'}"
    )
    assert plain["PREFECT_SERVER_API_HOST"] == "127.0.0.1"
    assert plain["QDASH_LOG_DIR"] == str(plan.layout.logs_dir)
    assert plain["CALIB_DATA_PATH"] == str(plan.layout.calib_dir)
    assert plain["PATH"].split(os.pathsep)[0] == str(Path(sys.executable).parent)

    with_db = local.service_env(plan.layout, plan.ports, CREDENTIALS, inherited)
    assert with_db["MONGO_INITDB_ROOT_USERNAME"] == "qdash-local"
    assert with_db["MONGO_INITDB_ROOT_PASSWORD"] == PASSWORD


def test_service_env_keeps_explicit_directories(tmp_path: Path) -> None:
    plan = _plan(tmp_path)
    env = local.service_env(
        plan.layout, plan.ports, None, {"CALIB_DATA_PATH": "/lab/calib", "QDASH_LOG_DIR": "/l"}
    )
    assert env["CALIB_DATA_PATH"] == "/lab/calib"
    assert env["QDASH_LOG_DIR"] == "/l"


def test_steps_run_in_dependency_order(tmp_path: Path) -> None:
    steps = local_plan.build_steps(_plan(tmp_path), ServerOptions(), LocalOptions())
    assert [step.name for step in steps] == [
        "MongoDB", "Prefect server", "Database migrations", "First-run setup", "QDash API/UI",
        "QDash worker",
    ]  # fmt: skip
    mongo = steps[0]
    assert isinstance(mongo, ServiceSpec)
    assert mongo.argv[:1] == ["/opt/mongodb/bin/mongod"]
    for flag in ("--auth", "--nounixsocket"):
        assert flag in mongo.argv
    assert mongo.argv[mongo.argv.index("--bind_ip") + 1] == "127.0.0.1"
    assert "MONGO_INITDB_ROOT_PASSWORD" not in mongo.env
    prefect = steps[1]
    assert prefect.argv[-4:] == ["--host", "127.0.0.1", "--port", "14200"]
    assert PASSWORD not in " ".join(arg for step in steps for arg in step.argv)


@pytest.mark.parametrize(
    ("dev", "options", "expected"),
    [
        (True, LocalOptions(ephemeral=True, demo=True), True),
        (True, LocalOptions(ephemeral=True, demo=True, worker=False), False),
        (True, LocalOptions(ephemeral=True), False),
        (True, LocalOptions(demo=True), False),
        (False, LocalOptions(ephemeral=True, demo=True), False),
    ],
)
def test_only_ephemeral_dev_demos_with_a_worker_deploy_a_workflow(
    tmp_path: Path, dev: bool, options: LocalOptions, expected: bool
) -> None:
    steps = local_plan.build_steps(_plan(tmp_path), ServerOptions(dev=dev), options)
    setup = next(step for step in steps if step.name == "First-run setup")
    assert ("--demo-workflow" in setup.argv) is expected


def test_steps_without_worker_or_migrations(tmp_path: Path) -> None:
    steps = local_plan.build_steps(
        _plan(tmp_path), ServerOptions(skip_migrations=True), LocalOptions(worker=False)
    )
    assert [step.name for step in steps] == [
        "MongoDB", "Prefect server", "First-run setup", "QDash API/UI",
    ]  # fmt: skip


@pytest.mark.parametrize(
    ("options", "ui_dir", "expected", "absent"),
    [
        (ServerOptions(), None, ["--external", "--skip-migrations", "--no-banner"], ["--no-ui"]),
        (ServerOptions(ui=False), None, ["--no-ui"], ["--ui-dir"]),
        (ServerOptions(reload=True), Path("/ui/dist"), ["--reload", "--ui-dir", "/ui/dist"], []),
        (ServerOptions(dev=True, reload=True), None, ["--dev"], ["--reload"]),
        (ServerOptions(host="0.0.0.0", workers=2), None, ["0.0.0.0", "2"], []),  # noqa: S104
    ],
)
def test_api_argv(
    options: ServerOptions, ui_dir: Path | None, expected: list[str], absent: list[str]
) -> None:
    argv = local_plan.api_argv(options, ui_dir, 15715)
    assert argv[:5] == [sys.executable, "-m", "qdash.cli", "server", "start"]
    for item in expected:
        assert item in argv
    for item in absent:
        assert item not in argv


def _sleeper(name: str, layout: InstanceLayout) -> ServiceSpec:
    return ServiceSpec(
        name=name,
        argv=[sys.executable, "-c", "import time; time.sleep(60)"],
        env=dict(os.environ),
        log_name=f"{name.split(maxsplit=1)[0].lower()}.log",
        ready=lambda: True,
        stop_timeout=5.0,
        address=f"http://127.0.0.1:{15715 if name == 'QDash API/UI' else 1}",
    )


@pytest.fixture
def fake_stack(monkeypatch: pytest.MonkeyPatch) -> list[Plan]:
    """Replace mongod resolution and the real services with sleeping Python children."""
    plans: list[Plan] = []

    def prepare(server: ServerOptions, options: LocalOptions, layout: InstanceLayout,
                ports: Ports, reporter: local.ConsoleReporter,
                cancelled: Any = None) -> Plan:  # fmt: skip
        layout.create()
        credentials = local_mongo.load_or_create_credentials(layout.credentials_file)
        plan = Plan(layout, ports, Path("/m/mongod"), "9.0.8", credentials, None)
        plans.append(plan)
        return plan

    def build_steps(plan: Plan, server: ServerOptions, options: LocalOptions) -> list[Step]:
        return [_sleeper(name, plan.layout) for name in ("MongoDB", "QDash API/UI")]

    monkeypatch.setattr(local, "prepare", prepare)
    monkeypatch.setattr(local, "build_steps", build_steps)
    return plans


class _Stream(io.StringIO):
    """An output stream that is a terminal or not, whatever the console's colour setting."""

    def __init__(self, *, tty: bool) -> None:
        super().__init__()
        self._tty = tty

    @override
    def isatty(self) -> bool:
        return self._tty


def _run_until_ready(
    monkeypatch: pytest.MonkeyPatch,
    home: Path,
    server: ServerOptions,
    options: LocalOptions,
    stop: Any,
    *,
    terminal: bool = False,
    colour: bool | None = False,
) -> tuple[int, str, list[Any]]:
    """Run the foreground server; ``stop(event)`` is called once it has entered ``wait()``.

    ``server.json`` already lists a service while that service's readiness check runs, so
    watching the file could stop a startup still in progress. Entering
    :meth:`Supervisor.wait` is the moment every step has succeeded.
    """
    stream = _Stream(tty=terminal)
    seen: list[Any] = []
    event = threading.Event()
    waiting = threading.Event()
    done = threading.Event()
    original_wait = local.Supervisor.wait

    def wait(self: local.Supervisor) -> str | None:
        waiting.set()
        return original_wait(self)

    monkeypatch.setattr(local.Supervisor, "wait", wait)

    def watch() -> None:
        while not waiting.wait(0.1):
            if done.is_set():
                return
        state = read_state(InstanceLayout(home.resolve()).state_file)
        if state is not None:
            seen.append(state)
        stop(event)

    watcher = threading.Thread(target=watch, daemon=True)
    watcher.start()
    try:
        status = local.run_local_server(
            server, options, ui.make_console(stream, colour=colour), stop_event=event
        )
    finally:
        done.set()
        watcher.join(timeout=10)
    return status, stream.getvalue(), seen


def _set(event: threading.Event) -> None:
    event.set()


def test_ephemeral_run_stops_on_sigterm_and_deletes_its_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_stack: list[Plan]
) -> None:
    home = tmp_path / "ephemeral-home"
    home.mkdir()
    monkeypatch.setattr(local.tempfile, "mkdtemp", lambda prefix: str(home))

    def sigterm(_event: threading.Event) -> None:
        # Delivered to the main thread, where stop_on_signals installed its handler.
        os.kill(os.getpid(), signal.SIGTERM)

    in_main = threading.current_thread() is threading.main_thread()
    status, out, seen = _run_until_ready(
        monkeypatch,
        home,
        ServerOptions(),
        LocalOptions(ephemeral=True),
        sigterm if in_main else _set,
    )
    assert status == 0
    assert seen, "the state file listed both services while running"
    assert [record.name for record in seen[0].services] == ["MongoDB", "QDash API/UI"]
    assert not home.exists(), "the ephemeral home is deleted on exit"
    assert ui.MODE_EPHEMERAL in out
    assert "Stopping QDash API/UI" in out
    assert out.index("Stopping QDash API/UI") < out.index("Stopping MongoDB")
    assert "Ephemeral data deleted" in out
    assert PASSWORD not in out
    password = fake_stack[0].credentials.password
    assert password not in out
    assert all(password not in record.address for record in seen[0].services)


def test_persistent_run_keeps_data_and_hides_credentials(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fake_stack: list[Plan],
    capsys: pytest.CaptureFixture[str],
) -> None:
    home = tmp_path / "home"
    status, out, seen = _run_until_ready(
        monkeypatch, home, ServerOptions(), LocalOptions(home=home), _set
    )
    assert status == 0
    assert home.is_dir()
    password = fake_stack[0].credentials.password
    assert password not in out
    assert seen
    assert password not in seen[0].to_json()
    assert not (home / "run" / "server.json").exists(), "the state is removed after a stop"
    assert local.server_status(home, ui.make_console(io.StringIO(), colour=False)) == 3


ADMIN_PASSWORD = "adm1n-[bold]generated"  # noqa: S105 - a test value; markup must stay literal


@pytest.fixture
def bootstrap_login(monkeypatch: pytest.MonkeyPatch, fake_stack: list[Plan]) -> None:
    """Write the admin login while the services start, as the bootstrap step does."""
    original_start = local.Supervisor.start

    def start(self: local.Supervisor) -> None:
        original_start(self)
        path = self.layout.admin_credentials_file
        if not path.exists():
            write_admin_credentials(path, AdminCredentials("admin", ADMIN_PASSWORD))

    monkeypatch.setattr(local.Supervisor, "start", start)


@pytest.mark.usefixtures("bootstrap_login")
def test_a_terminal_shows_the_generated_login_only_on_the_first_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    status_output = _Stream(tty=True)

    def status_then_stop(event: threading.Event) -> None:
        local.server_status(home, ui.make_console(status_output))
        event.set()

    def run() -> tuple[int, str, list[Any]]:
        return _run_until_ready(
            monkeypatch,
            home,
            ServerOptions(),
            LocalOptions(home=home),
            status_then_stop,
            terminal=True,
            colour=None,
        )

    status, first, seen = run()
    assert status == 0
    assert "User ID      admin" in first
    assert first.count(ADMIN_PASSWORD) == 1
    assert "Change the password in Settings" in first
    assert seen[0].paths["Admin login"].endswith("admin-credentials.json (0600, not shown)")
    assert ADMIN_PASSWORD not in seen[0].to_json()
    for log in (home / "logs").rglob("*"):
        assert log.is_dir() or ADMIN_PASSWORD not in log.read_text()

    status, second, _seen = run()
    assert status == 0
    assert ADMIN_PASSWORD not in second
    assert "not shown" in second
    assert ADMIN_PASSWORD not in status_output.getvalue()


@pytest.mark.usefixtures("bootstrap_login")
def test_no_color_on_a_terminal_still_shows_the_generated_login(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NO_COLOR", "1")
    home = tmp_path / "home"
    status, out, _seen = _run_until_ready(
        monkeypatch,
        home,
        ServerOptions(),
        LocalOptions(home=home),
        _set,
        terminal=True,
        colour=None,
    )
    assert status == 0
    assert "\x1b[" not in out
    assert out.count(ADMIN_PASSWORD) == 1


@pytest.mark.usefixtures("bootstrap_login")
@pytest.mark.parametrize(
    ("terminal", "colour", "show_login", "ci"),
    [
        (False, False, None, None),
        (False, True, None, None),
        (True, True, False, None),
        (True, True, None, "true"),
        (True, True, None, ""),
    ],
    ids=["not-a-terminal", "colour-without-a-terminal", "no-show-login", "ci", "empty-ci"],
)
def test_the_generated_login_stays_hidden(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    terminal: bool,
    colour: bool,
    show_login: bool | None,
    ci: str | None,
) -> None:
    if ci is not None:
        monkeypatch.setenv("CI", ci)
    home = tmp_path / "home"
    status, out, _seen = _run_until_ready(
        monkeypatch,
        home,
        ServerOptions(),
        LocalOptions(home=home, show_login=show_login),
        _set,
        terminal=terminal,
        colour=colour,
    )
    assert status == 0
    assert (home / "config/admin-credentials.json").exists()
    assert ADMIN_PASSWORD not in out
    assert "not shown" in out


@pytest.mark.usefixtures("bootstrap_login")
@pytest.mark.parametrize("show_login", [None, True])
def test_a_json_start_never_shows_the_login_on_a_terminal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    show_login: bool | None,
) -> None:
    home = tmp_path / "ephemeral-home"
    home.mkdir()
    monkeypatch.setattr(local.tempfile, "mkdtemp", lambda prefix: str(home))
    monkeypatch.setattr(local, "validate_vite_options", lambda *_args, **_kwargs: False)

    def run(*, ready_json: bool) -> tuple[int, str, list[Any]]:
        home.mkdir(exist_ok=True)
        options = LocalOptions(ephemeral=True, show_login=show_login, ready_json=ready_json)
        return _run_until_ready(
            monkeypatch, home, ServerOptions(dev=True), options, _set, terminal=True
        )

    status, out, _seen = run(ready_json=False)
    assert (status, out.count(ADMIN_PASSWORD)) == (0, 1), "the same start shows it without --json"
    capsys.readouterr()

    status, out, _seen = run(ready_json=True)
    assert status == 0
    assert json.loads(capsys.readouterr().out)["home"] == str(home)
    assert ADMIN_PASSWORD not in out
    assert "User ID" not in out


def test_no_login_is_shown_when_none_was_generated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_stack: list[Plan]
) -> None:
    """With ``QDASH_ADMIN_USERNAME`` or existing users the bootstrap writes no login."""
    home = tmp_path / "home"
    status, out, _seen = _run_until_ready(
        monkeypatch, home, ServerOptions(), LocalOptions(home=home), _set, terminal=True
    )
    assert status == 0
    assert "Initial admin login" not in out


@pytest.mark.parametrize("problem", ["malformed", "unreadable"])
def test_an_unusable_login_file_does_not_stop_the_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_stack: list[Plan], problem: str
) -> None:
    original_start = local.Supervisor.start

    def start(self: local.Supervisor) -> None:
        original_start(self)
        path = self.layout.admin_credentials_file
        if problem == "malformed":
            path.write_text(f'{{"password": "{ADMIN_PASSWORD}"', encoding="utf-8")
        else:
            # Reading a directory raises OSError, also when the tests run as root.
            path.mkdir()

    monkeypatch.setattr(local.Supervisor, "start", start)
    home = tmp_path / "home"
    status, out, _seen = _run_until_ready(
        monkeypatch, home, ServerOptions(), LocalOptions(home=home), _set, terminal=True
    )
    assert status == 0
    assert "Could not read the admin login" in out
    assert ADMIN_PASSWORD not in out


def test_a_running_instance_rejects_a_second_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_stack: list[Plan]
) -> None:
    home = tmp_path / "home"
    results: list[tuple[int, str]] = []

    def second_start(event: threading.Event) -> None:
        stream = io.StringIO()
        status = local.run_local_server(
            ServerOptions(), LocalOptions(home=home), ui.make_console(stream, colour=False)
        )
        results.append((status, stream.getvalue()))
        event.set()

    status, _out, _seen = _run_until_ready(
        monkeypatch, home, ServerOptions(), LocalOptions(home=home), second_start
    )
    assert status == 0
    assert results[0][0] == 1
    assert "already running" in results[0][1]


def test_status_shows_states_without_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_stack: list[Plan]
) -> None:
    home = tmp_path / "home"
    outputs: list[tuple[int, str]] = []

    def status_then_stop(event: threading.Event) -> None:
        stream = io.StringIO()
        code = local.server_status(home, ui.make_console(stream, colour=False))
        outputs.append((code, stream.getvalue()))
        event.set()

    _run_until_ready(monkeypatch, home, ServerOptions(), LocalOptions(home=home), status_then_stop)
    code, out = outputs[0]
    assert code == 0
    assert "QDash is running" in out
    assert "running" in out
    assert "http://127.0.0.1:15715/api" in out
    assert fake_stack[0].credentials.password not in out
    assert "not shown" in out


@pytest.mark.parametrize("ephemeral", [False, True])
def test_a_failed_start_returns_1_and_leaves_no_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_stack: list[Plan], ephemeral: bool
) -> None:
    def failing_steps(plan: Plan, server: ServerOptions, options: LocalOptions) -> list[Step]:
        crash = ServiceSpec(
            name="QDash API/UI",
            argv=[sys.executable, "-c", "print('missing dependency'); raise SystemExit(5)"],
            env=dict(os.environ),
            log_name="server.log",
            ready=lambda: False,
        )
        return [_sleeper("MongoDB", plan.layout), crash]

    monkeypatch.setattr(local, "build_steps", failing_steps)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(local.tempfile, "mkdtemp", lambda prefix: str(home))
    stream = io.StringIO()
    status = local.run_local_server(
        ServerOptions(),
        LocalOptions(home=home, ephemeral=ephemeral),
        ui.make_console(stream, colour=False),
    )
    assert status == 1
    output = stream.getvalue()
    assert "exited with status 5" in output
    if ephemeral:
        assert output.index("missing dependency") < output.index("Rolling back")
        assert not home.exists()
    else:
        assert "missing dependency" not in output
        assert (home / "logs/server.log").read_text().strip() == "missing dependency"
    assert not (home / "run" / "server.json").exists()


def test_status_and_stop_without_an_instance(tmp_path: Path) -> None:
    stream = io.StringIO()
    console = ui.make_console(stream, colour=False)
    assert local.server_status(tmp_path, console) == 3
    assert local.server_stop(tmp_path, console) == 0
    assert "No local QDash server" in stream.getvalue()


def test_stop_on_signals_restores_the_handlers() -> None:
    if threading.current_thread() is not threading.main_thread():
        pytest.skip("signal handlers can only be installed in the main thread")
    before = signal.getsignal(signal.SIGTERM)
    event = threading.Event()
    with local.stop_on_signals(event):
        os.kill(os.getpid(), signal.SIGTERM)
        assert event.wait(5)
    assert signal.getsignal(signal.SIGTERM) == before


def test_connect_host() -> None:
    assert local_ports.connect_host("0.0.0.0") == "127.0.0.1"  # noqa: S104
    assert local_ports.connect_host("192.0.2.1") == "192.0.2.1"


INHERITED_PREFECT = {
    "PREFECT_SERVER_DATABASE_CONNECTION_URL": "postgresql+asyncpg://p:prefect@db:5432/prefect",
    "PREFECT_API_DATABASE_CONNECTION_URL": "postgresql+asyncpg://p:prefect@db:5432/other",
    "PREFECT_SERVER_DATABASE_PASSWORD": "prefect",
    "PREFECT_API_DATABASE_HOST": "db",
    "PREFECT_API_KEY": "pnu_cloud_key",
    "PREFECT_PROFILES_PATH": "/elsewhere/profiles.toml",
    "PREFECT_API_URL": "http://prefect-server:4200/api",
}


@pytest.mark.parametrize("ephemeral", [False, True])
def test_inherited_prefect_database_never_reaches_the_managed_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ephemeral: bool
) -> None:
    """Prefect prefers PREFECT_SERVER_DATABASE_CONNECTION_URL over the PREFECT_API_ alias."""
    for name, value in INHERITED_PREFECT.items():
        monkeypatch.setenv(name, value)
    plan = _plan(tmp_path)
    sqlite = f"sqlite+aiosqlite:///{plan.layout.prefect_dir / 'prefect.db'}"
    steps = local_plan.build_steps(plan, ServerOptions(), LocalOptions(ephemeral=ephemeral))
    for step in steps:
        env = step.env
        assert env["PREFECT_SERVER_DATABASE_CONNECTION_URL"] == sqlite
        assert env["PREFECT_API_DATABASE_CONNECTION_URL"] == sqlite
        assert env["PREFECT_API_URL"] == "http://127.0.0.1:14200/api"
        for name in (
            "PREFECT_SERVER_DATABASE_PASSWORD",
            "PREFECT_API_DATABASE_HOST",
            "PREFECT_API_KEY",
            "PREFECT_PROFILES_PATH",
        ):
            assert name not in env, f"{name} leaks into {step.name}"


def test_an_error_after_startup_stops_services_before_deleting_the_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_stack: list[Plan]
) -> None:
    home = tmp_path / "ephemeral-home"
    home.mkdir()
    monkeypatch.setattr(local.tempfile, "mkdtemp", lambda prefix: str(home))
    events: list[str] = []
    pids: list[int] = []

    def broken_summary(*_args: Any, **_kwargs: Any) -> None:
        msg = "terminal went away"
        raise RuntimeError(msg)

    original_shutdown = local.Supervisor.shutdown

    def shutdown(self: local.Supervisor, *, rollback: bool = False) -> None:
        pids.extend(record.pid for record in self.records())
        events.append("shutdown")
        original_shutdown(self, rollback=rollback)

    original_delete_home = local.delete_home

    def delete_home(path: Path, **kwargs: Any) -> bool:
        events.append("delete_home")
        assert all(not pid_alive(pid) for pid in pids), "services must be stopped first"
        return original_delete_home(path, **kwargs)

    monkeypatch.setattr(local.ui, "print_summary", broken_summary)
    monkeypatch.setattr(local.Supervisor, "shutdown", shutdown)
    monkeypatch.setattr(local, "delete_home", delete_home)
    stream = io.StringIO()
    status = local.run_local_server(
        ServerOptions(),
        LocalOptions(ephemeral=True),
        ui.make_console(stream, colour=False),
        stop_event=threading.Event(),
    )
    assert status == 1
    assert "terminal went away" in stream.getvalue()
    assert events[0] == "shutdown"
    assert events[-1] == "delete_home"
    assert len(pids) == 2
    assert not home.exists()


def _busy(*ports: int) -> Any:
    return lambda port: port in ports


def test_busy_defaults_move_to_the_next_free_port() -> None:
    ports, notices = local_ports.avoid_busy_defaults(
        Ports(5715, 4200, 27018), set(), in_use=_busy(5715, 5716, 27018)
    )
    assert ports == Ports(api=5717, prefect=4200, mongo=27019)
    assert notices == [
        "Port 5715 for QDash API/UI is in use; using 5717 instead.",
        "Port 27018 for MongoDB is in use; using 27019 instead.",
    ]


def test_fallbacks_never_collide_with_other_services() -> None:
    ports, notices = local_ports.avoid_busy_defaults(
        Ports(api=4201, prefect=4200, mongo=4200), {"api"}, in_use=_busy(4200)
    )
    assert ports == Ports(api=4201, prefect=4202, mongo=4203)
    assert len(notices) == 2


def test_explicit_ports_are_never_moved() -> None:
    ports, notices = local_ports.avoid_busy_defaults(
        Ports(5715, 4200, 27018), {"api", "prefect", "mongo"}, in_use=_busy(5715, 4200, 27018)
    )
    assert ports == Ports(5715, 4200, 27018)
    assert notices == []


def test_explicit_ports_come_from_options_and_api_port() -> None:
    assert local.explicit_ports(ServerOptions(), LocalOptions(), {}) == set()
    assert local.explicit_ports(
        ServerOptions(port=1), LocalOptions(mongo_port=2, prefect_port=3), {}
    ) == {"api", "prefect", "mongo"}
    assert local.explicit_ports(ServerOptions(), LocalOptions(), {"API_PORT": "6000"}) == {"api"}


def _listener() -> tuple[socket.socket, int]:
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    return listener, int(listener.getsockname()[1])


def test_a_busy_default_port_falls_back_and_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_stack: list[Plan]
) -> None:
    listener, busy = _listener()
    with listener:
        monkeypatch.setattr(local_ports, "DEFAULT_PREFECT_PORT", busy)
        home = tmp_path / "home"
        status, out, seen = _run_until_ready(
            monkeypatch, home, ServerOptions(), LocalOptions(home=home), _set
        )
    assert status == 0
    assert f"Port {busy} for Prefect server is in use; using " in out
    assert seen
    assert seen[0].ports["prefect"] != busy
    assert fake_stack[0].ports.prefect == seen[0].ports["prefect"]


@pytest.mark.parametrize("option", ["port", "prefect_port", "mongo_port"])
def test_an_explicit_busy_port_still_fails(tmp_path: Path, option: str) -> None:
    listener, busy = _listener()
    server = ServerOptions(port=busy) if option == "port" else ServerOptions()
    options = LocalOptions(
        home=tmp_path / "home",
        prefect_port=busy if option == "prefect_port" else None,
        mongo_port=busy if option == "mongo_port" else None,
    )
    stream = io.StringIO()
    with listener:
        status = local.run_local_server(
            server, options, ui.make_console(stream, colour=False), stop_event=threading.Event()
        )
    out = stream.getvalue()
    assert status == 1
    assert f"port {busy} for " in out
    assert "is already in use" in out
    assert f"Port {busy} " not in out, "an explicit port is never moved"


def test_ephemeral_dev_picks_a_distinct_free_vite_port() -> None:
    picks = iter([5000, 6000, 5000, 7000, 6000, 8000, 8000, 9000, 9500])
    ports = local_ports.resolve_ports(
        ServerOptions(dev=True),
        LocalOptions(ephemeral=True, demo=True),
        {"UI_DEV_PORT": ""},
        pick=lambda: next(picks),
        ui_dev=True,
    )
    assert ports == Ports(
        api=5000, prefect=6000, mongo=7000, ui_dev=8000, api_internal=9000, mcp_internal=9500
    )
    assert len(set(ports.by_name().values())) == 6


def test_the_vite_port_follows_the_option_then_ui_dev_port() -> None:
    def resolve(options: LocalOptions, env: dict[str, str]) -> int | None:
        return local_ports.resolve_ports(
            ServerOptions(dev=True), options, env, pick=iter([1, 2, 3, 4, 5]).__next__, ui_dev=True
        ).ui_dev

    assert resolve(LocalOptions(), {}) == 5713
    assert resolve(LocalOptions(), {"UI_DEV_PORT": "6013"}) == 6013
    assert resolve(LocalOptions(ui_dev_port=6113), {"UI_DEV_PORT": "6013"}) == 6113
    assert resolve(LocalOptions(ephemeral=True), {"UI_DEV_PORT": "6013"}) == 6013
    assert local.explicit_ports(ServerOptions(), LocalOptions(), {"UI_DEV_PORT": "6013"}) == set()
    assert local.explicit_ports(
        ServerOptions(), LocalOptions(), {"UI_DEV_PORT": "6013"}, ui_dev=True
    ) == {"ui_dev"}


def test_without_vite_no_port_is_reserved() -> None:
    ports = local_ports.resolve_ports(
        ServerOptions(dev=True, ui=False), LocalOptions(ui_dev_port=6000), {}, ui_dev=False
    )
    assert ports.ui_dev is None
    assert "ui_dev" not in ports.by_name()


def test_a_busy_vite_default_moves_to_the_next_free_port() -> None:
    ports, notices = local_ports.avoid_busy_defaults(
        Ports(5715, 4200, 27018, ui_dev=5713), set(), in_use=_busy(5713)
    )
    assert ports.ui_dev == 5714
    assert notices == ["Port 5713 for Vite dev server is in use; using 5714 instead."]


def test_an_invalid_ui_dev_port_is_an_options_error() -> None:
    from qdash.runtime.server import ServerOptionsError

    with pytest.raises(ServerOptionsError, match="UI_DEV_PORT must be a port"):
        local_ports.resolve_ports(
            ServerOptions(), LocalOptions(), {"UI_DEV_PORT": "x"}, ui_dev=True
        )
    assert (
        local_ports.resolve_ports(ServerOptions(), LocalOptions(), {"UI_DEV_PORT": "x"}).ui_dev
        is None
    )


HOST_HARDWARE_ENV = {
    "QUBEX_CONFIGURATION_MODE": "ge-ef-cr",
    "QIBOLAB_PLATFORMS": "/lab/platforms",
    "QUBEX_CONFIG_PATH": "/lab/qubex-config",
    "CONFIG_PATH": "/lab/config",
    "QDASH_CONFIG_OVERRIDE_DIR": "/lab/config.d",
    "QDASH_SLACK_BOT_TOKEN": "xoxb-real",
    "GITHUB_TOKEN": "ghp_real",
    "OPENAI_API_KEY": "sk-real",
    "AWS_BEARER_TOKEN_BEDROCK": "bedrock-real",
    "AWS_REGION": "ap-northeast-1",
    "QDASH_CONFIG_DIR": "/lab/config-tree",
    "QDASH_ADMIN_PASSWORD": "lab-admin",
    "DEFAULT_BACKEND": "qubex",
}


@pytest.mark.parametrize("dev", [False, True])
def test_an_ephemeral_demo_inherits_no_hardware_config_or_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dev: bool
) -> None:
    for name, value in HOST_HARDWARE_ENV.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("CALIB_DATA_PATH", "/lab/calib")
    monkeypatch.setenv("QDASH_LOG_DIR", "/lab/logs")
    plan = _plan(tmp_path)
    steps = local_plan.build_steps(
        plan, ServerOptions(dev=dev), LocalOptions(ephemeral=True, demo=True)
    )
    for step in steps:
        for name in HOST_HARDWARE_ENV:
            if name not in {
                "DEFAULT_BACKEND",
                "QUBEX_CONFIG_PATH",
                "CONFIG_PATH",
                "QDASH_CONFIG_OVERRIDE_DIR",
            }:
                assert name not in step.env, f"{name} leaks into {step.name}"
        assert step.env["DEFAULT_BACKEND"] == "qubex_emulator"
        assert step.env["QUBEX_CONFIG_PATH"] == str(plan.layout.config_tree_dir)
        assert step.env["CONFIG_PATH"] == str(plan.layout.config_tree_dir)
        assert step.env["QDASH_CONFIG_OVERRIDE_DIR"] == str(plan.layout.config_override_dir)
        assert step.env["CALIB_DATA_PATH"] == str(plan.layout.calib_dir)
        assert step.env["QDASH_LOG_DIR"] == str(plan.layout.logs_dir)


def test_a_persistent_demo_keeps_an_explicit_default_backend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As documented: --demo keeps a DEFAULT_BACKEND that is an available backend."""
    for name, value in HOST_HARDWARE_ENV.items():
        monkeypatch.setenv(name, value)
    plan = replace(_plan(tmp_path), default_backend="qubex")
    steps = local_plan.build_steps(plan, ServerOptions(), LocalOptions(demo=True))
    api = next(step for step in steps if step.name == "QDash API/UI")
    assert api.env["DEFAULT_BACKEND"] == "qubex"
    assert api.env["QUBEX_CONFIGURATION_MODE"] == "ge-ef-cr"
    assert api.env["QDASH_CONFIG_DIR"] == "/lab/config-tree"


def test_ui_dev_port_without_a_managed_vite_is_an_options_error(tmp_path: Path) -> None:
    from qdash.runtime.server import ServerOptionsError

    with pytest.raises(ServerOptionsError, match="--ui-dev-port needs --dev"):
        local.run_local_server(
            ServerOptions(dev=True, ui=False),
            LocalOptions(home=tmp_path / "home", ui_dev_port=6000),
            ui.make_console(io.StringIO(), colour=False),
            stop_event=threading.Event(),
        )


@pytest.mark.parametrize("proxy", [True, False])
def test_an_ephemeral_dev_demo_records_distinct_ports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_stack: list[Plan], proxy: bool
) -> None:
    from qdash.runtime import server as server_module

    checkout = tmp_path / "checkout"
    (checkout / "ui").mkdir(parents=True)
    (checkout / "ui" / "package.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(server_module, "checkout_root", lambda: checkout)
    monkeypatch.delenv("UI_DEV_PORT", raising=False)
    home = tmp_path / "ephemeral-home"
    home.mkdir()
    monkeypatch.setattr(local.tempfile, "mkdtemp", lambda prefix: str(home))
    status, _out, seen = _run_until_ready(
        monkeypatch,
        home,
        ServerOptions(dev=True),
        LocalOptions(ephemeral=True, demo=True, proxy=proxy),
        _set,
    )
    assert status == 0
    ports = seen[0].ports
    assert set(ports) == {"api", "prefect", "mongo", "ui_dev"} | (
        {"api_internal", "mcp_internal"} if proxy else set()
    )
    assert len(set(ports.values())) == len(ports)
    assert ports["ui_dev"] == fake_stack[0].ports.ui_dev


def test_service_env_points_prefect_links_and_overrides_at_this_instance(
    tmp_path: Path,
) -> None:
    plan = _plan(tmp_path)
    env = local.service_env(plan.layout, plan.ports, None, {"PATH": "/usr/bin"})
    assert env["QDASH_PREFECT_PUBLIC_URL"] == "http://127.0.0.1:14200"
    assert env["QDASH_CONFIG_OVERRIDE_DIR"] == str(plan.layout.home / "config.d")
    # Prefect gives its UI the loopback PREFECT_API_URL, which this host reaches.
    assert "PREFECT_SERVER_UI_API_URL" not in env


def test_service_env_keeps_an_explicit_prefect_url_and_override_dir(tmp_path: Path) -> None:
    plan = _plan(tmp_path)
    inherited = {
        "QDASH_PREFECT_PUBLIC_URL": "https://prefect.lab.example",
        "QDASH_CONFIG_OVERRIDE_DIR": "/lab/config.d",
    }
    env = local.service_env(plan.layout, plan.ports, None, inherited)
    for name, value in inherited.items():
        assert env[name] == value
    # A browser behind the proxy reaches the Prefect API only through that proxy.
    assert env["PREFECT_SERVER_UI_API_URL"] == "https://prefect.lab.example/api"
    trailing = {"QDASH_PREFECT_PUBLIC_URL": "https://prefect.lab.example/"}
    env = local.service_env(plan.layout, plan.ports, None, trailing)
    assert env["PREFECT_SERVER_UI_API_URL"] == "https://prefect.lab.example/api"


@pytest.mark.parametrize("inherited_override", [{"QDASH_CONFIG_OVERRIDE_DIR": "/lab/config.d"}, {}])
def test_an_isolated_demo_links_to_its_prefect_and_reads_no_override_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, inherited_override: dict[str, str]
) -> None:
    """The demo's override directory is one that never exists, never /app/config.d.

    Unset, QDASH_CONFIG_OVERRIDE_DIR would let resolve_config_override_dir fall back to a
    container's /app/config.d; the temporary home's config.d is never created.
    """
    from qdash.common.config import paths as config_paths

    container_config = tmp_path / "app" / "config"
    container_override = tmp_path / "app" / "config.d"
    for directory in (container_config, container_override):
        directory.mkdir(parents=True)
    monkeypatch.setattr(config_paths, "CONFIG_DIR", container_config)
    monkeypatch.setattr(config_paths, "CONFIG_OVERRIDE_DIR", container_override)
    plan = _plan(tmp_path)
    plan.layout.create()
    inherited = {"QDASH_PREFECT_PUBLIC_URL": "https://prefect.lab.example", **inherited_override}

    env = local.service_env(plan.layout, plan.ports, None, inherited, isolated_demo=True)

    assert env["QDASH_PREFECT_PUBLIC_URL"] == "http://127.0.0.1:14200"
    assert "PREFECT_SERVER_UI_API_URL" not in env
    assert env["QDASH_CONFIG_OVERRIDE_DIR"] == str(plan.layout.config_override_dir)
    assert not plan.layout.config_override_dir.exists()
    monkeypatch.setenv("QDASH_CONFIG_OVERRIDE_DIR", env["QDASH_CONFIG_OVERRIDE_DIR"])
    resolved = config_paths.resolve_config_override_dir(container_config)
    assert resolved == plan.layout.config_override_dir.resolve()
    assert resolved != container_override


def test_every_step_links_flow_runs_to_the_managed_prefect(tmp_path: Path) -> None:
    steps = local_plan.build_steps(_plan(tmp_path), ServerOptions(), LocalOptions())
    for step in steps:
        assert step.env["QDASH_PREFECT_PUBLIC_URL"] == "http://127.0.0.1:14200", step.name


def test_the_worker_output_log_leaves_worker_log_to_the_worker(tmp_path: Path) -> None:
    steps = local_plan.build_steps(_plan(tmp_path), ServerOptions(), LocalOptions())
    worker = next(step for step in steps if step.name == "QDash worker")
    assert isinstance(worker, ServiceSpec)
    assert worker.log_name == "worker-stdout.log"
    assert "worker.log" not in [step.log_name for step in steps]


@pytest.mark.parametrize("inherited", [None, "", "  "])
def test_only_the_worker_gets_the_compose_worker_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, inherited: str | None
) -> None:
    for name in local_env.WORKER_DEFAULT_ENV:
        if inherited is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, inherited)
    steps = local_plan.build_steps(_plan(tmp_path), ServerOptions(), LocalOptions())
    for step in steps:
        given = {name: step.env.get(name) for name in local_env.WORKER_DEFAULT_ENV}
        if step.name == "QDash worker":
            assert given == {
                "OMP_NUM_THREADS": "1",
                "OPENBLAS_NUM_THREADS": "1",
                "MKL_NUM_THREADS": "1",
                "NUMEXPR_NUM_THREADS": "1",
                "QDASH_MONGO_MAX_POOL_SIZE": "10",
                "QDASH_MAX_PARALLEL_WORKERS": "16",
                "QDASH_SKIP_FIGURE_PNG_EXPORT": "false",
            }
        else:
            assert set(given.values()) == {inherited}, step.name


def test_explicit_worker_settings_win_over_the_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in local_env.WORKER_DEFAULT_ENV:
        monkeypatch.delenv(name, raising=False)
    explicit = {
        "OMP_NUM_THREADS": "4",
        "QDASH_MAX_PARALLEL_WORKERS": "4",
        "QDASH_SKIP_FIGURE_PNG_EXPORT": "true",
    }
    for name, value in explicit.items():
        monkeypatch.setenv(name, value)
    steps = local_plan.build_steps(_plan(tmp_path), ServerOptions(), LocalOptions())
    worker = next(step for step in steps if step.name == "QDash worker")
    expected = {**local_env.WORKER_DEFAULT_ENV, **explicit}
    assert {name: worker.env[name] for name in expected} == expected


def test_worker_env_leaves_its_argument_untouched() -> None:
    given = {"PATH": "/bin", "OMP_NUM_THREADS": ""}
    env = local_env.worker_env(given)
    assert given == {"PATH": "/bin", "OMP_NUM_THREADS": ""}
    assert env == {"PATH": "/bin", **local_env.WORKER_DEFAULT_ENV}


def test_the_services_table_lists_what_the_instance_does_not_serve(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PI_AGENT_RUNTIME_URL", raising=False)
    monkeypatch.delenv("METRIC_RUNNER_MODE", raising=False)
    monkeypatch.setenv("METRIC_RUNNER_SOCKET", str(tmp_path / "none.sock"))
    direct = _plan(tmp_path)
    proxied = replace(direct, proxy=ProxyPlan(Path("/c/caddy"), "2", Path("/c/Caddyfile")))

    def not_available(plan: Plan, options: LocalOptions) -> str | None:
        state = local._state(plan, ServerOptions(), options, [], instance_id="id", ready=True)
        return state.paths.get("Not available")

    monkeypatch.delenv("QDASH_MCP_URL", raising=False)
    missing = (
        "Agent Runtime (needs a model credential such as OPENAI_API_KEY, or "
        "PI_AGENT_RUNTIME_URL); "
        "isolated metric script runner (Docker Compose only)"
    )
    no_mcp = "remote MCP endpoint (/mcp) (managed qdash-mcp is off)"
    with_mcp = replace(proxied, mcp=McpPlan(Path("/m/qdash-mcp"), "1.12.0"))
    assert not_available(with_mcp, LocalOptions()) == missing
    assert not_available(proxied, LocalOptions(mcp=False)) == f"{missing}; {no_mcp}"
    assert not_available(direct, LocalOptions(proxy=False)) == (
        f"{missing}; remote MCP endpoint (/mcp), Prefect UI at /prefect (needs the proxy)"
    )

    monkeypatch.setenv("METRIC_RUNNER_MODE", "local")
    monkeypatch.setenv("PI_AGENT_RUNTIME_URL", "http://127.0.0.1:8002")
    monkeypatch.setenv("AGENT_RUNTIME_TOKEN", "secret")
    monkeypatch.delenv("AGENT_SANDBOX_SOCKET", raising=False)
    monkeypatch.delenv("AGENT_EXEC_SOCKET", raising=False)
    assert not_available(proxied, LocalOptions()) == (
        "isolated Agent workspace with shell and file tools (Docker Compose only, or set "
        "AGENT_SANDBOX_SOCKET)"
    )
    monkeypatch.setenv("AGENT_SANDBOX_SOCKET", "/run/sandbox.sock")
    assert not_available(proxied, LocalOptions()) is None
    assert not_available(direct, LocalOptions(proxy=False)) == (
        "remote MCP endpoint (/mcp), Prefect UI at /prefect (needs the proxy)"
    )
    # An ephemeral demo reaches neither the host's Agent Runtime nor its script runner.
    demo = LocalOptions(ephemeral=True, demo=True)
    assert not_available(proxied, demo) == f"{missing}; {no_mcp}"
    assert not_available(with_mcp, demo) == missing


def test_an_isolated_demo_drops_the_hosts_metric_script_runner(tmp_path: Path) -> None:
    plan = _plan(tmp_path)
    inherited = {
        "METRIC_RUNNER_MODE": "local",
        "METRIC_RUNNER_SOCKET": "/tmp/lab.sock",
        "METRIC_RUNNER_CONCURRENCY": "8",
    }

    demo = local.service_env(plan.layout, plan.ports, None, inherited, isolated_demo=True)
    assert not [name for name in demo if name.startswith("METRIC_RUNNER_")]

    regular = local.service_env(plan.layout, plan.ports, None, inherited)
    assert regular["METRIC_RUNNER_MODE"] == "local"


def test_an_isolated_demo_drops_the_hosts_agent_sandbox(tmp_path: Path) -> None:
    plan = _plan(tmp_path)
    inherited = {"AGENT_SANDBOX_SOCKET": "/tmp/lab.sock", "AGENT_EXEC_SOCKET": "/tmp/old.sock"}

    demo = local.service_env(plan.layout, plan.ports, None, inherited, isolated_demo=True)
    assert not inherited.keys() & demo.keys()

    regular = local.service_env(plan.layout, plan.ports, None, inherited)
    assert inherited.items() <= regular.items()


def test_the_api_learns_whether_the_managed_proxy_runs(tmp_path: Path) -> None:
    plan = _plan(tmp_path)
    for proxy, expected in ((True, "true"), (False, "false")):
        env = local.service_env(plan.layout, plan.ports, None, {}, proxy=proxy)
        assert env["QDASH_MANAGED_PROXY"] == expected


AVAILABLE = frozenset({"qubex_emulator", "minimal_lab"})


@pytest.mark.parametrize(
    ("inherited", "expected", "warned"),
    [
        ("", "qubex_emulator", False),
        ("qubex_emulator", "qubex_emulator", False),
        # The backend name of the plugin "minimal-lab": available, so it is kept.
        ("minimal_lab", "minimal_lab", False),
        ("qubex", "qubex_emulator", True),
        # A plugin id is not a backend name.
        ("minimal-lab", "qubex_emulator", True),
    ],
)
def test_a_persistent_demo_keeps_only_an_available_default_backend(
    inherited: str, expected: str, warned: bool
) -> None:
    backend, notice = local.demo_default_backend(
        LocalOptions(demo=True), {"DEFAULT_BACKEND": inherited}, lambda _env: AVAILABLE
    )
    assert backend == expected
    assert (notice is not None) == warned


def test_a_demo_keeps_the_default_backend_when_backends_cannot_be_listed() -> None:
    backend, notice = local.demo_default_backend(
        LocalOptions(demo=True), {"DEFAULT_BACKEND": "qubex"}, lambda _env: None
    )
    assert backend == "qubex"
    assert notice is not None
    assert "keeps DEFAULT_BACKEND=qubex" in notice


@pytest.mark.parametrize(
    ("options", "expected"),
    [(LocalOptions(), None), (LocalOptions(demo=True, ephemeral=True), "qubex_emulator")],
)
def test_backends_are_listed_only_for_a_persistent_demo(
    options: LocalOptions, expected: str | None
) -> None:
    def never(_env: Any) -> frozenset[str]:
        pytest.fail("the backends are listed only to check an explicit --demo backend")

    assert local.demo_default_backend(options, {"DEFAULT_BACKEND": "qubex"}, never) == (
        expected,
        None,
    )


def test_the_chosen_default_backend_reaches_the_database_children(tmp_path: Path) -> None:
    plan = replace(_plan(tmp_path), default_backend="minimal_lab")
    steps = local_plan.build_steps(plan, ServerOptions(), LocalOptions(demo=True))
    for step in steps:
        if step.name in {"First-run setup", "QDash API/UI", "QDash worker"}:
            assert step.env["DEFAULT_BACKEND"] == "minimal_lab", step.name


def test_without_demo_the_default_backend_is_left_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DEFAULT_BACKEND", "qubex")
    steps = local_plan.build_steps(_plan(tmp_path), ServerOptions(), LocalOptions())
    api = next(step for step in steps if step.name == "QDash API/UI")
    assert api.env["DEFAULT_BACKEND"] == "qubex"


def test_a_persistent_demo_run_replaces_an_unavailable_default_backend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_stack: list[Plan]
) -> None:
    monkeypatch.setenv("DEFAULT_BACKEND", "qubex")
    probed: list[str] = []

    def available(env: Any) -> frozenset[str]:
        probed.append(env["QDASH_CONFIG_OVERRIDE_DIR"])
        return frozenset({"qubex_emulator"})

    monkeypatch.setattr(local, "available_backends", available)
    built: list[Plan] = []
    fake_build_steps = local.build_steps

    def build_steps(plan: Plan, server: ServerOptions, options: LocalOptions) -> list[Step]:
        built.append(plan)
        return fake_build_steps(plan, server, options)

    monkeypatch.setattr(local, "build_steps", build_steps)
    home = tmp_path / "home"
    status, out, _seen = _run_until_ready(
        monkeypatch, home, ServerOptions(), LocalOptions(home=home, demo=True), _set
    )
    assert status == 0
    assert [plan.default_backend for plan in built] == ["qubex_emulator"]
    # The backends are listed with the children's environment, override layer included.
    assert probed == [str(home.resolve() / "config.d")]
    assert "DEFAULT_BACKEND=qubex is not an available backend" in out


def _minimal_lab_on_path(tmp_path: Path) -> str:
    """A ``PYTHONPATH`` with the example plugin ``minimal-lab`` (backend ``minimal_lab``)."""
    example = Path(__file__).resolve().parents[3] / "examples" / "minimal-backend-plugin"
    dist_info = tmp_path / "site" / "qdash_minimal_lab-0.1.0.dist-info"
    dist_info.mkdir(parents=True)
    (dist_info / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: qdash-minimal-lab\nVersion: 0.1.0\n"
    )
    (dist_info / "entry_points.txt").write_text(
        "[qdash.plugins]\nminimal-lab = qdash_minimal_lab.plugin:PLUGIN\n"
    )
    return os.pathsep.join([str(tmp_path / "site"), str(example / "src")])


def test_available_backends_lists_backend_names_not_plugin_ids(tmp_path: Path) -> None:
    """A real child interpreter: the plugin id minimal-lab declares the backend minimal_lab."""
    env = {**os.environ, "PYTHONPATH": _minimal_lab_on_path(tmp_path)}
    env.pop("QDASH_CONFIG_OVERRIDE_DIR", None)
    env.pop("QDASH_CONFIG_DIR", None)
    names = local.available_backends(env)
    assert names is not None
    assert "minimal_lab" in names
    assert "minimal-lab" not in names
    assert local.demo_default_backend(
        LocalOptions(demo=True), {**env, "DEFAULT_BACKEND": "minimal_lab"}
    ) == ("minimal_lab", None)


def test_configuration_only_backends_are_not_available(tmp_path: Path) -> None:
    """A real child interpreter: the bundled plugins.yaml configures qubex without an adapter.

    With the Qubex plugins disabled, that entry has no implementation, so --demo replaces a
    DEFAULT_BACKEND=qubex; a plugins.yaml backend with its own adapter still counts.
    """
    override = tmp_path / "config.d"
    (override / "app").mkdir(parents=True)
    (override / "app" / "plugins.yaml").write_text(
        "plugins:\n"
        "  qubex: {enabled: false}\n"
        "  qubex_emulator: {enabled: false}\n"
        "backends:\n"
        "  lab_adapter:\n"
        "    adapter: lab_adapter.backend:LabBackend\n"
    )
    env = {**os.environ, "QDASH_CONFIG_OVERRIDE_DIR": str(override)}
    env.pop("QDASH_CONFIG_DIR", None)

    names = local.available_backends(env)

    assert names is not None
    assert "qubex" not in names
    assert "qubex_emulator" not in names
    assert "lab_adapter" in names
    backend, notice = local.demo_default_backend(
        LocalOptions(demo=True), {**env, "DEFAULT_BACKEND": "qubex"}
    )
    assert backend == "qubex_emulator"
    assert notice is not None
    assert "DEFAULT_BACKEND=qubex is not an available backend" in notice


def test_available_backends_is_none_when_the_probe_fails(tmp_path: Path) -> None:
    env = {**os.environ, "PYTHONPATH": str(tmp_path), "PYTHONSAFEPATH": "1"}
    (tmp_path / "qdash").mkdir()
    (tmp_path / "qdash" / "__init__.py").write_text("raise ImportError('broken')\n")
    assert local.available_backends(env) is None
