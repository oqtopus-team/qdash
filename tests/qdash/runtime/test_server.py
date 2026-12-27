"""``qdash server start``: migrations first, then uvicorn, gunicorn, or Granian on the installed API."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from qdash.cli import main as cli
from qdash.runtime import server
from qdash.runtime.local.plan import api_argv
from qdash.runtime.server import ServerOptions, ServerOptionsError


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, Any]]:
    """Record the migration run and the ``uvicorn.run`` or ``exec`` call, in order."""
    recorded: list[tuple[str, Any]] = []

    def run(app: str, **kwargs: Any) -> None:
        recorded.append(("uvicorn", (app, kwargs)))

    def migrations(*, dry_run: bool) -> dict[str, Any]:
        recorded.append(("migrations", dry_run))
        return {}

    def execv(file: str, argv: list[str]) -> None:
        recorded.append(("exec", (file, argv)))
        raise SystemExit  # exec never returns

    def execve(file: str, argv: list[str], env: dict[str, str]) -> None:
        recorded.append(("execve", (file, argv, env)))
        raise SystemExit

    monkeypatch.setattr("uvicorn.run", run)
    monkeypatch.setattr("os.execv", execv)
    monkeypatch.setattr("os.execve", execve)
    monkeypatch.setattr(
        "qdash.dbmodel.migration.run_pending_migrations_from_environment", migrations
    )
    monkeypatch.delenv("API_PORT", raising=False)
    monkeypatch.delenv("API_WORKERS", raising=False)
    monkeypatch.delenv("API_LOG_LEVEL", raising=False)
    monkeypatch.delenv("FORWARDED_ALLOW_IPS", raising=False)
    # start_server exports QDASH_UI_DIR; setenv first so the variable is restored.
    monkeypatch.setenv("QDASH_UI_DIR", "")
    monkeypatch.delenv("QDASH_UI_DIR")
    monkeypatch.setattr("qdash.runtime.web.WEB_DIR", Path("/nonexistent/qdash/web"))
    # A developer's built ui/dist must not change what these tests serve.
    monkeypatch.setattr(server, "checkout_ui_dir", lambda root=None: None)
    return recorded


@pytest.fixture
def built_ui(tmp_path: Path) -> Path:
    ui_dir = tmp_path / "dist"
    ui_dir.mkdir()
    (ui_dir / "index.html").write_text("<!doctype html>", encoding="utf-8")
    return ui_dir


def test_migrations_run_before_the_server(calls: list[tuple[str, Any]]) -> None:
    server.start_server(ServerOptions())
    assert [name for name, _ in calls] == ["migrations", "uvicorn"]
    assert calls[0] == ("migrations", False)


def test_skip_migrations(calls: list[tuple[str, Any]]) -> None:
    server.start_server(ServerOptions(skip_migrations=True))
    assert [name for name, _ in calls] == ["uvicorn"]


def test_defaults_bind_loopback_on_the_settings_port(calls: list[tuple[str, Any]]) -> None:
    server.start_server(ServerOptions(skip_migrations=True))
    app, kwargs = calls[0][1]
    assert app == "qdash.api.main:app"
    assert kwargs == {"host": "127.0.0.1", "port": 5715, "workers": 1}


def test_port_follows_api_port(
    calls: list[tuple[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("API_PORT", "6000")
    server.start_server(ServerOptions(skip_migrations=True))
    assert calls[0][1][1]["port"] == 6000


def test_explicit_host_port_and_workers(calls: list[tuple[str, Any]]) -> None:
    options = ServerOptions(host="192.0.2.10", port=8080, workers=4, skip_migrations=True)
    server.start_server(options)
    assert calls[0][1][1] == {"host": "192.0.2.10", "port": 8080, "workers": 4}


def test_reload_watches_the_qdash_package_not_the_working_directory(
    calls: list[tuple[str, Any]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    server.start_server(ServerOptions(reload=True, skip_migrations=True))
    kwargs = calls[0][1][1]
    assert kwargs["reload"] is True
    assert "workers" not in kwargs
    (watched,) = kwargs["reload_dirs"]
    assert (Path(watched) / "runtime" / "server.py").is_file()
    assert Path(watched) != tmp_path


@pytest.mark.parametrize(
    "options",
    [
        ServerOptions(reload=True, workers=2),
        ServerOptions(dev=True, workers=2),
        ServerOptions(workers=0),
        ServerOptions(port=0),
        ServerOptions(port=70000),
    ],
)
def test_invalid_options_fail_before_migrations(
    calls: list[tuple[str, Any]], options: ServerOptions
) -> None:
    with pytest.raises(ServerOptionsError):
        server.start_server(options)
    assert calls == []


def test_a_failed_migration_never_starts_the_server(
    calls: list[tuple[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    def failing(*, dry_run: bool) -> dict[str, Any]:
        raise RuntimeError("migration failed")

    monkeypatch.setattr("qdash.dbmodel.migration.run_pending_migrations_from_environment", failing)
    with pytest.raises(RuntimeError, match="migration failed"):
        server.start_server(ServerOptions())
    assert calls == []


def test_without_a_built_ui_the_api_is_served_alone(calls: list[tuple[str, Any]]) -> None:
    server.start_server(ServerOptions(skip_migrations=True))
    app, kwargs = calls[0][1]
    assert app == "qdash.api.main:app"
    assert "factory" not in kwargs
    assert "QDASH_UI_DIR" not in os.environ


def test_a_bundled_ui_is_served_by_default(
    calls: list[tuple[str, Any]], built_ui: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("qdash.runtime.web.WEB_DIR", built_ui)
    server.start_server(ServerOptions(skip_migrations=True))
    app, kwargs = calls[0][1]
    assert app == "qdash.runtime.web:create_web_app_from_environment"
    assert kwargs["factory"] is True
    assert os.environ["QDASH_UI_DIR"] == str(built_ui)


def test_ui_dir_is_served_and_exported_as_an_absolute_path(
    calls: list[tuple[str, Any]], built_ui: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(built_ui.parent)
    server.start_server(ServerOptions(ui=True, ui_dir=Path("dist"), skip_migrations=True))
    assert calls[0][1][0] == server.WEB_APP_FACTORY
    assert os.environ["QDASH_UI_DIR"] == str(built_ui.resolve())


def test_no_ui_serves_the_api_even_with_a_bundled_ui(
    calls: list[tuple[str, Any]], built_ui: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("qdash.runtime.web.WEB_DIR", built_ui)
    server.start_server(ServerOptions(ui=False, skip_migrations=True))
    assert calls[0][1][0] == "qdash.api.main:app"


@pytest.mark.parametrize(
    ("options", "message"),
    [
        (ServerOptions(ui=True), "--ui needs a built UI"),
        (ServerOptions(ui_dir=Path("/nonexistent/dist")), "holds no built UI"),
        (ServerOptions(ui=False, ui_dir=Path("/nonexistent/dist")), "--no-ui"),
    ],
)
def test_ui_errors_fail_before_migrations(
    calls: list[tuple[str, Any]], options: ServerOptions, message: str
) -> None:
    with pytest.raises(ServerOptionsError, match=message):
        server.start_server(options)
    assert calls == []


def test_a_ui_dir_whose_index_escapes_is_refused(
    calls: list[tuple[str, Any]], tmp_path: Path
) -> None:
    (tmp_path / "secret.html").write_text("secret", encoding="utf-8")
    ui_dir = tmp_path / "dist"
    ui_dir.mkdir()
    (ui_dir / "index.html").symlink_to(tmp_path / "secret.html")
    with pytest.raises(ServerOptionsError, match="holds no built UI"):
        server.start_server(ServerOptions(ui_dir=ui_dir, skip_migrations=True))
    assert calls == []


def _gunicorn(**overrides: Any) -> ServerOptions:
    return replace(ServerOptions(server="gunicorn", ui=False), **overrides)


def test_gunicorn_replaces_the_process_after_the_migrations(
    calls: list[tuple[str, Any]],
) -> None:
    with pytest.raises(SystemExit):
        server.start_server(_gunicorn(host="0.0.0.0", forwarded_allow_ips="*"))  # noqa: S104
    assert [name for name, _ in calls] == ["migrations", "exec"]
    file, argv = calls[1][1]
    assert Path(file) == Path(sys.executable).with_name("gunicorn")
    assert argv == [
        "gunicorn", "qdash.api.main:app", "--workers", "4",
        "--worker-class", "uvicorn.workers.UvicornWorker", "--bind", "0.0.0.0:5715",
        "--forwarded-allow-ips=*",
    ]  # fmt: skip


def test_gunicorn_skips_migrations_on_request(calls: list[tuple[str, Any]]) -> None:
    with pytest.raises(SystemExit):
        server.start_server(_gunicorn(skip_migrations=True))
    assert [name for name, _ in calls] == ["exec"]


def test_a_failed_migration_never_starts_gunicorn(
    calls: list[tuple[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    def failing(*, dry_run: bool) -> dict[str, Any]:
        raise RuntimeError("migration failed")

    monkeypatch.setattr("qdash.dbmodel.migration.run_pending_migrations_from_environment", failing)
    with pytest.raises(RuntimeError, match="migration failed"):
        server.start_server(_gunicorn())
    assert calls == []


def test_gunicorn_serves_the_api_even_with_a_bundled_ui(
    calls: list[tuple[str, Any]], built_ui: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("qdash.runtime.web.WEB_DIR", built_ui)
    with pytest.raises(SystemExit):
        server.start_server(_gunicorn(ui=None, skip_migrations=True))
    assert calls[0][1][1][1] == "qdash.api.main:app"
    assert "QDASH_UI_DIR" not in os.environ


@pytest.mark.parametrize(
    ("host", "bind"),
    [
        ("127.0.0.1", "127.0.0.1:8080"),
        ("::", "[::]:8080"),
        ("::1", "[::1]:8080"),
        ("[::1]", "[::1]:8080"),
        ("localhost", "localhost:8080"),
    ],
)
def test_gunicorn_binds_the_host_and_port(host: str, bind: str) -> None:
    from gunicorn.util import parse_address

    argv = server.gunicorn_argv(_gunicorn(host=host, port=8080))
    assert argv[argv.index("--bind") + 1] == bind
    assert parse_address(bind) == (host.strip("[]"), 8080)


@pytest.mark.parametrize(
    ("options", "api_workers", "expected"),
    [
        (ServerOptions(server="gunicorn"), None, 4),
        (ServerOptions(server="gunicorn"), "", 4),
        (ServerOptions(server="gunicorn"), " 2 ", 2),
        (ServerOptions(server="gunicorn", workers=3), "2", 3),
        # Compose's API_WORKERS in a shared .env does not change the native server.
        (ServerOptions(), "2", 1),
        (ServerOptions(workers=3), "2", 3),
    ],
)
def test_worker_count(options: ServerOptions, api_workers: str | None, expected: int) -> None:
    environ = {} if api_workers is None else {"API_WORKERS": api_workers}
    assert server.worker_count(options, environ) == expected


@pytest.mark.parametrize("value", ["0", "-1", "four", "1.5"])
def test_an_invalid_api_workers_fails_before_migrations(
    calls: list[tuple[str, Any]], monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("API_WORKERS", value)
    with pytest.raises(
        ServerOptionsError, match="API_WORKERS must be an integer of at least 1, not "
    ):
        server.start_server(_gunicorn())
    assert calls == []


@pytest.mark.parametrize(
    ("log_level", "environ", "expected"),
    [
        (None, {}, None),
        (None, {"API_LOG_LEVEL": "debug"}, "debug"),
        (None, {"API_LOG_LEVEL": " warning "}, "warning"),
        (None, {"API_LOG_LEVEL": ""}, None),
        (None, {"API_LOG_LEVEL": "  "}, None),
        ("error", {"API_LOG_LEVEL": "debug"}, "error"),
        ("error", {}, "error"),
        # LOG_LEVEL is the level of the QDash logs, not gunicorn's.
        (None, {"LOG_LEVEL": "DEBUG"}, None),
        (None, {"LOG_LEVEL": "DEBUG", "API_LOG_LEVEL": "warning"}, "warning"),
    ],
)
def test_gunicorn_log_level(
    monkeypatch: pytest.MonkeyPatch,
    log_level: str | None,
    environ: dict[str, str],
    expected: str | None,
) -> None:
    """--log-level, else API_LOG_LEVEL, else gunicorn's own default."""
    options = _gunicorn(log_level=log_level)
    assert server.gunicorn_log_level(options, environ) == expected

    for name in ("API_LOG_LEVEL", "LOG_LEVEL"):
        monkeypatch.delenv(name, raising=False)
    for name, value in environ.items():
        monkeypatch.setenv(name, value)
    argv = server.gunicorn_argv(options)
    passed = argv[argv.index("--log-level") + 1] if "--log-level" in argv else None
    assert passed == expected


def test_uvicorn_ignores_api_log_level(
    calls: list[tuple[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Compose's API_LOG_LEVEL in a shared .env neither fails nor changes the native server."""
    monkeypatch.setenv("API_LOG_LEVEL", "debug")
    server.start_server(ServerOptions())
    (_app, kwargs) = calls[-1][1]
    assert calls[-1][0] == "uvicorn"
    assert "log_level" not in kwargs


def test_gunicorn_options_are_passed_only_when_given(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("API_LOG_LEVEL", raising=False)
    argv = server.gunicorn_argv(_gunicorn())
    assert not [arg for arg in argv if arg.startswith(("--forwarded-allow-ips", "--log-level"))]
    argv = server.gunicorn_argv(_gunicorn(log_level="debug"))
    assert argv[-2:] == ["--log-level", "debug"]


@pytest.mark.parametrize(
    ("options", "message"),
    [
        (_gunicorn(reload=True), "--reload cannot be combined with --server gunicorn"),
        (_gunicorn(dev=True), "--dev cannot"),
        (_gunicorn(ui=True), "--ui cannot"),
        (_gunicorn(ui=None, ui_dir=Path("ui/dist")), "--ui-dir cannot"),
        (_gunicorn(workers=0), "--workers must be at least 1"),
        (
            ServerOptions(log_level="debug"),
            "--log-level needs --server gunicorn or --server granian",
        ),
    ],
)
def test_invalid_server_combinations_fail_before_migrations(
    calls: list[tuple[str, Any]], options: ServerOptions, message: str
) -> None:
    with pytest.raises(ServerOptionsError, match=message):
        server.start_server(options)
    assert calls == []


def test_uvicorn_trusts_the_named_proxies(calls: list[tuple[str, Any]]) -> None:
    server.start_server(ServerOptions(forwarded_allow_ips="192.0.2.1", skip_migrations=True))
    assert calls[0][1][1]["forwarded_allow_ips"] == "192.0.2.1"


@pytest.mark.parametrize("server_args", [[], ["--server", "gunicorn"]], ids=["uvicorn", "gunicorn"])
@pytest.mark.parametrize("source", ["option", "environment"])
@pytest.mark.parametrize(
    ("option", "variable", "value"),
    [
        ("--workers", "API_WORKERS", "1_0"),
        ("--workers", "API_WORKERS", "0"),
        ("--workers", "API_WORKERS", "-1"),
        ("--workers", "API_WORKERS", "\u0662"),
        ("--port", "API_PORT", "65536"),
        ("--port", "API_PORT", "0"),
        ("--port", "API_PORT", "abc"),
        ("--port", "API_PORT", "57_15"),
    ],
)
def test_bad_numbers_are_usage_errors_before_migrations(
    calls: list[tuple[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    server_args: list[str],
    source: str,
    option: str,
    variable: str,
    value: str,
) -> None:
    """The options and the variables compose.yaml passes to the image follow one rule."""
    if source == "environment" and variable == "API_WORKERS" and not server_args:
        pytest.skip("uvicorn does not read API_WORKERS")
    argv = ["server", "start", "--external", "--no-ui", "--no-banner", *server_args]
    if source == "option":
        argv += [option, value]
    else:
        monkeypatch.setenv(variable, value)

    assert cli.main(argv) == cli.EXIT_USAGE

    name = option if source == "option" else variable
    assert f"error: {name} must be " in capsys.readouterr().err
    assert calls == []


def test_an_invalid_api_port_fails_even_when_port_is_given(
    calls: list[tuple[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The settings of the API read the variable too, after the migrations."""
    monkeypatch.setenv("API_PORT", "abc")
    with pytest.raises(ServerOptionsError, match="API_PORT must be a port"):
        server.start_server(_gunicorn(port=8080))
    assert calls == []


@pytest.fixture
def port_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Restore every spelling of ``API_PORT``, which the server start rewrites."""
    for name in ("API_PORT", "api_port", "Api_Port"):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME"):
        monkeypatch.setenv(name, str(tmp_path / name))


def _config(capsys: pytest.CaptureFixture[str], action: str) -> tuple[int, dict[str, Any]]:
    status = cli.main(["server", "config", action, "--external", "--json"])
    return status, json.loads(capsys.readouterr().out)


@pytest.mark.usefixtures("port_env")
@pytest.mark.parametrize("server_name", ["uvicorn", "gunicorn"])
@pytest.mark.parametrize(
    ("environ", "port"),
    [
        ({"API_PORT": ""}, 5715),
        ({"api_port": "  "}, 5715),
        ({"api_port": "6001"}, 6001),
        ({"Api_Port": "6001"}, 6001),
        ({"API_PORT": "6000", "api_port": "6001"}, 6000),
        ({"api_port": "abc", "API_PORT": "6000"}, 6000),
        ({"API_PORT": "", "api_port": "6001"}, 6001),
        ({"api_port": "abc"}, None),
        ({"API_PORT": "", "api_port": "65536"}, None),
    ],
)
def test_the_start_the_settings_and_the_config_commands_agree_on_api_port(
    calls: list[tuple[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    environ: dict[str, str],
    port: int | None,
    server_name: str,
) -> None:
    from qdash.config import Settings

    for name, value in environ.items():
        monkeypatch.setenv(name, value)

    status, report = _config(capsys, "validate")
    start = ["server", "start", "--external", "--no-ui", "--no-banner", "--server", server_name]
    if port is None:
        assert (status, report["ok"]) == (1, False)
        assert [error["code"] for error in report["errors"]] == ["invalid-number"]
        assert cli.main(start) == cli.EXIT_USAGE
        assert "API_PORT must be a port" in capsys.readouterr().err
        assert calls == []
        return

    assert (status, report["ok"]) == (0, True)
    assert _config(capsys, "view")[1]["ports"]["api_port"] == port
    if server_name == "uvicorn":
        assert cli.main(start) == cli.EXIT_OK
        assert calls[1][1][1]["port"] == port
    else:
        with pytest.raises(SystemExit):
            cli.main(start)
        assert f"127.0.0.1:{port}" in calls[1][1][1]
    # The API process inherits the environment and reads its settings from it.
    assert Settings().api_port == port


@pytest.fixture
def no_sibling_gunicorn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An interpreter directory and a ``PATH`` directory, both without gunicorn."""
    for name in ("venv", "path"):
        (tmp_path / name).mkdir()
    monkeypatch.setattr(sys, "executable", str(tmp_path / "venv" / "python"))
    monkeypatch.setenv("PATH", str(tmp_path / "path"))
    return tmp_path


@pytest.mark.parametrize("unusable", [False, True])
def test_a_missing_gunicorn_is_reported_before_migrations(
    calls: list[tuple[str, Any]],
    no_sibling_gunicorn: Path,
    capsys: pytest.CaptureFixture[str],
    *,
    unusable: bool,
) -> None:
    if unusable:
        (no_sibling_gunicorn / "venv" / "gunicorn").write_text("#!/bin/sh\n", encoding="utf-8")
    argv = ["server", "start", "--external", "--no-ui", "--no-banner", "--server", "gunicorn"]
    assert cli.main(argv) == cli.EXIT_USAGE
    assert "--server gunicorn needs the gunicorn command" in capsys.readouterr().err
    assert calls == []


def test_gunicorn_on_the_path_is_the_fallback(
    calls: list[tuple[str, Any]], no_sibling_gunicorn: Path
) -> None:
    script = no_sibling_gunicorn / "path" / "gunicorn"
    script.write_text("#!/bin/sh\n", encoding="utf-8")
    script.chmod(0o755)
    with pytest.raises(SystemExit):
        server.start_server(_gunicorn())
    assert [name for name, _ in calls] == ["migrations", "exec"]
    assert calls[1][1][0] == str(script)


GRANIAN_FACTORY = "qdash.runtime.granian_app:create_granian_app"


def _granian(**overrides: Any) -> ServerOptions:
    return replace(ServerOptions(server="granian", ui=False), **overrides)


@pytest.fixture
def granian_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A granian command next to the interpreter, so these tests do not need the extra."""
    script = tmp_path / "bin" / "granian"
    script.parent.mkdir()
    script.write_text("#!/bin/sh\n", encoding="utf-8")
    script.chmod(0o755)
    monkeypatch.setattr(sys, "executable", str(script.with_name("python")))
    return script


def test_granian_replaces_the_process_after_the_migrations(
    calls: list[tuple[str, Any]], granian_command: Path
) -> None:
    with pytest.raises(SystemExit):
        server.start_server(_granian(host="0.0.0.0", log_level="Warning"))  # noqa: S104
    assert [name for name, _ in calls] == ["migrations", "execve"]
    file, argv, _env = calls[1][1]
    assert file == str(granian_command)
    assert argv == [
        "granian", GRANIAN_FACTORY, "--factory", "--interface", "asgi",
        "--host", "0.0.0.0", "--port", "5715",  # noqa: S104
        "--workers", "4", "--workers-kill-timeout", "30", "--log-level", "warning",
    ]  # fmt: skip


@pytest.mark.usefixtures("granian_command")
def test_granian_skips_migrations_on_request(calls: list[tuple[str, Any]]) -> None:
    with pytest.raises(SystemExit):
        server.start_server(_granian(skip_migrations=True))
    assert [name for name, _ in calls] == ["execve"]


@pytest.mark.usefixtures("granian_command")
def test_a_failed_migration_never_starts_granian(
    calls: list[tuple[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    def failing(*, dry_run: bool) -> dict[str, Any]:
        raise RuntimeError("migration failed")

    monkeypatch.setattr("qdash.dbmodel.migration.run_pending_migrations_from_environment", failing)
    with pytest.raises(RuntimeError, match="migration failed"):
        server.start_server(_granian())
    assert calls == []


def test_granian_argv_passes_a_log_level_only_when_given(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("API_LOG_LEVEL", "API_WORKERS", "API_PORT"):
        monkeypatch.delenv(name, raising=False)
    argv = server.granian_argv(_granian(port=8080, workers=1))
    assert argv == [
        "granian", GRANIAN_FACTORY, "--factory", "--interface", "asgi",
        "--host", "127.0.0.1", "--port", "8080", "--workers", "1",
        "--workers-kill-timeout", "30",
    ]  # fmt: skip


@pytest.mark.parametrize(("host", "passed"), [("::", "::"), ("[::1]", "::1")])
def test_granian_takes_ipv6_hosts_without_brackets(host: str, passed: str) -> None:
    argv = server.granian_argv(_granian(host=host))
    assert argv[argv.index("--host") + 1] == passed


@pytest.mark.parametrize(
    ("workers", "api_workers", "expected"),
    [(None, None, 4), (None, " ", 4), (None, "2", 2), (1, "2", 1), (3, None, 3)],
)
def test_granian_worker_count(workers: int | None, api_workers: str | None, expected: int) -> None:
    environ = {} if api_workers is None else {"API_WORKERS": api_workers}
    assert server.worker_count(_granian(workers=workers), environ) == expected


@pytest.mark.parametrize(
    ("options", "environ", "expected"),
    [
        (_granian(), {}, None),
        (_granian(), {"API_LOG_LEVEL": " "}, None),
        (_granian(), {"API_LOG_LEVEL": " DEBUG "}, "debug"),
        (_granian(), {"LOG_LEVEL": "DEBUG"}, None),
        (_granian(log_level="NotSet"), {"API_LOG_LEVEL": "debug"}, "notset"),
        (_gunicorn(log_level="debug"), {}, "debug"),
        (ServerOptions(), {"API_LOG_LEVEL": "nonsense"}, None),
    ],
)
def test_server_log_level(
    options: ServerOptions, environ: dict[str, str], expected: str | None
) -> None:
    assert server.server_log_level(options, environ) == expected


@pytest.mark.usefixtures("granian_command")
@pytest.mark.parametrize(
    ("options", "environ", "message"),
    [
        (_granian(reload=True), {}, "--reload cannot be combined with --server granian"),
        (_granian(dev=True), {}, "--dev cannot be combined with --server granian"),
        (_granian(ui=True), {}, "--ui cannot be combined with --server granian"),
        (_granian(ui=None, ui_dir=Path("ui/dist")), {}, "--ui-dir cannot be combined"),
        (_granian(workers=0), {}, "--workers must be at least 1"),
        (_granian(), {"API_WORKERS": "0"}, "API_WORKERS must be"),
        (_granian(), {"API_PORT": "abc"}, "API_PORT must be a port"),
        (_granian(log_level="trace"), {}, "--log-level must be one of critical, .* not 'trace'"),
        (_granian(), {"API_LOG_LEVEL": "trace"}, "API_LOG_LEVEL must be one of"),
        (_granian(host="localhost"), {}, "--host must be an IP address"),
        (_granian(host="[::1"), {}, "--host must be an IP address"),
        (_granian(host="::1]"), {}, "--host must be an IP address"),
        (_granian(host="127.0.0.1]"), {}, "--host must be an IP address"),
        (_granian(host="[127.0.0.1]"), {}, "--host must be an IP address"),
        (_granian(host="::1%lo0"), {}, "--host must be an IP address without a scope"),
        (_granian(host="[::1%lo0]"), {}, "--host must be an IP address without a scope"),
        (_granian(host="::1%bad zone"), {}, "--host must be an IP address without a scope"),
        (_granian(forwarded_allow_ips="::1%lo0"), {}, "scope is not supported"),
        (_granian(forwarded_allow_ips="proxy"), {}, "'proxy' is neither"),
        (_granian(forwarded_allow_ips="*,::1"), {}, "cannot combine"),
        (_granian(), {"FORWARDED_ALLOW_IPS": "127.0.0.1,"}, "'' is neither"),
    ],
)
def test_invalid_granian_settings_fail_before_migrations(
    calls: list[tuple[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    options: ServerOptions,
    environ: dict[str, str],
    message: str,
) -> None:
    for name, value in environ.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(ServerOptionsError, match=message):
        server.start_server(options)
    assert calls == []


@pytest.mark.parametrize(
    ("option", "variable", "expected"),
    [
        (None, None, None),
        (None, "10.0.0.0/8", "10.0.0.0/8"),
        ("*", "10.0.0.0/8", "*"),
        ("", "10.0.0.0/8", ""),
        ("192.0.2.1,2001:db8::/32", None, "192.0.2.1,2001:db8::/32"),
        ("::1", "not checked, because the option wins", "::1"),
    ],
)
def test_granian_env_carries_the_trusted_peers(
    option: str | None, variable: str | None, expected: str | None
) -> None:
    environ = {} if variable is None else {"FORWARDED_ALLOW_IPS": variable}
    env = server.granian_env(_granian(forwarded_allow_ips=option), environ)
    assert env.get("FORWARDED_ALLOW_IPS") == expected


@pytest.mark.usefixtures("granian_command")
def test_ambient_granian_variables_cannot_change_the_options(
    calls: list[tuple[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GRANIAN_URL_PATH_PREFIX", "/api")
    monkeypatch.setenv("GRANIAN_RELOAD", "true")
    monkeypatch.setenv("QDASH_TEST_KEPT", "kept")
    with pytest.raises(SystemExit):
        server.start_server(_granian(forwarded_allow_ips="192.0.2.1"))
    env = calls[1][1][2]
    assert not [name for name in env if name.startswith("GRANIAN_")]
    assert env["QDASH_TEST_KEPT"] == "kept"
    assert env["FORWARDED_ALLOW_IPS"] == "192.0.2.1"
    assert "FORWARDED_ALLOW_IPS" not in os.environ


@pytest.mark.usefixtures("no_sibling_gunicorn")
@pytest.mark.parametrize("mode", [["--external", "--no-ui"], ["--ephemeral"]])
def test_a_missing_granian_extra_is_reported_before_anything_starts(
    calls: list[tuple[str, Any]], capsys: pytest.CaptureFixture[str], mode: list[str]
) -> None:
    argv = ["server", "start", *mode, "--no-banner", "--server", "granian"]
    assert cli.main(argv) == cli.EXIT_USAGE
    error = capsys.readouterr().err
    assert "--server granian needs the granian command" in error
    assert "qdash-app[granian]" in error
    assert "uv sync --extra granian" in error
    assert calls == []


def test_granian_on_the_path_is_the_fallback(no_sibling_gunicorn: Path) -> None:
    script = no_sibling_gunicorn / "path" / "granian"
    script.write_text("#!/bin/sh\n", encoding="utf-8")
    script.chmod(0o755)
    assert server.granian_executable() == str(script)


@pytest.mark.usefixtures("granian_command")
def test_managed_mode_runs_granian_only_behind_caddy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("API_LOG_LEVEL", raising=False)
    options = ServerOptions(server="granian")
    server.validate_managed_options(options, proxy=True)
    # Caddy binds the public host; the API child always gets 127.0.0.1.
    server.validate_managed_options(replace(options, host="localhost"), proxy=True)
    with pytest.raises(ServerOptionsError, match="cannot be combined with --no-proxy"):
        server.validate_managed_options(options, proxy=False)
    server.validate_managed_options(ServerOptions(), proxy=False)


@pytest.mark.usefixtures("granian_command")
@pytest.mark.parametrize(
    ("options", "message"),
    [
        (ServerOptions(server="granian", dev=True), "--dev cannot be combined"),
        (ServerOptions(server="granian", reload=True), "--reload cannot be combined"),
        (ServerOptions(server="granian", ui=True), "--ui cannot be combined"),
        (ServerOptions(server="granian", ui_dir=Path("d")), "--ui-dir cannot be combined"),
        (ServerOptions(server="granian", log_level="debug"), "can only be used with --external"),
        (
            ServerOptions(server="granian", forwarded_allow_ips="*"),
            "can only be used with --external",
        ),
        (ServerOptions(server="gunicorn"), "--server gunicorn can only be used with --external"),
    ],
)
def test_managed_mode_rejects_what_it_cannot_honor(options: ServerOptions, message: str) -> None:
    with pytest.raises(ServerOptionsError, match=message):
        server.validate_managed_options(options)


@pytest.mark.usefixtures("granian_command")
def test_managed_mode_checks_the_granian_log_level_first(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("API_LOG_LEVEL", "trace")
    with pytest.raises(ServerOptionsError, match="API_LOG_LEVEL must be one of"):
        server.validate_managed_options(ServerOptions(server="granian"))


def test_the_managed_api_child_runs_the_chosen_server() -> None:
    argv = api_argv(ServerOptions(server="granian", ui=False), None, 15715)
    assert argv[argv.index("--server") + 1] == "granian"
    assert {"--external", "--skip-migrations", "--no-ui"} <= set(argv)
    assert argv[argv.index("--workers") + 1] == "1"
    assert "--server" not in api_argv(ServerOptions(), None, 15715)
