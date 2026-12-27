"""The ``qdash`` command line: parsing, ``qdash version``, and the qdash-sdk hand-off."""

from __future__ import annotations

import contextlib
import json
import os
import shlex
import subprocess
import sys
import tomllib
from importlib.metadata import PackageNotFoundError
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, get_args

import pytest

from qdash.cli import main as cli
from qdash.cli import server as cli_server
from qdash.runtime import instance
from qdash.runtime import version as runtime_version
from qdash.runtime.instance import InstanceLayout, instance_lock
from qdash.runtime.local.runner import LocalOptions
from qdash.runtime.server import ServerName, ServerOptions
from qdash.runtime.worker import WorkerOptions
from qdash.workflow import start_worker

if TYPE_CHECKING:
    from collections.abc import Generator

ISOLATED_ENV = (
    "QDASH_CONFIG_DIR",
    "QDASH_CONFIG_OVERRIDE_DIR",
    "QDASH_LOG_DIR",
    "CALIB_DATA_PATH",
    "QUBEX_CONFIG_PATH",
    "CONFIG_PATH",
    "CALIB_TASKS_EXTRA_PATHS",
    "QDASH_HOME",
    "NO_COLOR",
    "XDG_CONFIG_HOME",
    "QDASH_ENV_FILE_PROBE",
    "QDASH_ENV_FILE_KEPT",
    "DEFAULT_BACKEND",
)


@pytest.fixture(autouse=True)
def _isolated_path_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """The commands write these variables to os.environ; restore them after each test.

    ``delenv(raising=False)`` alone records nothing for an unset variable, so a value the
    command sets would outlive the test; ``setenv`` first records the original state.
    """
    for name in ISOLATED_ENV:
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)


def _run_module(code: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - this interpreter with fixed arguments
        [sys.executable, "-c", code], capture_output=True, text=True, check=True, cwd=cwd
    )


def test_help_lists_every_command(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["--help"])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    for command in ("server", "worker", "version", "config"):
        assert command in out


@pytest.mark.parametrize(
    ("argv", "options"),
    [
        (["server", "start", "--help"], ("--host", "--port", "--workers", "--reload")),
        (["server", "start", "--help"], ("--skip-migrations", "--config-dir", "--log-dir")),
        (["server", "start", "--help"], ("--ui", "--no-ui", "--ui-dir")),
        (["server", "start", "--help"], ("--server", "--forwarded-allow-ips", "--log-level")),
        (["server", "start", "--help"], ("--ephemeral", "--external", "--no-worker", "--home")),
        (
            ["server", "start", "--help"],
            ("--mongod-path", "--mongo-port", "--prefect-port", "--ui-dev-port"),
        ),
        (["server", "status", "--help"], ("--home",)),
        (["server", "stop", "--help"], ("--home", "--timeout")),
        (["worker", "start", "--help"], ("--pool", "--role", "--backend-only")),
        (["worker", "start", "--help"], ("--config-dir", "--log-dir", "--calib-data-dir")),
    ],
)
def test_start_help_lists_options(
    argv: list[str], options: tuple[str, ...], capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(argv)
    assert exc.value.code == 0
    out = capsys.readouterr().out
    for option in options:
        assert option in out


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["bogus"],
        ["server"],
        ["server", "restart"],
        ["server", "start", "--ephemeral", "--external"],
        ["server", "start", "--external", "--server", "hypercorn"],
        ["worker", "start", "--role", "nope"],
    ],
)
def test_invalid_command_lines_are_usage_errors(
    argv: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(argv)
    assert exc.value.code == cli.EXIT_USAGE
    assert "usage: qdash" in capsys.readouterr().err


def test_version_prints_versions_and_plugins(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "qdash_version", lambda: "9.8.7")
    monkeypatch.setattr(cli, "plugin_names", lambda: ["qdash-qubex", "qdash-slack"])
    assert cli.main(["version"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].split() == ["QDash", "version:", "9.8.7"]
    assert lines[1].startswith("Python version:")
    assert lines[2].split(maxsplit=1) == ["Plugins:", "qdash-qubex, qdash-slack"]


def test_version_without_plugins(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "plugin_names", list)
    assert cli.main(["version"]) == 0
    assert capsys.readouterr().out.splitlines()[2].split() == ["Plugins:", "none"]


def test_version_reads_the_qdash_app_distribution(monkeypatch: pytest.MonkeyPatch) -> None:
    """The wheel is published as qdash-app until the qdash name is available on PyPI."""
    asked: list[str] = []

    def version(name: str) -> str:
        asked.append(name)
        return "1.2.3"

    monkeypatch.setattr(runtime_version, "version", version)
    assert cli.qdash_version() == "1.2.3"
    assert asked == ["qdash-app"]


def test_version_is_unknown_without_the_distribution(monkeypatch: pytest.MonkeyPatch) -> None:
    def version(name: str) -> str:
        raise PackageNotFoundError(name)

    monkeypatch.setattr(runtime_version, "version", version)
    assert cli.qdash_version() == "unknown"


def test_plugin_names_read_entry_points_without_loading_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def entry_points(*, group: str) -> list[SimpleNamespace]:
        assert group == "qdash.plugins"
        return [SimpleNamespace(name=name) for name in ("slack", "qubex", "slack")]

    monkeypatch.setattr(cli, "entry_points", entry_points)
    assert cli.plugin_names() == ["qubex", "slack"]


def test_config_is_handed_to_the_sdk_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    assert cli.main(["config", "init", "--project-id", "p1"]) == 0
    path = tmp_path / "xdg" / "qdash" / "config.toml"
    assert 'project_id = "p1"' in path.read_text(encoding="utf-8")
    assert str(path) in capsys.readouterr().out


def test_config_help_is_the_sdk_help(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["config", "init", "--help"])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert out.startswith("usage: qdash config init")
    assert "--api-token-env" in out


def test_config_usage_error_keeps_the_sdk_status(monkeypatch: pytest.MonkeyPatch) -> None:
    received: list[list[str]] = []

    def sdk_main(argv: list[str]) -> int:
        received.append(argv)
        return 2

    monkeypatch.setattr(cli, "_sdk_main", sdk_main)
    assert cli.main(["config", "init", "--profile", ""]) == 2
    assert received == [["config", "init", "--profile", ""]]


def test_server_start_builds_options_and_applies_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    started: list[ServerOptions] = []
    monkeypatch.setattr("qdash.runtime.server.start_server", started.append)

    argv = [
        "server", "start", "--external", "--no-banner", "--host", "192.0.2.10", "--port", "8080", "--workers", "3",
        "--skip-migrations", "--config-dir", "conf", "--log-dir", "logs",
        "--calib-data-dir", str(tmp_path / "calib"),
    ]  # fmt: skip
    assert cli.main(argv) == 0

    assert started == [
        ServerOptions(host="192.0.2.10", port=8080, workers=3, reload=False, skip_migrations=True)
    ]
    assert Path(os.environ["QDASH_CONFIG_DIR"]) == tmp_path.resolve() / "conf"
    assert Path(os.environ["QDASH_LOG_DIR"]) == tmp_path.resolve() / "logs"
    assert Path(os.environ["CALIB_DATA_PATH"]) == (tmp_path / "calib").resolve()


def test_external_server_start_defaults(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    started: list[ServerOptions] = []
    monkeypatch.setattr("qdash.runtime.server.start_server", started.append)
    monkeypatch.setattr(cli_server, "qdash_version", lambda: "9.8.7")
    assert cli.main(["server", "start", "--external"]) == 0
    assert started == [ServerOptions()]
    assert started[0].host == "127.0.0.1"
    out = capsys.readouterr().out
    assert "external" in out
    assert "v9.8.7" in out
    assert "/api" in out


def test_external_banner_hides_credentials_in_urls(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("qdash.runtime.server.start_server", lambda _options: None)
    monkeypatch.setenv(
        "PREFECT_API_URL", "https://review-user:review-password@prefect.example/api?token=secret"
    )
    monkeypatch.setenv("MONGO_HOST", "mongo-user:mongo-password@db.example")
    assert cli.main(["server", "start", "--external"]) == 0
    out = capsys.readouterr().out
    for secret in ("review-password", "secret", "mongo-password"):
        assert secret not in out
    assert "prefect.example/api" in out


def test_external_never_starts_the_local_runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    def local(*_args: Any, **_kwargs: Any) -> int:
        pytest.fail("--external must not start MongoDB or Prefect")

    monkeypatch.setattr("qdash.runtime.local.runner.run_local_server", local)
    monkeypatch.setattr("qdash.runtime.server.start_server", lambda _options: None)
    assert cli.main(["server", "start", "--external", "--no-banner"]) == 0


def _record_local(monkeypatch: pytest.MonkeyPatch) -> list[tuple[ServerOptions, LocalOptions]]:
    calls: list[tuple[ServerOptions, LocalOptions]] = []

    def run(server: ServerOptions, local: LocalOptions, console: Any, *, version: str) -> int:
        calls.append((server, local))
        return 0

    def external(_options: ServerOptions) -> None:
        pytest.fail("the default mode is the managed local runtime")

    monkeypatch.setattr("qdash.runtime.local.runner.run_local_server", run)
    monkeypatch.setattr("qdash.runtime.server.start_server", external)
    return calls


def test_server_start_defaults_to_the_local_runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _record_local(monkeypatch)
    assert cli.main(["server", "start"]) == 0
    assert calls == [(ServerOptions(), LocalOptions())]


def test_server_start_local_options(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    calls = _record_local(monkeypatch)
    argv = [
        "server", "start", "--no-worker", "--home", str(tmp_path), "--mongod-path", "/m/mongod",
        "--mongo-port", "17018", "--prefect-port", "14200", "--port", "15715", "--no-ui",
        "--caddy-path", "/c/caddy", "--mcp-path", "/m/qdash-mcp", "--mcp-port", "18003",
    ]  # fmt: skip
    assert cli.main(argv) == 0
    server, local = calls[0]
    assert server == ServerOptions(port=15715, ui=False)
    assert local == LocalOptions(
        home=tmp_path,
        worker=False,
        mongod_path="/m/mongod",
        mongo_port=17018,
        prefect_port=14200,
        caddy_path="/c/caddy",
        mcp_path="/m/qdash-mcp",
        mcp_port=18003,
    )


def test_the_agent_runtime_options(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _record_local(monkeypatch)
    assert LocalOptions().agent is True
    argv = ["server", "start", "--no-proxy", "--agent-path", "/a/agent", "--agent-port", "18002"]
    assert cli.main(argv) == 0
    # The variable may stay in a shared --env-file; only the options contradict --no-agent.
    monkeypatch.setenv("QDASH_AGENT_RUNTIME_PATH", "/a/agent")
    assert cli.main(["server", "start", "--no-agent"]) == 0
    assert [options for _server, options in calls] == [
        LocalOptions(proxy=False, agent_path="/a/agent", agent_port=18002),
        LocalOptions(agent=False),
    ]


def test_no_proxy_leaves_caddy_out(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _record_local(monkeypatch)
    assert LocalOptions().proxy is True
    # The variable may stay in a shared --env-file; only the option contradicts --no-proxy.
    monkeypatch.setenv("QDASH_CADDY_PATH", "/c/caddy")
    assert cli.main(["server", "start", "--no-proxy"]) == 0
    assert calls == [(ServerOptions(), LocalOptions(proxy=False))]


def test_no_mcp_leaves_qdash_mcp_out(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _record_local(monkeypatch)
    assert LocalOptions().mcp is True
    monkeypatch.setenv("QDASH_MCP_PATH", "/m/qdash-mcp")
    assert cli.main(["server", "start", "--no-mcp"]) == 0
    assert cli.main(["server", "start", "--no-mcp", "--no-proxy"]) == 0
    assert calls == [
        (ServerOptions(), LocalOptions(mcp=False)),
        (ServerOptions(), LocalOptions(mcp=False, proxy=False)),
    ]


@pytest.mark.parametrize(("task", "demo"), [("dev", True), ("dev-core", False)])
def test_mise_dev_defaults(monkeypatch: pytest.MonkeyPatch, task: str, demo: bool) -> None:
    config = tomllib.loads((Path(__file__).resolve().parents[3] / "mise.toml").read_text())
    command = shlex.split(config["tasks"][task]["run"])
    entry = command.index("qdash")
    if demo:
        assert {"--all-packages", "--all-extras"} <= set(command[:entry])
    else:
        assert "--all-extras" not in command[:entry]
    calls = _record_local(monkeypatch)
    monkeypatch.setattr("qdash.runtime.bootstrap.demo_backend_problem", lambda: None)
    assert cli.main(command[entry + 1 :]) == 0
    assert calls == [
        (ServerOptions(dev=True), LocalOptions(ephemeral=True, demo=demo, show_login=True))
    ]


def test_server_start_demo_dev_ephemeral(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _record_local(monkeypatch)
    monkeypatch.setattr("qdash.runtime.bootstrap.demo_backend_problem", lambda: None)
    argv = ["server", "start", "--demo", "--dev", "--ephemeral", "--ui-dev-port", "15713"]
    assert cli.main(argv) == 0
    assert calls == [
        (ServerOptions(dev=True), LocalOptions(ephemeral=True, demo=True, ui_dev_port=15713))
    ]


def test_show_login_requires_an_ephemeral_dev_server(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _record_local(monkeypatch)
    start = ["server", "start", "--show-login"]
    for option in ("--dev", "--ephemeral", "--external"):
        assert cli.main([*start, option]) == cli.EXIT_USAGE
    assert cli.main([*start, "--dev", "--ephemeral"]) == 0
    assert cli.main([*start, "--dev", "--ephemeral", "--no-show-login"]) == 0
    assert calls == [
        (ServerOptions(dev=True), LocalOptions(ephemeral=True, show_login=True)),
        (ServerOptions(dev=True), LocalOptions(ephemeral=True, show_login=False)),
    ]


def test_no_show_login_applies_to_a_persistent_server(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _record_local(monkeypatch)
    assert cli.main(["server", "start", "--no-show-login"]) == 0
    assert calls == [(ServerOptions(), LocalOptions(show_login=False))]


def test_server_start_ephemeral(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _record_local(monkeypatch)
    assert cli.main(["server", "start", "--ephemeral", "--no-worker"]) == 0
    assert calls == [(ServerOptions(), LocalOptions(ephemeral=True, worker=False))]


def test_server_start_demo_runs_with_the_emulator(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _record_local(monkeypatch)
    monkeypatch.setattr("qdash.runtime.bootstrap.demo_backend_problem", lambda: None)
    assert cli.main(["server", "start", "--ephemeral", "--demo"]) == 0
    assert calls == [(ServerOptions(), LocalOptions(ephemeral=True, demo=True))]


def test_demo_without_the_emulator_fails_before_anything_starts(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls = _record_local(monkeypatch)
    monkeypatch.setattr("qdash.common.plugins.iter_backend_specs", tuple)

    assert cli.main(["server", "start", "--ephemeral", "--demo"]) == cli.EXIT_FAILURE

    err = capsys.readouterr().err
    assert "--demo requires the qubex_emulator plugin (install qdash-app[emulator]" in err
    assert calls == [], "MongoDB and Prefect never start"


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["--external", "--no-worker"], "--no-worker cannot be combined with --external"),
        (["--external", "--home", "h", "--mongo-port", "1"], "--home, --mongo-port cannot"),
        (["--external", "--mongod-path", "m"], "--mongod-path cannot be combined"),
        (["--external", "--caddy-path", "c"], "--caddy-path cannot be combined"),
        (["--external", "--no-proxy"], "--no-proxy cannot be combined with --external"),
        (["--no-proxy", "--caddy-path", "c"], "--no-proxy starts no Caddy"),
        (["--external", "--no-mcp"], "--no-mcp cannot be combined with --external"),
        (["--external", "--mcp-path", "m"], "--mcp-path cannot be combined"),
        (["--external", "--mcp-port", "8003"], "--mcp-port cannot be combined"),
        (["--no-mcp", "--mcp-path", "m"], "--no-mcp starts no qdash-mcp"),
        (["--no-mcp", "--mcp-port", "8003"], "--no-mcp starts no qdash-mcp"),
        (["--no-proxy", "--mcp-path", "m"], "--no-proxy starts no qdash-mcp"),
        (["--no-proxy", "--mcp-port", "8003"], "--no-proxy starts no qdash-mcp"),
        (["--mcp-port", "0"], "--mcp-port must be between 1 and 65535"),
        (["--external", "--no-agent"], "--no-agent cannot be combined with --external"),
        (["--external", "--agent-path", "a"], "--agent-path cannot be combined"),
        (["--external", "--agent-port", "8002"], "--agent-port cannot be combined"),
        (["--no-agent", "--agent-path", "a"], "--no-agent starts no qdash-agent-runtime"),
        (["--no-agent", "--agent-port", "8002"], "--no-agent starts no qdash-agent-runtime"),
        (["--agent-port", "65536"], "--agent-port must be between 1 and 65535"),
        (["--ephemeral", "--home", "h"], "--ephemeral uses a temporary home"),
        (["--mongo-port", "0"], "--mongo-port must be between 1 and 65535"),
        (["--prefect-port", "70000"], "--prefect-port must be between 1 and 65535"),
        (["--ui-dev-port", "0"], "--ui-dev-port must be between 1 and 65535"),
        (["--ui-dev-port", "65536"], "--ui-dev-port must be between 1 and 65535"),
        (["--external", "--ui-dev-port", "5800"], "--ui-dev-port cannot be combined"),
    ],
)
def test_server_start_rejects_conflicting_modes(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
    message: str,
) -> None:
    calls = _record_local(monkeypatch)
    assert cli.main(["server", "start", *argv]) == cli.EXIT_USAGE
    assert message in capsys.readouterr().err
    assert calls == []


def test_local_option_errors_are_usage_errors(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from qdash.runtime.server import ServerOptionsError

    def invalid(*_args: Any, **_kwargs: Any) -> int:
        raise ServerOptionsError("--reload runs a single process")

    monkeypatch.setattr("qdash.runtime.local.runner.run_local_server", invalid)
    assert cli.main(["server", "start"]) == cli.EXIT_USAGE
    assert "--reload" in capsys.readouterr().err


@pytest.mark.parametrize("action", ["status", "stop"])
def test_status_and_stop_use_the_home(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, action: str
) -> None:
    received: list[tuple[str, Path, dict[str, Any]]] = []

    def record(name: str, code: int) -> Any:
        def handler(home: Path, _console: Any, **kwargs: Any) -> int:
            received.append((name, home, kwargs))
            return code

        return handler

    monkeypatch.setattr("qdash.runtime.local.runner.server_status", record("status", 3))
    monkeypatch.setattr("qdash.runtime.local.runner.server_stop", record("stop", 0))
    expected = 3 if action == "status" else 0
    assert cli.main(["server", action, "--home", str(tmp_path)]) == expected
    assert received[0][:2] == (action, tmp_path.resolve())
    if action == "stop":
        assert received[0][2] == {"timeout": 60.0}

    monkeypatch.setenv("QDASH_HOME", str(tmp_path / "default"))
    cli.main(["server", action])
    assert received[1][1] == (tmp_path / "default").resolve()


def test_status_and_stop_without_an_instance(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["server", "status", "--home", str(tmp_path)]) == 3
    assert cli.main(["server", "stop", "--home", str(tmp_path)]) == 0
    assert "No local QDash server" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("argv", "ui", "ui_dir"),
    [
        ([], None, None),
        (["--ui"], True, None),
        (["--no-ui"], False, None),
        (["--ui-dir", "ui/dist"], None, Path("ui/dist")),
        (["--ui", "--ui-dir", "ui/dist"], True, Path("ui/dist")),
    ],
)
def test_server_start_ui_options(
    monkeypatch: pytest.MonkeyPatch, argv: list[str], ui: bool | None, ui_dir: Path | None
) -> None:
    started: list[ServerOptions] = []
    monkeypatch.setattr("qdash.runtime.server.start_server", started.append)
    assert cli.main(["server", "start", "--external", "--no-banner", *argv]) == 0
    assert started == [ServerOptions(ui=ui, ui_dir=ui_dir)]


def test_server_start_reports_a_missing_ui(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = [
        "server", "start", "--external", "--no-banner", "--ui-dir", str(tmp_path / "missing"),
        "--skip-migrations",
    ]  # fmt: skip
    assert cli.main(argv) == cli.EXIT_USAGE
    assert "holds no built UI" in capsys.readouterr().err


def test_server_start_reports_invalid_options(capsys: pytest.CaptureFixture[str]) -> None:
    argv = ["server", "start", "--external", "--no-banner", "--reload", "--workers", "2"]
    assert cli.main(argv) == cli.EXIT_USAGE
    assert "--reload" in capsys.readouterr().err


def test_server_start_gunicorn_options(monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[ServerOptions] = []
    monkeypatch.setattr("qdash.runtime.server.start_server", started.append)
    argv = [
        "server", "start", "--external", "--no-ui", "--no-banner", "--server", "gunicorn",
        "--host", "::", "--forwarded-allow-ips", "*", "--log-level", "debug",
    ]  # fmt: skip
    assert cli.main(argv) == 0
    assert started == [
        ServerOptions(
            host="::", ui=False, server="gunicorn", forwarded_allow_ips="*", log_level="debug"
        )
    ]


def test_servers_match_the_server_names() -> None:
    assert get_args(ServerName) == cli_server.SERVERS


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["--external", "--server", "gunicorn", "--reload"], "--reload cannot be combined"),
        (["--external", "--server", "gunicorn", "--dev"], "--dev cannot be combined"),
        (["--external", "--server", "gunicorn", "--ui"], "--ui cannot be combined"),
        (["--external", "--server", "gunicorn", "--ui-dir", "d"], "--ui-dir cannot be combined"),
        (["--external", "--log-level", "debug"], "--log-level needs --server gunicorn"),
        (["--external", "--server", "granian", "--dev"], "--dev cannot be combined"),
        (["--server", "granian", "--no-proxy"], "cannot be combined with --no-proxy"),
        (["--server", "gunicorn"], "--server gunicorn can only be used with --external"),
        (["--ephemeral", "--server", "gunicorn"], "--server gunicorn can only be used"),
        (["--forwarded-allow-ips", "*"], "--forwarded-allow-ips can only be used with --external"),
        (["--log-level", "debug"], "--log-level can only be used with --external"),
    ],
)
def test_server_start_rejects_unusable_server_options(
    capsys: pytest.CaptureFixture[str], argv: list[str], message: str
) -> None:
    assert cli.main(["server", "start", "--no-banner", *argv]) == cli.EXIT_USAGE
    captured = capsys.readouterr()
    assert message in captured.err
    assert captured.out == ""


def test_worker_start_forwards_options(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    started: list[WorkerOptions] = []
    monkeypatch.setattr("qdash.runtime.worker.start_worker", started.append)

    argv = ["worker", "start", "--pool", "lab-pool", "--backend-only", "--config-dir", "conf"]
    assert cli.main(argv) == 0

    assert started == [WorkerOptions(pool="lab-pool", role=None, backend_only=True)]
    assert Path(os.environ["QDASH_CONFIG_DIR"]) == tmp_path.resolve() / "conf"


def test_worker_roles_match_the_worker() -> None:
    assert cli.WORKER_ROLES == start_worker._ROLES


def test_entrypoint_exits_with_the_status(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "main", lambda: 3)
    with pytest.raises(SystemExit) as exc:
        cli.entrypoint()
    assert exc.value.code == 3


def test_entrypoint_turns_an_interrupt_into_status_130(monkeypatch: pytest.MonkeyPatch) -> None:
    def interrupted() -> Any:
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "main", interrupted)
    with pytest.raises(SystemExit) as exc:
        cli.entrypoint()
    assert exc.value.code == cli.EXIT_INTERRUPTED


def test_import_and_version_load_no_server_or_workflow_code(tmp_path: Path) -> None:
    """A fresh interpreter: the test session itself has already imported those modules."""
    code = (
        "import contextlib, io, json, sys\n"
        "from qdash.cli import main as cli\n"
        "with contextlib.redirect_stdout(io.StringIO()):\n"
        "    cli.main(['version'])\n"
        "heavy = ('qdash.api', 'qdash.workflow', 'qdash.dbmodel', 'qdash.sdk', 'uvicorn',"
        " 'prefect', 'fastapi', 'pymongo', 'rich', 'httpx', 'filelock')\n"
        "print(json.dumps(sorted(m for m in sys.modules"
        " if any(m == h or m.startswith(h + '.') for h in heavy))))\n"
    )
    loaded = json.loads(_run_module(code, tmp_path).stdout)
    assert loaded == []


def test_config_view_loads_no_plugin_or_service_code(tmp_path: Path) -> None:
    """Only ``config validate`` loads the plugins, to check their ``config_schema``."""
    code = (
        "import contextlib, io, json, sys\n"
        "from qdash.cli import main as cli\n"
        "with contextlib.redirect_stdout(io.StringIO()):\n"
        "    cli.main(['server', 'config', 'view', '--json', '--external'])\n"
        "heavy = ('qdash.api', 'qdash.workflow', 'qdash.common.plugins', 'qdash_qubex',"
        " 'qdash_qubex_emulator', 'qdash_slack', 'prefect', 'fastapi', 'pymongo')\n"
        "print(json.dumps(sorted(m for m in sys.modules"
        " if any(m == h or m.startswith(h + '.') for h in heavy))))\n"
    )
    loaded = json.loads(_run_module(code, tmp_path).stdout)
    assert loaded == []


def test_python_m_runs_the_command_from_any_directory(tmp_path: Path) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "qdash.cli", "--help"],
        capture_output=True,
        text=True,
        check=True,
        cwd=tmp_path,
    )
    assert result.stdout.startswith("usage: qdash")


@pytest.mark.parametrize("command", [["server", "start"], ["worker", "start"]])
def test_start_help_lists_the_override_dir_and_env_file(
    capsys: pytest.CaptureFixture[str], command: list[str]
) -> None:
    with pytest.raises(SystemExit):
        cli.main([*command, "--help"])
    out = capsys.readouterr().out
    assert "--config-override-dir" in out
    assert "--env-file" in out


def test_server_start_exports_a_relative_override_dir(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    _record_local(monkeypatch)
    assert cli.main(["server", "start", "--home", "home", "--config-override-dir", "site"]) == 0
    assert Path(os.environ["QDASH_CONFIG_OVERRIDE_DIR"]) == tmp_path.resolve() / "site"


def test_env_file_variables_rank_below_the_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "lab.env").write_text(
        "QDASH_ENV_FILE_PROBE=from-file\nQDASH_ENV_FILE_KEPT=from-file\nCALIB_DATA_PATH=calib\n"
    )
    monkeypatch.setenv("QDASH_ENV_FILE_KEPT", "from-shell")
    started: list[WorkerOptions] = []
    monkeypatch.setattr("qdash.runtime.worker.start_worker", started.append)

    assert cli.main(["worker", "start", "--env-file", "lab.env"]) == 0

    assert started == [WorkerOptions()]
    assert os.environ["QDASH_ENV_FILE_PROBE"] == "from-file"
    assert os.environ["QDASH_ENV_FILE_KEPT"] == "from-shell"
    # Relative paths from the file are resolved like inherited ones, against the cwd.
    assert Path(os.environ["CALIB_DATA_PATH"]) == tmp_path.resolve() / "calib"


@pytest.mark.parametrize(
    "command", [["server", "start"], ["server", "start", "--external"], ["worker", "start"]]
)
def test_a_missing_env_file_is_a_usage_error(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    command: list[str],
) -> None:
    def never(*_args: Any, **_kwargs: Any) -> int:
        pytest.fail("nothing starts without the env file")

    monkeypatch.setattr("qdash.runtime.local.runner.run_local_server", never)
    monkeypatch.setattr("qdash.runtime.server.start_server", never)
    monkeypatch.setattr("qdash.runtime.worker.start_worker", never)

    status = cli.main([*command, "--env-file", str(tmp_path / "missing.env")])

    assert status == cli.EXIT_USAGE
    assert "no such file" in capsys.readouterr().err


def test_no_env_file_is_read_from_the_current_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("QDASH_ENV_FILE_PROBE=from-dotenv\n")
    _record_local(monkeypatch)
    assert cli.main(["server", "start", "--home", "home"]) == 0
    assert "QDASH_ENV_FILE_PROBE" not in os.environ


def test_a_home_inside_the_sdk_config_dir_is_warned_about(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    calls = _record_local(monkeypatch)
    assert cli.main(["server", "start", "--home", str(tmp_path / "xdg" / "qdash")]) == 0
    assert len(calls) == 1
    err = capsys.readouterr().err
    assert "warning: QDASH_HOME" in err
    assert "config.toml" in err


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root can search any directory"
)
@pytest.mark.parametrize("command", [["server", "start"], ["worker", "start"]])
def test_an_env_file_in_an_unsearchable_directory_is_a_usage_error(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    command: list[str],
) -> None:
    def never(*_args: Any, **_kwargs: Any) -> int:
        pytest.fail("nothing starts without the env file")

    monkeypatch.setattr("qdash.runtime.local.runner.run_local_server", never)
    monkeypatch.setattr("qdash.runtime.worker.start_worker", never)
    locked = tmp_path / "locked"
    locked.mkdir()
    (locked / "site.env").write_text("QDASH_ENV_FILE_PROBE=from-file\n")
    locked.chmod(0)
    try:
        status = cli.main([*command, "--env-file", str(locked / "site.env")])
    finally:
        locked.chmod(0o700)

    assert status == cli.EXIT_USAGE
    assert "cannot be read" in capsys.readouterr().err
    assert "QDASH_ENV_FILE_PROBE" not in os.environ


def test_server_config_help_loads_no_server_code(tmp_path: Path) -> None:
    code = (
        "import contextlib, io, json, sys\n"
        "from qdash.cli import main as cli\n"
        "with contextlib.redirect_stdout(io.StringIO()), contextlib.suppress(SystemExit):\n"
        "    cli.main(['server', 'config', 'view', '--help'])\n"
        "heavy = ('qdash.api', 'qdash.workflow', 'qdash.dbmodel', 'qdash.sdk', 'qdash.common',"
        " 'qdash.config', 'uvicorn', 'prefect', 'fastapi', 'pymongo', 'rich', 'pydantic')\n"
        "print(json.dumps(sorted(m for m in sys.modules"
        " if any(m == h or m.startswith(h + '.') for h in heavy))))\n"
    )
    assert json.loads(_run_module(code, tmp_path).stdout) == []


@pytest.fixture
def named_venv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The environment of the instance ``bench``, whose Python links to this interpreter's base,
    as the environment running the tests does."""
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("_QDASH_REEXECED_VENV", "")
    monkeypatch.delenv("_QDASH_REEXECED_VENV")
    venv = tmp_path / "xdg/qdash/instances/bench/venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "bin/python").symlink_to(Path(sys.executable).resolve())
    return venv


def _record_exec(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, list[str], dict[str, str]]]:
    """Record the replacement and end the command, as ``execve`` never returns."""
    calls: list[tuple[str, list[str], dict[str, str]]] = []

    def execve(path: str, argv: list[str], env: dict[str, str]) -> None:
        calls.append((path, argv, env))
        raise SystemExit(0)

    monkeypatch.setattr(cli_server.os, "execve", execve)
    return calls


def test_server_start_moves_to_the_instance_environment_once(
    named_venv: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _record_local(monkeypatch)
    replaced = _record_exec(monkeypatch)
    monkeypatch.setenv("QDASH_ENV_FILE_PROBE", "")
    monkeypatch.delenv("QDASH_ENV_FILE_PROBE")
    (named_venv.parent / ".env").write_text("QDASH_ENV_FILE_PROBE=file\n", encoding="utf-8")
    argv = ["server", "start", "--name", "bench", "--no-worker"]
    with pytest.raises(SystemExit):
        cli.main(argv)
    python = str(named_venv / "bin/python")
    [(path, command, env)] = replaced
    assert path == python
    assert command == [python, "-m", "qdash.cli", *argv]
    assert env["VIRTUAL_ENV"] == str(named_venv)
    # The new process reads the settings file itself.
    assert "QDASH_ENV_FILE_PROBE" not in env
    assert calls == []

    monkeypatch.setenv("_QDASH_REEXECED_VENV", env["_QDASH_REEXECED_VENV"])
    assert cli.main(argv) == 0
    assert len(replaced) == len(calls) == 1
    assert "_QDASH_REEXECED_VENV" not in os.environ


def test_server_start_stays_in_the_instance_environment(
    named_venv: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _record_local(monkeypatch)
    replaced = _record_exec(monkeypatch)
    monkeypatch.setattr(sys, "prefix", str(named_venv))
    assert cli.main(["server", "start", "--name", "bench"]) == 0
    assert (len(replaced), len(calls)) == (0, 1)


def test_server_start_without_an_instance_environment(
    named_venv: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _record_local(monkeypatch)
    replaced = _record_exec(monkeypatch)
    assert cli.main(["server", "start", "--name", "other"]) == 0
    monkeypatch.setenv("QDASH_HOME", str(named_venv.parent))
    assert cli.main(["server", "start", "--ephemeral"]) == 0
    assert (len(replaced), len(calls)) == (0, 2)


def test_unusable_instance_environment_is_reported(
    named_venv: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls = _record_local(monkeypatch)
    monkeypatch.setattr(cli_server.os, "execve", _raise_permission_error)
    assert cli.main(["server", "start", "--name", "bench"]) == cli.EXIT_FAILURE
    assert "cannot run the Python environment of the instance" in capsys.readouterr().err
    assert calls == []


@pytest.mark.parametrize("record", ['{"state": "installing", "fingerprint": ""}', "{}", "[", ""])
@pytest.mark.parametrize("inside", [False, True])
def test_incomplete_lab_environment_is_never_entered(
    named_venv: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    record: str,
    inside: bool,
) -> None:
    calls = _record_local(monkeypatch)
    replaced = _record_exec(monkeypatch)
    if inside:
        monkeypatch.setattr(sys, "prefix", str(named_venv))
    (named_venv / ".qdash-venv.json").write_text(record, encoding="utf-8")
    assert cli.main(["server", "start", "--name", "bench"]) == cli.EXIT_FAILURE
    assert "mise run lab -- --name bench" in capsys.readouterr().err
    assert calls == replaced == []


def test_interrupted_first_install_is_repaired_with_its_backend(
    named_venv: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _record_local(monkeypatch)
    record = '{"state": "installing", "backend": "laboneq"}'
    (named_venv / ".qdash-venv.json").write_text(record, encoding="utf-8")
    argv = ["server", "start", "--name", "bench"]
    assert cli.main(argv) == cli.EXIT_FAILURE
    assert "`mise run lab -- --name bench --backend laboneq`" in capsys.readouterr().err
    (named_venv.parent / ".env").write_text("DEFAULT_BACKEND=laboneq\n", encoding="utf-8")
    assert cli.main(argv) == cli.EXIT_FAILURE
    assert "`mise run lab -- --name bench`" in capsys.readouterr().err


def test_lab_environment_without_its_python_is_not_skipped(
    named_venv: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls = _record_local(monkeypatch)
    (named_venv / ".qdash-venv.json").write_text('{"state": "ready"}', encoding="utf-8")
    (named_venv / "bin/python").unlink()
    assert cli.main(["server", "start", "--home", str(named_venv.parent)]) == cli.EXIT_FAILURE
    assert f"mise run lab -- --home {named_venv.parent}" in capsys.readouterr().err
    assert calls == []


@pytest.mark.parametrize("state", ["ready", "installing"])
def test_locked_instance_environment_is_not_entered(
    named_venv: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    state: str,
) -> None:
    calls = _record_local(monkeypatch)
    replaced = _record_exec(monkeypatch)
    (named_venv / ".qdash-venv.json").write_text(json.dumps({"state": state}), encoding="utf-8")
    argv = ["server", "start", "--name", "bench"]
    with instance_lock(InstanceLayout(named_venv.parent)):
        assert cli.main(argv) == cli.EXIT_FAILURE
    assert "already running, or its Python environment" in capsys.readouterr().err
    assert calls == replaced == []
    if state == "ready":
        with pytest.raises(SystemExit):
            cli.main(argv)
        assert len(replaced) == 1


def test_instance_environment_is_checked_and_entered_under_the_lock(
    named_venv: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls = _record_local(monkeypatch)
    layout = InstanceLayout(named_venv.parent)
    record = named_venv / ".qdash-venv.json"
    record.write_text('{"state": "ready"}', encoding="utf-8")
    held: list[bool] = []

    def execve(*_args: object) -> None:
        held.append(instance.lock_is_held(layout))
        raise SystemExit(0)

    monkeypatch.setattr(cli_server.os, "execve", execve)
    argv = ["server", "start", "--name", "bench"]
    with pytest.raises(SystemExit):
        cli.main(argv)
    assert held == [True]
    assert not instance.lock_is_held(layout)

    @contextlib.contextmanager
    def lock_after_an_interrupted_install(locked: InstanceLayout) -> Generator[None]:
        record.write_text('{"state": "installing"}', encoding="utf-8")
        with instance_lock(locked):
            yield

    monkeypatch.setattr(instance, "instance_lock", lock_after_an_interrupted_install)
    assert cli.main(argv) == cli.EXIT_FAILURE
    assert "is incomplete" in capsys.readouterr().err
    assert held == [True]
    assert calls == []


@pytest.mark.skipif(os.name == "nt", reason="execve replaces the process only on POSIX")
def test_replacing_the_process_releases_the_instance_lock(tmp_path: Path) -> None:
    after = (
        "import pathlib, sys; from qdash.runtime.instance import InstanceLayout, instance_lock\n"
        "with instance_lock(InstanceLayout(pathlib.Path(sys.argv[1]))): print('acquired')"
    )
    before = (
        "import os, pathlib, sys; from qdash.runtime.instance import InstanceLayout, instance_lock\n"
        f"home = {str(tmp_path)!r}\n"
        "with instance_lock(InstanceLayout(pathlib.Path(home))):\n"
        f"    os.execv(sys.executable, [sys.executable, '-c', {after!r}, home])"
    )
    assert _run_module(before, tmp_path).stdout == "acquired\n"


def _raise_permission_error(*_args: object) -> None:
    raise PermissionError("not executable")
