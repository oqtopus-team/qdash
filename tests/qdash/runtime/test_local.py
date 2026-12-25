"""The local runtime: ports, child environments, steps, credentials, and a full foreground run."""

from __future__ import annotations

import io
import os
import signal
import socket
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

from qdash.runtime import console as ui
from qdash.runtime import local, local_mongo
from qdash.runtime.instance import InstanceLayout, read_state
from qdash.runtime.local import LocalOptions, Plan, Ports
from qdash.runtime.local_mongo import MongoCredentials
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
    assert local.resolve_ports(ServerOptions(), LocalOptions(), {}) == Ports(5715, 4200, 27018)
    assert local.resolve_ports(ServerOptions(), LocalOptions(), {"API_PORT": "6000"}).api == 6000
    assert local.resolve_ports(
        ServerOptions(port=1), LocalOptions(mongo_port=2, prefect_port=3), {"MONGO_PORT": "9"}
    ) == Ports(1, 3, 2)


def test_ephemeral_ports_are_free_and_distinct() -> None:
    picks = iter([5000, 5000, 5000, 6000, 7000])
    ports = local.resolve_ports(
        ServerOptions(), LocalOptions(ephemeral=True), {}, pick=lambda: next(picks)
    )
    assert ports == Ports(api=5000, prefect=6000, mongo=7000)
    explicit = local.resolve_ports(
        ServerOptions(port=8000), LocalOptions(ephemeral=True), {}, pick=iter([8000, 1, 2]).__next__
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
    steps = local.build_steps(_plan(tmp_path), ServerOptions(), LocalOptions())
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


def test_steps_without_worker_or_migrations(tmp_path: Path) -> None:
    steps = local.build_steps(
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
    argv = local.api_argv(options, ui_dir, 15715)
    assert argv[:5] == [sys.executable, "-m", "qdash.runtime", "server", "start"]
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


def _run_until_ready(
    monkeypatch: pytest.MonkeyPatch,
    home: Path,
    server: ServerOptions,
    options: LocalOptions,
    stop: Any,
) -> tuple[int, str, list[Any]]:
    """Run the foreground server; ``stop(event)`` is called once it has entered ``wait()``.

    ``server.json`` already lists a service while that service's readiness check runs, so
    watching the file could stop a startup still in progress. Entering
    :meth:`Supervisor.wait` is the moment every step has succeeded.
    """
    stream = io.StringIO()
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
            server, options, ui.make_console(stream, colour=False), stop_event=event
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


def test_a_failed_start_returns_1_and_leaves_no_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_stack: list[Plan]
) -> None:
    def failing_steps(plan: Plan, server: ServerOptions, options: LocalOptions) -> list[Step]:
        crash = ServiceSpec(
            name="QDash API/UI",
            argv=[sys.executable, "-c", "raise SystemExit(5)"],
            env=dict(os.environ),
            log_name="server.log",
            ready=lambda: False,
        )
        return [_sleeper("MongoDB", plan.layout), crash]

    monkeypatch.setattr(local, "build_steps", failing_steps)
    home = tmp_path / "home"
    stream = io.StringIO()
    status = local.run_local_server(
        ServerOptions(), LocalOptions(home=home), ui.make_console(stream, colour=False)
    )
    assert status == 1
    assert "exited with status 5" in stream.getvalue()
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
    assert local.connect_host("0.0.0.0") == "127.0.0.1"  # noqa: S104
    assert local.connect_host("192.0.2.1") == "192.0.2.1"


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
    steps = local.build_steps(plan, ServerOptions(), LocalOptions(ephemeral=ephemeral))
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
    ports, notices = local.avoid_busy_defaults(
        Ports(5715, 4200, 27018), set(), in_use=_busy(5715, 5716, 27018)
    )
    assert ports == Ports(api=5717, prefect=4200, mongo=27019)
    assert notices == [
        "Port 5715 for QDash API/UI is in use; using 5717 instead.",
        "Port 27018 for MongoDB is in use; using 27019 instead.",
    ]


def test_fallbacks_never_collide_with_other_services() -> None:
    ports, notices = local.avoid_busy_defaults(
        Ports(api=4201, prefect=4200, mongo=4200), {"api"}, in_use=_busy(4200)
    )
    assert ports == Ports(api=4201, prefect=4202, mongo=4203)
    assert len(notices) == 2


def test_explicit_ports_are_never_moved() -> None:
    ports, notices = local.avoid_busy_defaults(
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
        monkeypatch.setattr(local, "DEFAULT_PREFECT_PORT", busy)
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
    picks = iter([5000, 6000, 5000, 7000, 6000, 8000])
    ports = local.resolve_ports(
        ServerOptions(dev=True),
        LocalOptions(ephemeral=True, demo=True),
        {"UI_DEV_PORT": ""},
        pick=lambda: next(picks),
        ui_dev=True,
    )
    assert ports == Ports(api=5000, prefect=6000, mongo=7000, ui_dev=8000)
    assert len(set(ports.by_name().values())) == 4


def test_the_vite_port_follows_the_option_then_ui_dev_port() -> None:
    def resolve(options: LocalOptions, env: dict[str, str]) -> int | None:
        return local.resolve_ports(
            ServerOptions(dev=True), options, env, pick=iter([1, 2, 3]).__next__, ui_dev=True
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
    ports = local.resolve_ports(
        ServerOptions(dev=True, ui=False), LocalOptions(ui_dev_port=6000), {}, ui_dev=False
    )
    assert ports.ui_dev is None
    assert "ui_dev" not in ports.by_name()


def test_a_busy_vite_default_moves_to_the_next_free_port() -> None:
    ports, notices = local.avoid_busy_defaults(
        Ports(5715, 4200, 27018, ui_dev=5713), set(), in_use=_busy(5713)
    )
    assert ports.ui_dev == 5714
    assert notices == ["Port 5713 for Vite dev server is in use; using 5714 instead."]


def test_an_invalid_ui_dev_port_is_an_options_error() -> None:
    from qdash.runtime.server import ServerOptionsError

    with pytest.raises(ServerOptionsError, match="UI_DEV_PORT must be a port"):
        local.resolve_ports(ServerOptions(), LocalOptions(), {"UI_DEV_PORT": "x"}, ui_dev=True)
    assert local.resolve_ports(ServerOptions(), LocalOptions(), {"UI_DEV_PORT": "x"}).ui_dev is None


HOST_HARDWARE_ENV = {
    "QUBEX_CONFIGURATION_MODE": "ge-ef-cr",
    "QIBOLAB_PLATFORMS": "/lab/platforms",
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
    steps = local.build_steps(plan, ServerOptions(dev=dev), LocalOptions(ephemeral=True, demo=True))
    for step in steps:
        for name in HOST_HARDWARE_ENV:
            if name not in {"DEFAULT_BACKEND", "CONFIG_PATH"}:
                assert name not in step.env, f"{name} leaks into {step.name}"
        assert step.env["DEFAULT_BACKEND"] == "qubex_emulator"
        assert step.env["CONFIG_PATH"] == str(plan.layout.config_tree_dir)
        assert step.env["CALIB_DATA_PATH"] == str(plan.layout.calib_dir)
        assert step.env["QDASH_LOG_DIR"] == str(plan.layout.logs_dir)


def test_a_persistent_demo_keeps_an_explicit_default_backend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As documented: --demo makes qubex_emulator the default unless DEFAULT_BACKEND is set."""
    for name, value in HOST_HARDWARE_ENV.items():
        monkeypatch.setenv(name, value)
    steps = local.build_steps(_plan(tmp_path), ServerOptions(), LocalOptions(demo=True))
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


def test_an_ephemeral_dev_demo_records_four_distinct_ports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_stack: list[Plan]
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
        monkeypatch, home, ServerOptions(dev=True), LocalOptions(ephemeral=True, demo=True), _set
    )
    assert status == 0
    ports = seen[0].ports
    assert set(ports) == {"api", "prefect", "mongo", "ui_dev"}
    assert len(set(ports.values())) == 4
    assert ports["ui_dev"] == fake_stack[0].ports.ui_dev
