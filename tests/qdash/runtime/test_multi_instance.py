"""Two managed instances on one host, each with its own home, ``--env-file``, and ``config.d``.

A ``staging`` instance behind the host's reverse proxy and a ``dev`` instance on loopback share
the host and the bundled configuration. Each runs its own Caddy, or none with ``--no-proxy``. Nothing of one may reach the other: not the lock, a
directory, a port, the Prefect database, a public URL, a configuration override, the
evaluated configuration, or the ``status`` and ``stop`` commands.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from qdash.cli import main as cli
from qdash.common.config.loader import ConfigLoader
from qdash.runtime.env_file import load_env_file
from qdash.runtime.instance import (
    InstanceLayout,
    InstanceLockedError,
    InstanceState,
    instance_lock,
    lock_is_held,
    write_state,
)
from qdash.runtime.local import plan as local_plan
from qdash.runtime.local.caddy import ProxyPlan
from qdash.runtime.local.env import service_env
from qdash.runtime.local.mongo import MongoCredentials
from qdash.runtime.local.plan import Plan
from qdash.runtime.local.ports import Ports
from qdash.runtime.local.runner import LocalOptions
from qdash.runtime.processes import ProcessRecord
from qdash.runtime.server import ServerOptions
from tests.qdash.runtime.conftest import wait_dead, wait_started

if TYPE_CHECKING:
    from collections.abc import Iterator

STAGING_ENV = """\
API_PORT=6715
CLIENT_URL=https://staging.qdash.example.org
QDASH_MAX_PARALLEL_WORKERS=4
QDASH_MONGO_MAX_POOL_SIZE=5
"""
DEV_ENV = """\
API_PORT=7715
QDASH_MAX_PARALLEL_WORKERS=2
"""

ISOLATED_NAMES = (
    "QDASH_HOME",
    "QDASH_CONFIG_DIR",
    "QDASH_CONFIG_OVERRIDE_DIR",
    "QDASH_LOG_DIR",
    "CALIB_DATA_PATH",
    "QUBEX_CONFIG_PATH",
    "CONFIG_PATH",
    "CALIB_TASKS_EXTRA_PATHS",
    "API_PORT",
    "UI_PORT",
    "CLIENT_URL",
    "QDASH_PREFECT_PUBLIC_URL",
    "PREFECT_SERVER_UI_API_URL",
    "MONGO_HOST",
    "MONGO_PORT",
    "MONGO_DB_NAME",
    "MONGO_INITDB_ROOT_USERNAME",
    "MONGO_INITDB_ROOT_PASSWORD",
    "DEFAULT_BACKEND",
    "QDASH_MAX_PARALLEL_WORKERS",
    "QDASH_MONGO_MAX_POOL_SIZE",
    "QDASH_DASK_WORKER_MEMORY_LIMIT",
)
"""Variables a developer's shell may export that would otherwise reach both instances."""

HOLD_LOCK = """\
import pathlib, sys, time
from qdash.runtime.instance import InstanceLayout, instance_lock
home, ready, release = (pathlib.Path(arg) for arg in sys.argv[1:4])
with instance_lock(InstanceLayout(home)):
    ready.touch()
    deadline = time.monotonic() + 60
    while not release.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
"""


@dataclass(frozen=True)
class Instance:
    """One instance of the host: its home, its ``--env-file``, and its ports."""

    name: str
    layout: InstanceLayout
    env_file: Path
    ports: Ports
    credentials: MongoCredentials

    def file_env(self) -> dict[str, str]:
        """The variables of the instance's ``--env-file``."""
        env: dict[str, str] = {}
        load_env_file(str(self.env_file), env)
        return env

    def children_env(self, shell: dict[str, str], *, proxy: bool = True) -> dict[str, str]:
        """``service_env`` of a supervisor started from ``shell`` with ``--env-file``."""
        inherited = dict(shell)
        load_env_file(str(self.env_file), inherited)
        return service_env(self.layout, self.ports, self.credentials, inherited, proxy=proxy)


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    for name in ISOLATED_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg-data"))
    ConfigLoader.clear_cache()
    yield
    ConfigLoader.clear_cache()


@pytest.fixture
def instances(tmp_path: Path) -> tuple[Instance, Instance]:
    etc = tmp_path / "etc"
    etc.mkdir()
    (etc / "staging.env").write_text(STAGING_ENV, encoding="utf-8")
    (etc / "dev.env").write_text(DEV_ENV, encoding="utf-8")
    staging = Instance(
        "staging",
        InstanceLayout(tmp_path / "srv" / "staging"),
        etc / "staging.env",
        Ports(api=6715, prefect=4200, mongo=27018, api_internal=36715),
        MongoCredentials("qdash-staging", "staging-secret"),
    )
    dev = Instance(
        "dev",
        InstanceLayout(tmp_path / "srv" / "dev"),
        etc / "dev.env",
        Ports(api=7715, prefect=4201, mongo=27019, api_internal=37715),
        MongoCredentials("qdash-dev", "dev-secret"),
    )
    for instance in (staging, dev):
        instance.layout.create()
    return staging, dev


def _mentions(
    env: dict[str, str], other: Instance, inherited: dict[str, str] | None = None
) -> list[str]:
    """The variables of ``env`` whose value names a directory or port of ``other``.

    A variable ``env`` passes on unchanged from ``inherited``, the test process's own
    environment, is left out: the instance did not set it.
    """
    markers = {str(other.layout.home), *(f":{port}" for port in other.ports.by_name().values())}
    unchanged = inherited or {}
    return sorted(
        name
        for name, value in env.items()
        if unchanged.get(name) != value and any(marker in value for marker in markers)
    )


def _wait_for(path: Path, timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    while not path.exists():
        if time.monotonic() > deadline:
            pytest.fail(f"{path} did not appear")
        time.sleep(0.05)


def test_each_home_has_its_own_lock(tmp_path: Path, instances: tuple[Instance, Instance]) -> None:
    staging, dev = instances
    ready, release = tmp_path / "staging.ready", tmp_path / "staging.release"
    holder = subprocess.Popen(  # noqa: S603 - this interpreter, fixed code
        [sys.executable, "-c", HOLD_LOCK, str(staging.layout.home), str(ready), str(release)]
    )
    try:
        _wait_for(ready)
        assert lock_is_held(staging.layout)
        assert not lock_is_held(dev.layout)
        with instance_lock(dev.layout):
            assert lock_is_held(dev.layout)
            assert lock_is_held(staging.layout)
            with (
                pytest.raises(InstanceLockedError, match=str(staging.layout.home)),
                instance_lock(staging.layout),
            ):
                pass
        assert not lock_is_held(dev.layout)
        assert lock_is_held(staging.layout), "releasing dev must not release staging"
    finally:
        release.touch()
        holder.wait(timeout=30)
    assert not lock_is_held(staging.layout)
    assert staging.layout.lock_file != dev.layout.lock_file


@pytest.mark.parametrize("proxy", [True, False])
def test_services_get_their_own_directories_ports_and_database(
    instances: tuple[Instance, Instance], proxy: bool
) -> None:
    staging, dev = instances
    shell = {"PATH": "/usr/bin", "LANG": "C.UTF-8"}
    envs = {instance.name: instance.children_env(shell, proxy=proxy) for instance in instances}

    for instance, other in ((staging, dev), (dev, staging)):
        env = envs[instance.name]
        layout = instance.layout
        assert env["QDASH_HOME"] == str(layout.home)
        assert env["PREFECT_HOME"] == str(layout.prefect_dir)
        database = f"sqlite+aiosqlite:///{layout.prefect_dir / 'prefect.db'}"
        assert env["PREFECT_SERVER_DATABASE_CONNECTION_URL"] == database
        assert env["PREFECT_API_DATABASE_CONNECTION_URL"] == database
        assert env["CALIB_DATA_PATH"] == str(layout.calib_dir)
        assert env["QDASH_LOG_DIR"] == str(layout.logs_dir)
        assert env["QDASH_CONFIG_OVERRIDE_DIR"] == str(layout.config_override_dir)
        assert env["CONFIG_PATH"] == str(layout.config_tree_dir)
        assert env["MONGO_PORT"] == str(instance.ports.mongo)
        assert env["API_PORT"] == str(instance.ports.api)
        assert env["PREFECT_SERVER_API_PORT"] == str(instance.ports.prefect)
        assert env["PREFECT_API_URL"] == f"http://127.0.0.1:{instance.ports.prefect}/api"
        assert env["MONGO_INITDB_ROOT_USERNAME"] == instance.credentials.username
        assert _mentions(env, other) == []

    # staging is reached through the host's proxy; dev links to its own loopback ports.
    assert envs["staging"]["CLIENT_URL"] == "https://staging.qdash.example.org"
    assert "UI_PORT" not in envs["staging"]
    assert "CLIENT_URL" not in envs["dev"]
    assert envs["dev"]["UI_PORT"] == "7715"
    for instance in instances:
        env = envs[instance.name]
        if proxy:
            # <public URL>/prefect, which each instance's own Caddy serves.
            assert "QDASH_PREFECT_PUBLIC_URL" not in env
            assert env["PREFECT_SERVER_UI_API_URL"] == "/prefect/api"
            assert env["PREFECT_SERVER_UI_STATIC_DIRECTORY"] == str(instance.layout.prefect_ui_dir)
        else:
            assert env["QDASH_PREFECT_PUBLIC_URL"] == f"http://127.0.0.1:{instance.ports.prefect}"
            assert "PREFECT_SERVER_UI_API_URL" not in env
    assert envs["staging"]["QDASH_MAX_PARALLEL_WORKERS"] == "4"
    assert envs["dev"]["QDASH_MAX_PARALLEL_WORKERS"] == "2"


def test_an_explicit_prefect_url_stays_in_its_instance(
    instances: tuple[Instance, Instance],
) -> None:
    """With ``--no-proxy``, a Prefect server may have a host name of its own."""
    staging, dev = instances
    with staging.env_file.open("a", encoding="utf-8") as file:
        file.write("QDASH_PREFECT_PUBLIC_URL=https://prefect-staging.qdash.example.org\n")
    env = staging.children_env({}, proxy=False)
    assert env["QDASH_PREFECT_PUBLIC_URL"] == "https://prefect-staging.qdash.example.org"
    assert env["PREFECT_SERVER_UI_API_URL"] == "https://prefect-staging.qdash.example.org/api"
    assert dev.children_env({}, proxy=False)["QDASH_PREFECT_PUBLIC_URL"] == "http://127.0.0.1:4201"


def _plan(instance: Instance, *, proxy: bool) -> Plan:
    return Plan(
        layout=instance.layout,
        ports=instance.ports,
        mongod=Path("/opt/mongodb/bin/mongod"),
        mongod_version="9.0.8",
        credentials=instance.credentials,
        ui_dir=None,
        proxy=ProxyPlan(Path("/opt/caddy"), "2.11.9", Path("/caddy/Caddyfile")) if proxy else None,
    )


@pytest.mark.parametrize("proxy", [True, False])
def test_plans_start_every_service_inside_their_own_instance(
    monkeypatch: pytest.MonkeyPatch, instances: tuple[Instance, Instance], proxy: bool
) -> None:
    """Each supervisor loads its ``--env-file`` into its own process environment."""
    steps: dict[str, list[Any]] = {}
    for instance in instances:
        with monkeypatch.context() as patch:
            for name, value in instance.file_env().items():
                patch.setenv(name, value)
            steps[instance.name] = local_plan.build_steps(
                _plan(instance, proxy=proxy),
                ServerOptions(),
                LocalOptions(home=instance.layout.home, proxy=proxy),
            )

    staging, dev = instances
    for instance, other in ((staging, dev), (dev, staging)):
        by_name = {step.name: step for step in steps[instance.name]}
        mongod = by_name["MongoDB"].argv
        assert mongod[mongod.index("--dbpath") + 1] == str(instance.layout.mongo_dbpath)
        assert mongod[mongod.index("--port") + 1] == str(instance.ports.mongo)
        prefect = by_name["Prefect server"].argv
        assert prefect[prefect.index("--port") + 1] == str(instance.ports.prefect)
        api = by_name["QDash API" if proxy else "QDash API/UI"].argv
        api_port = instance.ports.api_internal if proxy else instance.ports.api
        assert api[api.index("--port") + 1] == str(api_port)
        if proxy:
            caddy = by_name["Proxy (Caddy)"]
            assert caddy.env["QDASH_LISTEN_ADDR"] == f":{instance.ports.api}"
            assert caddy.env["QDASH_RUNTIME_CONFIG_DIR"] == str(instance.layout.run_dir)
            assert caddy.env["XDG_DATA_HOME"].startswith(str(instance.layout.home))
            assert caddy.log_name == "caddy.log"
        bootstrap = by_name["First-run setup"].argv
        credentials_file = bootstrap[bootstrap.index("--credentials-file") + 1]
        assert credentials_file == str(instance.layout.admin_credentials_file)
        for step in steps[instance.name]:
            assert step.env["QDASH_HOME"] == str(instance.layout.home), step.name
            assert _mentions(step.env, other, dict(os.environ)) == [], step.name
            assert not any(str(other.layout.home) in arg for arg in step.argv), step.name


def test_config_overrides_stay_in_their_instance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, instances: tuple[Instance, Instance]
) -> None:
    base = tmp_path / "config"
    (base / "app").mkdir(parents=True)
    (base / "app" / "settings.yaml").write_text(
        "ui:\n  theme: light\n  page_size: 50\ncalibration:\n  default_flow: full\n",
        encoding="utf-8",
    )
    staging, dev = instances
    overrides = {
        "staging": "ui:\n  theme: dark\n",
        "dev": "calibration:\n  default_flow: quick\n",
    }
    for instance in instances:
        target = instance.layout.config_override_dir / "app" / "settings.yaml"
        target.parent.mkdir(parents=True)
        target.write_text(overrides[instance.name], encoding="utf-8")

    def settings(instance: Instance) -> dict[str, Any]:
        env = instance.children_env({"QDASH_CONFIG_DIR": str(base)})
        with monkeypatch.context() as patch:
            for name in ("QDASH_CONFIG_DIR", "QDASH_CONFIG_OVERRIDE_DIR"):
                patch.setenv(name, env[name])
            ConfigLoader.clear_cache()
            assert ConfigLoader.get_config_override_dir() == instance.layout.config_override_dir
            return ConfigLoader.load_settings()

    expected_staging = {
        "ui": {"theme": "dark", "page_size": 50},
        "calibration": {"default_flow": "full"},
    }
    assert settings(staging) == expected_staging
    assert settings(dev) == {
        "ui": {"theme": "light", "page_size": 50},
        "calibration": {"default_flow": "quick"},
    }
    assert settings(staging) == expected_staging


def _cli_json(capsys: pytest.CaptureFixture[str], argv: list[str]) -> tuple[int, dict[str, Any]]:
    status = cli.main(argv)
    return status, json.loads(capsys.readouterr().out)


def test_config_view_and_validate_evaluate_each_instance_alone(
    capsys: pytest.CaptureFixture[str], instances: tuple[Instance, Instance]
) -> None:
    before = dict(os.environ)
    views: dict[str, dict[str, Any]] = {}
    for instance in instances:
        options = ["--home", str(instance.layout.home), "--env-file", str(instance.env_file)]
        status, views[instance.name] = _cli_json(
            capsys, ["server", "config", "view", *options, "--json"]
        )
        assert status == 0
    assert dict(os.environ) == before

    staging, dev = instances
    for instance in instances:
        view, layout = views[instance.name], instance.layout
        assert view["home"] == str(layout.home)
        assert view["paths"]["config_override_dir"] == str(layout.config_override_dir)
        assert view["paths"]["log_dir"] == str(layout.logs_dir)
        assert view["paths"]["calib_data_dir"] == str(layout.calib_dir)
        assert view["paths"]["config_path"] == str(layout.config_tree_dir)
        assert view["ports"]["api_port"] == instance.ports.api
    assert views["staging"]["public"] == {
        "public_url": "https://staging.qdash.example.org",
        "prefect_public_url": "https://staging.qdash.example.org/prefect",
    }
    assert views["dev"]["public"] == {
        "public_url": "http://127.0.0.1:7715",
        "prefect_public_url": "http://127.0.0.1:7715/prefect",
    }
    resources = {name: view["worker"]["resource_defaults"] for name, view in views.items()}
    assert resources["staging"]["QDASH_MONGO_MAX_POOL_SIZE"] == "5"
    assert resources["dev"]["QDASH_MONGO_MAX_POOL_SIZE"] == "10"

    broken = staging.layout.config_override_dir / "app" / "settings.yaml"
    broken.parent.mkdir(parents=True)
    broken.write_text("ui: [unclosed\n", encoding="utf-8")
    reports: dict[str, tuple[int, dict[str, Any]]] = {}
    for instance in instances:
        options = ["--home", str(instance.layout.home), "--env-file", str(instance.env_file)]
        reports[instance.name] = _cli_json(
            capsys, ["server", "config", "validate", *options, "--json"]
        )
    assert dict(os.environ) == before

    status, report = reports["staging"]
    assert status == 1
    assert [finding["code"] for finding in report["errors"]] == ["override-yaml"]
    assert str(broken) in report["errors"][0]["message"]
    status, report = reports["dev"]
    assert status == 0, report
    assert report["errors"] == []
    assert str(staging.layout.home) not in json.dumps(report)
    assert str(dev.layout.home) not in json.dumps(reports["staging"][1])


def _start_supervisor() -> subprocess.Popen[bytes]:
    process = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True
    )
    # Reap it as soon as it exits, as its real parent would, so no zombie looks alive.
    threading.Thread(target=process.wait, daemon=True).start()
    return process


def _record(instance: Instance, supervisor: subprocess.Popen[bytes]) -> InstanceState:
    state = InstanceState(
        mode="local persistent",
        home=str(instance.layout.home),
        ephemeral=False,
        started_at=1.0,
        supervisor=ProcessRecord("Supervisor", supervisor.pid, wait_started(supervisor.pid)),
        ports=instance.ports.by_name(),
        instance_id=f"{instance.name}-run",
    )
    write_state(instance.layout.state_file, state)
    return state


def test_status_and_stop_touch_only_the_named_home(
    capsys: pytest.CaptureFixture[str], instances: tuple[Instance, Instance]
) -> None:
    staging, dev = instances
    supervisors = {instance.name: _start_supervisor() for instance in instances}
    try:
        states = {
            instance.name: _record(instance, supervisors[instance.name]) for instance in instances
        }
        for instance in instances:
            assert cli.main(["server", "status", "--home", str(instance.layout.home)]) == 0
            out = capsys.readouterr().out
            assert str(supervisors[instance.name].pid) in out

        assert cli.main(["server", "stop", "--home", str(staging.layout.home)]) == 0
        capsys.readouterr()
        assert wait_dead(supervisors["staging"].pid)
        assert not staging.layout.state_file.exists()
        assert supervisors["dev"].poll() is None, "stopping staging must leave dev running"
        assert dev.layout.state_file.exists()
        assert InstanceState.from_json(dev.layout.state_file.read_text()) == states["dev"]

        assert cli.main(["server", "status", "--home", str(staging.layout.home)]) == 3
        assert cli.main(["server", "status", "--home", str(dev.layout.home)]) == 0
        capsys.readouterr()
    finally:
        for process in supervisors.values():
            if process.poll() is None:
                process.kill()
