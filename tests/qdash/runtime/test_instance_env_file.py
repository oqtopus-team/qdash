"""``<home>/.env``, the default port 5714, and the ``data/plugins/qubex`` configuration tree.

A managed persistent instance reads the settings file ``qdash server init`` writes into its
home without ``--env-file``; ``--no-env-file``, ``--external``, ``--ephemeral``, and ``--demo``
never read it, and the ``.env`` of the current directory is read only when it is the home.
"""

from __future__ import annotations

import json
import os
from typing import TYPE_CHECKING, Any

import pytest

from qdash.config import Settings
from qdash.runtime import cli, local, local_env
from qdash.runtime.config_cli import run_validate, run_view
from qdash.runtime.config_view import ConfigOptions
from qdash.runtime.env_file import EnvFileError, load_instance_env_file
from qdash.runtime.init_cli import InitOptions, next_commands, resolve_settings, run_init
from qdash.runtime.instance import InstanceLayout
from qdash.runtime.local import LocalOptions
from qdash.runtime.server import ServerOptions

if TYPE_CHECKING:
    from pathlib import Path

PROBE = "QDASH_ENV_FILE_PROBE"
ISOLATED_ENV = (
    PROBE,
    "QDASH_HOME",
    "QDASH_PORT",
    "API_PORT",
    "DEFAULT_BACKEND",
    "QDASH_CONFIG_DIR",
    "QDASH_CONFIG_OVERRIDE_DIR",
    "QDASH_LOG_DIR",
    "CALIB_DATA_PATH",
    "QUBEX_CONFIG_PATH",
    "CONFIG_PATH",
    "CALIB_TASKS_EXTRA_PATHS",
    "XDG_CONFIG_HOME",
)


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Undo what the commands write to os.environ, and keep the default home in ``tmp_path``."""
    for name in ISOLATED_ENV:
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg-data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    monkeypatch.chdir(tmp_path)


def _default_home(tmp_path: Path) -> Path:
    return (tmp_path / "xdg-data" / "qdash").resolve()


def _settings_file(home: Path, text: str = f"{PROBE}=from-home\n") -> Path:
    home.mkdir(parents=True, exist_ok=True)
    path = home / ".env"
    path.write_text(text, encoding="utf-8")
    return path


def _record_local(monkeypatch: pytest.MonkeyPatch) -> list[tuple[ServerOptions, LocalOptions]]:
    calls: list[tuple[ServerOptions, LocalOptions]] = []

    def run(server: ServerOptions, options: LocalOptions, _console: Any, *, version: str) -> int:
        calls.append((server, options))
        return 0

    monkeypatch.setattr("qdash.runtime.local.run_local_server", run)
    monkeypatch.setattr("qdash.runtime.server.start_server", lambda _options: None)
    monkeypatch.setattr("qdash.runtime.bootstrap.demo_backend_problem", lambda: None)
    return calls


def _never_start(monkeypatch: pytest.MonkeyPatch) -> None:
    def never(*_args: Any, **_kwargs: Any) -> int:
        pytest.fail("nothing starts with a broken settings file")

    monkeypatch.setattr("qdash.runtime.local.run_local_server", never)
    monkeypatch.setattr("qdash.runtime.server.start_server", never)


def _env(tmp_path: Path, **extra: str) -> dict[str, str]:
    return {
        "XDG_CONFIG_HOME": str(tmp_path / "xdg-config"),
        "XDG_DATA_HOME": str(tmp_path / "xdg-data"),
        **extra,
    }


def _view(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    environ: dict[str, str],
    options: ConfigOptions,
) -> dict[str, Any]:
    capsys.readouterr()
    status = run_view(options, show_sources=True, as_json=True, environ=environ, cwd=tmp_path)
    assert status == 0
    return json.loads(capsys.readouterr().out)


def _validate(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    environ: dict[str, str],
    options: ConfigOptions,
) -> tuple[int, dict[str, Any]]:
    capsys.readouterr()
    status = run_validate(options, as_json=True, environ=environ, cwd=tmp_path, container=False)
    return status, json.loads(capsys.readouterr().out)


@pytest.mark.parametrize("how", ["default", "QDASH_HOME", "--home"])
def test_start_reads_the_settings_file_of_the_home(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, how: str
) -> None:
    calls = _record_local(monkeypatch)
    home = _default_home(tmp_path) if how == "default" else (tmp_path / "lab").resolve()
    _settings_file(home)
    argv = ["server", "start"]
    if how == "QDASH_HOME":
        monkeypatch.setenv("QDASH_HOME", str(home))
    elif how == "--home":
        argv += ["--home", "lab"]

    assert cli.main(argv) == 0

    assert os.environ[PROBE] == "from-home"
    assert calls[0][1].home == home


def test_the_shell_wins_over_the_settings_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _record_local(monkeypatch)
    _settings_file(_default_home(tmp_path), f"{PROBE}=from-home\nQDASH_PORT=6100\n")
    monkeypatch.setenv(PROBE, "from-shell")

    assert cli.main(["server", "start"]) == 0

    assert os.environ[PROBE] == "from-shell"
    assert os.environ["QDASH_PORT"] == "6100"


def test_a_home_in_the_settings_file_never_moves_the_instance(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls = _record_local(monkeypatch)
    home = _default_home(tmp_path)
    _settings_file(home, f"QDASH_HOME={tmp_path / 'elsewhere'}\n{PROBE}=from-home\n")

    assert cli.main(["server", "start"]) == 0

    assert calls[0][1].home == home


@pytest.mark.parametrize(
    "flags",
    [["--no-env-file"], ["--ephemeral"], ["--demo"], ["--ephemeral", "--demo"], ["--external"]],
)
def test_start_skips_the_settings_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, flags: list[str]
) -> None:
    calls = _record_local(monkeypatch)
    _settings_file(_default_home(tmp_path))

    assert cli.main(["server", "start", *flags]) == 0

    assert PROBE not in os.environ
    if "--external" not in flags:
        assert calls[0][1].home is None


def test_an_explicit_env_file_replaces_the_settings_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls = _record_local(monkeypatch)
    _settings_file(_default_home(tmp_path), "QDASH_ENV_FILE_OTHER=from-home\n")
    (tmp_path / "lab.env").write_text(f"{PROBE}=from-lab\n")
    monkeypatch.setenv("QDASH_ENV_FILE_OTHER", "")
    monkeypatch.delenv("QDASH_ENV_FILE_OTHER")

    assert cli.main(["server", "start", "--env-file", "lab.env"]) == 0

    assert os.environ[PROBE] == "from-lab"
    assert "QDASH_ENV_FILE_OTHER" not in os.environ
    assert calls[0][1].home is None


@pytest.mark.parametrize(
    "command",
    [["server", "start"], ["server", "config", "view"], ["server", "config", "validate"]],
)
def test_env_file_and_no_env_file_are_exclusive(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, command: list[str]
) -> None:
    (tmp_path / "lab.env").write_text("")
    with pytest.raises(SystemExit) as exited:
        cli.main([*command, "--env-file", "lab.env", "--no-env-file"])
    assert exited.value.code == cli.EXIT_USAGE
    assert "not allowed with argument" in capsys.readouterr().err


def test_worker_start_has_no_no_env_file_option(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exited:
        cli.main(["worker", "start", "--no-env-file"])
    assert exited.value.code == cli.EXIT_USAGE


def test_a_dotenv_in_the_current_directory_is_never_read(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _record_local(monkeypatch)
    # A Docker Compose project as the current directory, and homes elsewhere without a .env.
    project = tmp_path / "compose-project"
    project.mkdir()
    (project / ".env").write_text(f"{PROBE}=from-dotenv\nDEFAULT_BACKEND=from-dotenv\n")
    monkeypatch.chdir(project)
    assert cli.main(["server", "start"]) == 0
    assert cli.main(["server", "start", "--home", str(tmp_path / "lab")]) == 0
    assert PROBE not in os.environ

    for argv in ([], ["--home", str(tmp_path / "lab")]):
        assert cli.main(["server", "config", "view", "--json", *argv]) == 0
        view = json.loads(capsys.readouterr().out)
        assert view["backend"]["default_backend"] is None


def test_the_current_directory_counts_only_when_it_is_the_home(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls = _record_local(monkeypatch)
    (tmp_path / ".env").write_text(f"{PROBE}=from-home\n")
    assert cli.main(["server", "start", "--home", "."]) == 0
    assert os.environ[PROBE] == "from-home"
    assert calls[0][1].home == tmp_path.resolve()


def _broken(home: Path, kind: str) -> str:
    home.mkdir(parents=True, exist_ok=True)
    path = home / ".env"
    if kind == "directory":
        path.mkdir()
        return "is a directory"
    if kind == "syntax":
        path.write_text(f"{PROBE}=ok\nthis is not dotenv\n")
        return "cannot parse the statement at line 2"
    path.write_bytes(b"\xff\xfe\x00")
    return "cannot be read"


@pytest.mark.parametrize("kind", ["directory", "syntax", "binary"])
@pytest.mark.parametrize(
    "command",
    [["server", "start"], ["server", "config", "view"], ["server", "config", "validate"]],
)
def test_a_broken_settings_file_is_a_usage_error(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    kind: str,
    command: list[str],
) -> None:
    _never_start(monkeypatch)
    reason = _broken(_default_home(tmp_path), kind)

    assert cli.main(command) == cli.EXIT_USAGE

    err = capsys.readouterr().err
    assert str(_default_home(tmp_path) / ".env") in err
    assert reason in err
    assert "--no-env-file" in err
    assert PROBE not in os.environ


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root can read any file"
)
def test_an_unreadable_settings_file_is_an_error(tmp_path: Path) -> None:
    path = _settings_file(tmp_path / "home")
    path.chmod(0)
    try:
        with pytest.raises(EnvFileError, match="cannot be read"):
            load_instance_env_file(tmp_path / "home", {})
    finally:
        path.chmod(0o600)


def test_a_broken_settings_file_is_skipped_with_no_env_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls = _record_local(monkeypatch)
    _broken(_default_home(tmp_path), "syntax")
    assert cli.main(["server", "start", "--no-env-file"]) == 0
    assert len(calls) == 1


def test_a_missing_settings_file_is_skipped(tmp_path: Path) -> None:
    environ: dict[str, str] = {}
    assert load_instance_env_file(tmp_path / "home", environ) is None
    assert environ == {}


def test_view_reads_the_settings_file_with_its_source(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    home = tmp_path / "lab"
    _settings_file(home, "DEFAULT_BACKEND=qubex\nQDASH_PORT=6100\n")
    environ = _env(tmp_path, QDASH_HOME=str(home))

    view = _view(capsys, tmp_path, environ, ConfigOptions())

    assert view["home"] == str(home.resolve())
    assert view["sources"]["home"] == "env"
    assert view["backend"]["default_backend"] == "qubex"
    assert view["sources"]["backend.default_backend"] == "env-file"
    assert view["ports"]["public_port"] == 6100
    assert view["sources"]["ports.public_port"] == "env-file"


def test_view_ranks_the_settings_file_below_the_shell_and_the_options(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    home = _default_home(tmp_path)
    _settings_file(home, f"DEFAULT_BACKEND=qubex\nQDASH_LOG_DIR={tmp_path / 'file-logs'}\n")
    environ = _env(tmp_path, DEFAULT_BACKEND="qubex_emulator")

    view = _view(capsys, tmp_path, environ, ConfigOptions(log_dir="cli-logs"))

    assert view["sources"]["home"] == "default"
    assert view["backend"]["default_backend"] == "qubex_emulator"
    assert view["sources"]["backend.default_backend"] == "env"
    assert view["paths"]["log_dir"] == str(tmp_path / "cli-logs")
    assert view["sources"]["paths.log_dir"] == "cli"


def test_view_keeps_the_home_whose_settings_file_it_read(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    home = _default_home(tmp_path)
    _settings_file(home, f"QDASH_HOME={tmp_path / 'elsewhere'}\n")

    view = _view(capsys, tmp_path, _env(tmp_path), ConfigOptions())

    assert view["home"] == str(home)
    assert view["paths"]["plugins_data_dir"] == str(home / "data" / "plugins")


@pytest.mark.parametrize("options", [ConfigOptions(no_env_file=True), ConfigOptions(external=True)])
def test_view_skips_the_settings_file(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, options: ConfigOptions
) -> None:
    _settings_file(_default_home(tmp_path), "DEFAULT_BACKEND=qubex\n")
    view = _view(capsys, tmp_path, _env(tmp_path), options)
    assert view["backend"]["default_backend"] is None


def test_validate_reads_the_settings_file(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _settings_file(_default_home(tmp_path), "QDASH_PORT=http\n")

    status, report = _validate(capsys, tmp_path, _env(tmp_path), ConfigOptions())
    assert status == 1
    assert report["errors"][0]["message"] == "QDASH_PORT must be a port between 1 and 65535"

    status, report = _validate(capsys, tmp_path, _env(tmp_path), ConfigOptions(no_env_file=True))
    assert status == 0


def test_the_managed_default_port_is_5714(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    assert local.DEFAULT_API_PORT == 5714
    view = _view(capsys, tmp_path, _env(tmp_path), ConfigOptions())
    assert view["ports"] == {"api_port": 5714, "public_port": 5714, "ui_port": 5714}
    assert view["public"]["public_url"] == "http://127.0.0.1:5714"


def test_external_keeps_the_api_port_5715(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert Settings.model_fields["api_port"].default == 5715
    view = _view(capsys, tmp_path, _env(tmp_path), ConfigOptions(external=True))
    assert view["ports"]["api_port"] == 5715

    monkeypatch.setattr("qdash.runtime.server.start_server", lambda _options: None)
    assert cli.main(["server", "start", "--external"]) == 0
    assert "http://127.0.0.1:5715/api" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("port", "environ", "expected"),
    [
        (7000, {"QDASH_PORT": "6100", "API_PORT": "6000"}, 7000),
        (None, {"QDASH_PORT": "6100", "API_PORT": "6000"}, 6100),
        (None, {"API_PORT": "6000"}, 6000),
        (None, {}, 5714),
    ],
)
def test_managed_port_precedence(port: int | None, environ: dict[str, str], expected: int) -> None:
    pick = iter([1, 2]).__next__
    ports = local.resolve_ports(ServerOptions(port=port), LocalOptions(), environ, pick=pick)
    assert ports.api == expected


def test_an_ephemeral_instance_picks_a_free_public_port() -> None:
    picked = iter(range(20000, 20010))
    ports = local.resolve_ports(
        ServerOptions(), LocalOptions(ephemeral=True), {}, pick=lambda: next(picked)
    )
    assert ports.api == 20000
    assert ports.api != local.DEFAULT_API_PORT


def test_a_new_instance_uses_the_qubex_plugin_directory(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    layout = InstanceLayout(_default_home(tmp_path))
    layout.create()

    view = _view(capsys, tmp_path, _env(tmp_path), ConfigOptions())

    expected = str(layout.data_dir / "plugins" / "qubex")
    assert view["paths"]["qubex_config_path"] == view["paths"]["config_path"] == expected
    assert view["sources"]["paths.qubex_config_path"] == "instance-default"
    assert not layout.legacy_config_tree_dir.exists()
    status, report = _validate(capsys, tmp_path, _env(tmp_path), ConfigOptions())
    assert status == 0
    assert "deprecated-config-dir" not in [w["code"] for w in report["warnings"]]


def _legacy_tree(layout: InstanceLayout) -> None:
    (layout.legacy_config_tree_dir / "demo-16q").mkdir(parents=True)


def test_a_legacy_config_tree_with_files_is_still_used_and_warned_about(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    layout = InstanceLayout(_default_home(tmp_path))
    _legacy_tree(layout)
    layout.create()

    view = _view(capsys, tmp_path, _env(tmp_path), ConfigOptions())
    assert view["paths"]["qubex_config_path"] == str(layout.legacy_config_tree_dir)
    assert not layout.qubex_config_dir.exists()

    status, report = _validate(capsys, tmp_path, _env(tmp_path), ConfigOptions())
    assert status == 0
    warnings = [w for w in report["warnings"] if w["code"] == "deprecated-config-dir"]
    assert len(warnings) == 1
    assert str(layout.legacy_config_tree_dir) in warnings[0]["message"]
    assert str(layout.qubex_config_dir) in warnings[0]["message"]
    assert "QUBEX_CONFIG_PATH" in warnings[0]["message"]


def test_an_empty_legacy_config_tree_is_ignored(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    layout = InstanceLayout(_default_home(tmp_path))
    layout.legacy_config_tree_dir.mkdir(parents=True)

    assert layout.config_tree_dir == layout.qubex_config_dir
    status, report = _validate(capsys, tmp_path, _env(tmp_path), ConfigOptions())
    assert status == 0
    assert "deprecated-config-dir" not in [w["code"] for w in report["warnings"]]


@pytest.mark.parametrize("name", ["QUBEX_CONFIG_PATH", "CONFIG_PATH"])
def test_a_named_config_tree_wins_over_the_legacy_one_without_a_warning(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, name: str
) -> None:
    layout = InstanceLayout(_default_home(tmp_path))
    _legacy_tree(layout)
    chosen = tmp_path / "qubex-config"
    chosen.mkdir()
    environ = _env(tmp_path, **{name: str(chosen)})

    view = _view(capsys, tmp_path, environ, ConfigOptions())
    assert view["paths"]["qubex_config_path"] == str(chosen)
    _status, report = _validate(capsys, tmp_path, environ, ConfigOptions())
    assert "deprecated-config-dir" not in [w["code"] for w in report["warnings"]]


def test_services_use_the_legacy_tree_only_while_it_holds_files(tmp_path: Path) -> None:
    layout = InstanceLayout(tmp_path / "home")
    ports = local.Ports(api=5714, prefect=4200, mongo=27018)
    env = local_env.service_env(layout, ports, None, {})
    assert env["QUBEX_CONFIG_PATH"] == env["CONFIG_PATH"] == str(layout.qubex_config_dir)

    _legacy_tree(layout)
    env = local_env.service_env(layout, ports, None, {})
    assert env["QUBEX_CONFIG_PATH"] == env["CONFIG_PATH"] == str(layout.legacy_config_tree_dir)


def test_init_then_validate_and_start_need_no_options(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    calls = _record_local(monkeypatch)
    # Only the variables of a clean shell, so the developer's own settings cannot warn.
    for name in list(os.environ):
        if name not in {"PATH", "HOME", "TMPDIR", "XDG_DATA_HOME", "XDG_CONFIG_HOME"}:
            monkeypatch.delenv(name)
    assert cli.main(["server", "init", "--non-interactive"]) == 0
    out = capsys.readouterr().out
    assert "  qdash server config validate\n" in out
    assert "  qdash server start\n" in out

    assert cli.main(["server", "config", "validate", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["errors"] == report["warnings"] == []

    assert cli.main(["server", "start"]) == 0
    assert calls[0][1].home == _default_home(tmp_path)
    assert os.environ["QDASH_PORT"] == "5714"
    assert os.environ["DEFAULT_BACKEND"] == "qubex_emulator"


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        (InitOptions(), ""),
        (InitOptions(home="lab"), " --home {home}"),
        (InitOptions(env_file="lab.env"), " --env-file {cwd}/lab.env"),
        (InitOptions(home="lab", env_file="lab.env"), " --home {home} --env-file {cwd}/lab.env"),
    ],
)
def test_next_commands_name_only_what_is_not_the_default(
    tmp_path: Path, options: InitOptions, expected: str
) -> None:
    environ = _env(tmp_path)
    settings = resolve_settings(options, environ, tmp_path)
    suffix = expected.format(home=tmp_path / "lab", cwd=tmp_path)
    assert next_commands(settings, environ) == [
        f"qdash server config validate{suffix}",
        f"qdash server start{suffix}",
    ]


def test_next_commands_omit_a_home_that_qdash_home_names(tmp_path: Path) -> None:
    environ = _env(tmp_path, QDASH_HOME=str(tmp_path / "lab"))
    settings = resolve_settings(InitOptions(home="lab"), environ, tmp_path)
    assert next_commands(settings, environ)[1] == "qdash server start"


def test_init_writes_the_default_port_5714(tmp_path: Path) -> None:
    environ = _env(tmp_path)
    assert run_init(InitOptions(home="home"), environ=environ, cwd=tmp_path) == 0
    text = (tmp_path / "home" / ".env").read_text(encoding="utf-8")
    assert "QDASH_PORT=5714\n" in text
    assert f"#   qdash server start --home {tmp_path / 'home'}\n" in text


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root can list any directory"
)
def test_an_unlistable_legacy_config_tree_is_kept(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    layout = InstanceLayout(_default_home(tmp_path))
    _legacy_tree(layout)
    # Searchable, so its files are still readable by name, but its entries cannot be listed.
    layout.legacy_config_tree_dir.chmod(0o100)
    try:
        assert layout.uses_legacy_config_tree()
        assert layout.config_tree_dir == layout.legacy_config_tree_dir
        status, report = _validate(capsys, tmp_path, _env(tmp_path), ConfigOptions())
        assert status == 0
        assert "deprecated-config-dir" in [w["code"] for w in report["warnings"]]
    finally:
        layout.legacy_config_tree_dir.chmod(0o700)


def test_a_legacy_config_tree_that_is_a_file_is_ignored(tmp_path: Path) -> None:
    layout = InstanceLayout(tmp_path / "home")
    layout.data_dir.mkdir(parents=True)
    layout.legacy_config_tree_dir.write_text("not a tree")
    assert not layout.uses_legacy_config_tree()
    assert layout.config_tree_dir == layout.qubex_config_dir


COMMANDS = [["server", "start"], ["server", "config", "view"], ["server", "config", "validate"]]


@pytest.mark.parametrize("value", ["", "  "])
@pytest.mark.parametrize("flag", ["--env-file", "--home"])
@pytest.mark.parametrize("command", COMMANDS)
def test_an_empty_env_file_or_home_is_a_usage_error(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    command: list[str],
    flag: str,
    value: str,
) -> None:
    _never_start(monkeypatch)
    # An empty option must never fall back to the default home's settings file.
    _settings_file(_default_home(tmp_path))

    assert cli.main([*command, f"{flag}={value}"]) == cli.EXIT_USAGE

    assert f"{flag} must not be empty" in capsys.readouterr().err
    assert PROBE not in os.environ


@pytest.mark.parametrize("flag", ["--env-file", "--home"])
def test_an_empty_option_is_rejected_by_the_config_api(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, flag: str
) -> None:
    options = ConfigOptions(env_file="") if flag == "--env-file" else ConfigOptions(home="")
    assert run_view(options, environ=_env(tmp_path), cwd=tmp_path) == cli.EXIT_USAGE
    assert f"{flag} must not be empty" in capsys.readouterr().err


@pytest.mark.parametrize("command", COMMANDS)
@pytest.mark.parametrize("given", ["QDASH_HOME", "--home"])
def test_a_home_that_cannot_be_expanded_is_a_usage_error(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    command: list[str],
    given: str,
) -> None:
    _never_start(monkeypatch)
    unknown = "~qdash-no-such-user-xyz/q"
    argv = [*command]
    if given == "QDASH_HOME":
        monkeypatch.setenv("QDASH_HOME", unknown)
    else:
        argv += ["--home", unknown]

    assert cli.main(argv) == cli.EXIT_USAGE

    err = capsys.readouterr().err
    assert "the instance home cannot be resolved" in err
    assert "Traceback" not in err


def test_a_home_from_an_explicit_env_file_that_cannot_be_expanded_is_a_usage_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _never_start(monkeypatch)
    (tmp_path / "lab.env").write_text("QDASH_HOME=~qdash-no-such-user-xyz/q\n")
    assert cli.main(["server", "start", "--env-file", "lab.env"]) == cli.EXIT_USAGE
    assert "the instance home cannot be resolved" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        (f"{PROBE}=a\0b\n", "the value holds a NUL character"),
        (f"{PROBE}=ok\n'A=B'=x\n", "the variable name holds '=' or a NUL character at line 2"),
        ("'A\0B'=x\n", "the variable name holds '=' or a NUL character"),
    ],
)
@pytest.mark.parametrize("command", COMMANDS)
def test_a_settings_file_no_environment_can_hold_is_a_usage_error(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    command: list[str],
    text: str,
    reason: str,
) -> None:
    _never_start(monkeypatch)
    path = _settings_file(_default_home(tmp_path), text)

    assert cli.main(command) == cli.EXIT_USAGE

    err = capsys.readouterr().err
    assert f"{path}: {reason}" in err
    assert PROBE not in os.environ


def test_strict_parsing_rejects_names_and_values_no_environment_can_hold(tmp_path: Path) -> None:
    from qdash.runtime.env_file import load_env_file

    for text, reason in (
        ("A=x\0y\n", "value holds a NUL"),
        ("'A=B'=x\n", "name holds '='"),
        ("'A\0B'=x\n", "name holds '='"),
    ):
        path = tmp_path / "bad.env"
        path.write_text(text)
        environ: dict[str, str] = {}
        with pytest.raises(EnvFileError, match=reason):
            load_env_file(str(path), environ, strict=True)
        assert environ == {}
        # Without strict, the statement is skipped instead of failing later in os.environ.
        assert load_env_file(str(path), environ) == []
