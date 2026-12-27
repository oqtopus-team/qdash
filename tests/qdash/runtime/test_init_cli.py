"""``qdash server init``: the scaffolded home and settings file of a managed instance."""

from __future__ import annotations

import io
import json
import os
import stat
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import pytest

from qdash.runtime import cli
from qdash.runtime.config_cli import run_validate
from qdash.runtime.config_view import ConfigOptions
from qdash.runtime.env_file import load_env_file
from qdash.runtime.init_cli import (
    EXIT_OK,
    EXIT_USAGE,
    InitOptions,
    config_summary,
    next_commands,
    resolve_settings,
    run_init,
    scaffold,
)

if TYPE_CHECKING:
    from pathlib import Path


def _env(tmp_path: Path, **extra: str) -> dict[str, str]:
    return {
        "XDG_CONFIG_HOME": str(tmp_path / "xdg-config"),
        "XDG_DATA_HOME": str(tmp_path / "xdg-data"),
        "METRIC_RUNNER_SOCKET": str(tmp_path / "none.sock"),
        **extra,
    }


def _init(
    tmp_path: Path, options: InitOptions, *, answers: str = "", **extra: str
) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    status = run_init(
        options,
        environ=_env(tmp_path, **extra),
        cwd=tmp_path,
        stdin=io.StringIO(answers),
        stdout=out,
        stderr=err,
    )
    return status, out.getvalue(), err.getvalue()


def _validate(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, home: Path, env_file: Path
) -> tuple[int, dict[str, Any]]:
    capsys.readouterr()
    status = run_validate(
        ConfigOptions(home=str(home), env_file=str(env_file)),
        as_json=True,
        environ=_env(tmp_path),
        cwd=tmp_path,
        container=False,
    )
    return status, json.loads(capsys.readouterr().out)


def _settings(env_file: Path) -> dict[str, str]:
    environ: dict[str, str] = {}
    load_env_file(str(env_file), environ)
    return environ


def test_defaults_scaffold_a_home_that_validates_cleanly(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    status, out, err = _init(tmp_path, InitOptions())
    home = tmp_path / "xdg-data" / "qdash"
    env_file = home / ".env"

    assert status == EXIT_OK, err
    assert (home / "config.d" / "plugins").is_dir()
    assert not (home / "config.d" / "plugins" / "qubex.yaml").exists()
    assert _settings(env_file) == {
        "QDASH_HOME": str(home.resolve()),
        "ENV": "local",
        "DEFAULT_BACKEND": "qubex_emulator",
        "QDASH_PORT": "5714",
    }
    text = env_file.read_text(encoding="utf-8")
    for example in ("# CLIENT_URL=", "# QUBEX_CONFIG_PATH=", "# PI_AGENT_RUNTIME_URL=",
                    "# AGENT_RUNTIME_TOKEN_FILE="):  # fmt: skip
        assert example in text
    assert "PASSWORD" not in text
    assert f"created     {env_file}" in out
    settings = resolve_settings(InitOptions(), _env(tmp_path), tmp_path)
    assert next_commands(settings, _env(tmp_path)) == [
        "qdash server config validate",
        "qdash server start",
    ]
    for command in next_commands(settings, _env(tmp_path)):
        assert f"  {command}\n" in out
    assert "#   qdash server start\n" in text

    status, report = _validate(capsys, tmp_path, home, env_file)
    assert status == 0
    assert report["errors"] == report["warnings"] == []
    # Without --env-file, validate reads <home>/.env itself, as the printed command does.
    capsys.readouterr()
    status = run_validate(
        ConfigOptions(), as_json=True, environ=_env(tmp_path), cwd=tmp_path, container=False
    )
    report = json.loads(capsys.readouterr().out)
    assert status == 0
    assert report["errors"] == report["warnings"] == []


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_the_settings_file_is_private(tmp_path: Path) -> None:
    _init(tmp_path, InitOptions(home="home"))
    mode = stat.S_IMODE((tmp_path / "home" / ".env").stat().st_mode)
    assert mode == 0o600


def test_options_set_the_written_values(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    options = InitOptions(
        home="lab",
        env_file="settings/lab.env",
        port="8080",
        backend="qubex",
        env="staging",
        client_url="https://qdash.example.com/",
    )
    status, _out, err = _init(tmp_path, options)
    home, env_file = tmp_path / "lab", tmp_path / "settings" / "lab.env"

    assert status == EXIT_OK, err
    settings = _settings(env_file)
    assert settings["QDASH_PORT"] == "8080"
    assert settings["DEFAULT_BACKEND"] == "qubex"
    assert settings["ENV"] == "staging"
    assert settings["CLIENT_URL"] == "https://qdash.example.com"
    qubex = home / "config.d" / "plugins" / "qubex.yaml"
    assert all(
        line.startswith("#") for line in qubex.read_text(encoding="utf-8").splitlines() if line
    )

    status, report = _validate(capsys, tmp_path, home, env_file)
    assert status == 0
    assert report["errors"] == report["warnings"] == []


@pytest.mark.parametrize("backend", ["qubex", "qubex_emulator"])
def test_scaffold_creates_and_reports_every_config_location(tmp_path: Path, backend: str) -> None:
    status, out, err = _init(tmp_path, InitOptions(home="home", backend=backend))
    home = tmp_path / "home"
    override, tree = home / "config.d", home / "data" / "plugins" / "qubex"

    assert status == EXIT_OK, err
    for directory in ("app", "domain/topologies", "agent", "plugins"):
        assert (override / directory).is_dir()
        assert f"created     {override / directory}\n" in out
    assert f"Settings:     {home / '.env'}\n" in out
    assert f"App config:   {override / 'app'}\n" in out
    assert f"Topologies:   {override / 'domain/topologies'}\n" in out
    assert f"Agent config: {override / 'agent'} (API keys in .env)\n" in out
    qubex = backend == "qubex"
    assert (override / "plugins" / "qubex.yaml").is_file() is qubex
    assert tree.is_dir() is qubex
    assert (f"created     {tree}\n" in out) is qubex
    assert (f"Qubex config: {tree}\n" in out) is qubex

    _, out, _ = _init(tmp_path, InitOptions(home="home", backend=backend))
    assert f"exists      {override / 'agent'}\n" in out
    assert (f"exists      {tree}\n" in out) is qubex


def test_scaffold_never_creates_an_external_qubex_config_path(tmp_path: Path) -> None:
    settings = resolve_settings(InitOptions(home="home", backend="qubex"), _env(tmp_path), tmp_path)
    external = tmp_path / "chips"
    scaffold(replace(settings, qubex_config_path=external), force=False, environ=_env(tmp_path))
    assert not external.exists()
    assert not (tmp_path / "home" / "data").exists()


def test_the_report_names_the_qubex_config_of_a_kept_settings_file(tmp_path: Path) -> None:
    options = InitOptions(home="home", backend="qubex")
    _init(tmp_path, options)
    chips = tmp_path / "chips"
    (tmp_path / "home" / ".env").write_text(f"QUBEX_CONFIG_PATH={chips}\n", encoding="utf-8")
    _, out, _ = _init(tmp_path, options)
    assert f"Qubex config: {chips}\n" in out


@pytest.mark.parametrize(
    ("saved", "backend", "shell", "shown"),
    [
        ("qubex", None, None, True),
        ("qubex", "qubex_emulator", None, True),
        ("qubex_emulator", "qubex", None, False),
        ("qubex", None, "qubex_emulator", False),
        ("qubex_emulator", None, "qubex", True),
    ],
)
def test_the_report_follows_the_backend_of_a_kept_settings_file(
    tmp_path: Path, saved: str, backend: str | None, shell: str | None, shown: bool
) -> None:
    _init(tmp_path, InitOptions(home="home", backend=saved))
    env_file = tmp_path / "home" / ".env"
    chips = tmp_path / "chips"
    with env_file.open("a", encoding="utf-8") as file:
        file.write(f"QUBEX_CONFIG_PATH={chips}\n")
    extra = {} if shell is None else {"DEFAULT_BACKEND": shell}

    status, out, err = _init(tmp_path, InitOptions(home="home", backend=backend), **extra)

    assert status == EXIT_OK, err
    assert f"kept        {env_file}" in out
    assert (f"Qubex config: {chips}\n" in out) is shown
    assert ("Qubex config:" in out) is shown


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        (("shell", "saved", "settings"), "shell"),
        (("shell", "settings"), "shell"),
        (("saved", "settings"), "saved"),
        (("settings",), "settings"),
        ((), "home/data/plugins/qubex"),
    ],
)
def test_the_qubex_config_of_the_report_follows_the_precedence_of_the_server(
    tmp_path: Path, given: tuple[str, ...], expected: str
) -> None:
    settings = resolve_settings(InitOptions(home="home", backend="qubex"), _env(tmp_path), tmp_path)
    if "settings" in given:
        settings = replace(settings, qubex_config_path=tmp_path / "settings")
    settings.home.mkdir()
    saved = f"QUBEX_CONFIG_PATH={tmp_path / 'saved'}\n" if "saved" in given else ""
    settings.env_file.write_text(f"DEFAULT_BACKEND=qubex\n{saved}", encoding="utf-8")
    shell = {"QUBEX_CONFIG_PATH": str(tmp_path / "shell")} if "shell" in given else {}

    summary = config_summary(settings, _env(tmp_path, **shell))

    assert f"Qubex config: {tmp_path / expected}\n" in summary


def test_the_report_shows_an_unexpandable_qubex_config_as_saved(tmp_path: Path) -> None:
    options = InitOptions(home="home", backend="qubex")
    _init(tmp_path, options)
    raw = "~qdash-no-such-person/chips"
    (tmp_path / "home" / ".env").write_text(
        f"DEFAULT_BACKEND=qubex\nQUBEX_CONFIG_PATH={raw}\n", encoding="utf-8"
    )
    status, out, err = _init(tmp_path, options)
    assert status == EXIT_OK, err
    assert f"Qubex config: {raw}\n" in out


def test_a_legacy_agent_override_directory_is_not_hidden(tmp_path: Path) -> None:
    """An empty ``agent/`` would win over ``copilot/`` and drop its overrides."""
    override = tmp_path / "home" / "config.d"
    (override / "copilot").mkdir(parents=True)
    status, out, err = _init(tmp_path, InitOptions(home="home"))
    assert status == EXIT_OK, err
    assert not (override / "agent").exists()
    assert f"Agent config: {override / 'copilot'} " in out


def test_running_again_keeps_every_file(tmp_path: Path) -> None:
    options = InitOptions(home="home", backend="qubex")
    _init(tmp_path, options)
    env_file = tmp_path / "home" / ".env"
    qubex = tmp_path / "home" / "config.d" / "plugins" / "qubex.yaml"
    env_file.write_text("ENV=edited\n", encoding="utf-8")
    qubex.write_text("config: {}\n", encoding="utf-8")

    status, out, _err = _init(tmp_path, InitOptions(home="home", backend="qubex", port="9000"))

    assert status == EXIT_OK
    assert env_file.read_text(encoding="utf-8") == "ENV=edited\n"
    assert qubex.read_text(encoding="utf-8") == "config: {}\n"
    assert f"kept        {env_file}" in out
    assert f"exists      {tmp_path / 'home' / 'config.d'}" in out
    assert "--force" in out


def test_force_replaces_the_generated_files(tmp_path: Path) -> None:
    _init(tmp_path, InitOptions(home="home", backend="qubex"))
    env_file = tmp_path / "home" / ".env"
    env_file.write_text("ENV=edited\n", encoding="utf-8")

    status, out, _err = _init(tmp_path, InitOptions(home="home", port="9000", force=True))

    assert status == EXIT_OK
    assert _settings(env_file)["QDASH_PORT"] == "9000"
    assert f"overwritten {env_file}" in out


@pytest.mark.parametrize(
    "port", ["0", "65536", "-1", "http", "5715.0", "", "\u0665\u0667\u0661\u0665"]
)
def test_an_invalid_port_writes_nothing(tmp_path: Path, port: str) -> None:
    status, _out, err = _init(tmp_path, InitOptions(home="home", port=port))
    assert status == EXIT_USAGE
    assert "--port must be a port between 1 and 65535" in err
    assert not (tmp_path / "home").exists()


@pytest.mark.parametrize(
    ("options", "message"),
    [
        (InitOptions(home="xdg-config/qdash"), "QDASH_HOME"),
        (InitOptions(home="home", env_file="xdg-config/qdash/.env"), "--env-file"),
        (InitOptions(home="home", client_url="ftp://host"), "--client-url"),
        (InitOptions(home="home", client_url="http://host:99999"), "--client-url"),
        (InitOptions(home="home", client_url='https://h/"x'), "--client-url"),
        (InitOptions(home="home", backend="bad name"), "--backend"),
        (InitOptions(home="home", env="1st"), "--env"),
        (InitOptions(home="ho$me"), "--home"),
        (InitOptions(home="home", client_url="http://ho st"), "--client-url"),
        (InitOptions(home="home", client_url="http://h ost:80"), "--client-url"),
        (InitOptions(home="home", client_url="http://host:0"), "port 0"),
        (InitOptions(home="home", client_url="https://user:pw@host"), "credentials"),
        (InitOptions(home="home", client_url="http://ho{st}"), "invalid host"),
        (InitOptions(home="home\nENV=x"), "line breaks"),
        (InitOptions(home="home", env_file="a\nb.env"), "line breaks"),
        (
            InitOptions(home="home", env_file="home/config.d/plugins/qubex.yaml", backend="qubex"),
            "override directory",
        ),
        (InitOptions(home="home", env_file="home/config.d/.env"), "override directory"),
        (InitOptions(home="home", env_file="home"), "is the instance home"),
        (InitOptions(home="home", port="9" * 5000), "--port"),
        (InitOptions(home="~qdash-no-such-user-xyz/home"), "--home"),
        (InitOptions(home="home", env_file="~qdash-no-such-user-xyz/.env"), "--env-file"),
    ],
)
def test_unusable_options_write_nothing(tmp_path: Path, options: InitOptions, message: str) -> None:
    status, out, err = _init(tmp_path, options)
    assert status == EXIT_USAGE
    assert message in err
    assert out == ""
    assert not (tmp_path / "home").exists()
    assert not (tmp_path / "xdg-config").exists()


def test_an_env_file_that_is_a_directory_is_refused(tmp_path: Path) -> None:
    (tmp_path / "settings").mkdir()
    status, _out, err = _init(tmp_path, InitOptions(home="home", env_file="settings"))
    assert status == EXIT_USAGE
    assert "is a directory" in err


def test_interactive_mode_asks_for_what_the_options_leave_out(tmp_path: Path) -> None:
    answers = "\n".join([str(tmp_path / "asked"), "qubex", "6000", "https://lab.example.com"])
    status, out, err = _init(tmp_path, InitOptions(interactive=True), answers=answers + "\n")

    assert status == EXIT_OK, err
    assert f"Instance home [{tmp_path / 'xdg-data' / 'qdash'}]:" in out
    assert "Default backend [qubex_emulator]:" in out
    assert "Port browsers open [5714]:" in out
    settings = _settings(tmp_path / "asked" / ".env")
    assert settings["DEFAULT_BACKEND"] == "qubex"
    assert settings["QDASH_PORT"] == "6000"
    assert settings["CLIENT_URL"] == "https://lab.example.com"


def test_empty_answers_take_the_defaults(tmp_path: Path) -> None:
    status, out, _err = _init(
        tmp_path, InitOptions(home="home", interactive=True), answers="\n\n\n"
    )
    assert status == EXIT_OK
    assert "Instance home" not in out, "an option is never asked for"
    assert "CLIENT_URL" not in _settings(tmp_path / "home" / ".env")


def test_a_closed_input_writes_nothing(tmp_path: Path) -> None:
    status, _out, err = _init(tmp_path, InitOptions(interactive=True), answers="")
    assert status == EXIT_USAGE
    assert "nothing was written" in err
    assert not (tmp_path / "xdg-data").exists()


def test_the_command_line_runs_without_asking_off_a_terminal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for name, value in _env(tmp_path).items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    home = tmp_path / "home"

    status = cli.main(["server", "init", "--home", str(home), "--port", "7000"])

    assert status == EXIT_OK
    assert _settings(home / ".env")["QDASH_PORT"] == "7000"
    assert "qdash server start --home" in capsys.readouterr().out


def test_the_command_line_parses_every_option(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[InitOptions] = []

    def record(options: InitOptions) -> int:
        seen.append(options)
        return EXIT_OK

    monkeypatch.setattr("qdash.runtime.init_cli.run_init", record)
    argv = [
        "server", "init", "--home", "h", "--env-file", "e", "--port", "1", "--backend", "b",
        "--env", "x", "--client-url", "http://u", "--force", "-y",
    ]  # fmt: skip
    assert cli.main(argv) == EXIT_OK
    assert seen == [
        InitOptions(
            home="h",
            env_file="e",
            port="1",
            backend="b",
            env="x",
            client_url="http://u",
            force=True,
            interactive=False,
        )
    ]


def test_next_commands_quote_paths_with_spaces(tmp_path: Path) -> None:
    settings = resolve_settings(InitOptions(home="my home"), _env(tmp_path), tmp_path)
    assert next_commands(settings, _env(tmp_path))[1] == (
        f"qdash server start --home '{tmp_path / 'my home'}'"
    )


def test_a_config_d_link_into_the_sdk_config_dir_is_refused(tmp_path: Path) -> None:
    sdk = tmp_path / "xdg-config" / "qdash"
    sdk.mkdir(parents=True)
    (tmp_path / "home").mkdir()
    (tmp_path / "home" / "config.d").symlink_to(sdk)

    status, out, err = _init(tmp_path, InitOptions(home="home"))

    assert status == EXIT_USAGE
    assert "config.d" in err
    assert str(sdk) in err
    assert out == ""
    assert list(sdk.iterdir()) == []


@pytest.mark.parametrize(
    "link",
    [
        "config.d/app",
        "config.d/copilot",
        "config.d/domain",
        "data",
        "data/plugins",
        "data/plugins/qubex",
    ],
)
@pytest.mark.parametrize("force", [False, True])
def test_a_scaffolded_directory_linked_into_the_sdk_config_dir_is_refused(
    tmp_path: Path, link: str, force: bool
) -> None:
    sdk = tmp_path / "xdg-config" / "qdash"
    sdk.mkdir(parents=True)
    path = tmp_path / "home" / link
    path.parent.mkdir(parents=True)
    path.symlink_to(sdk)
    before = sorted((tmp_path / "home").rglob("*"))

    status, out, err = _init(tmp_path, InitOptions(home="home", backend="qubex", force=force))

    assert status == EXIT_USAGE
    assert f"{path} resolves to {sdk}" in err
    assert out == ""
    assert list(sdk.iterdir()) == []
    assert sorted((tmp_path / "home").rglob("*")) == before, "nothing may be created"


def test_the_data_directory_is_only_checked_when_it_is_scaffolded(tmp_path: Path) -> None:
    sdk = tmp_path / "xdg-config" / "qdash"
    sdk.mkdir(parents=True)
    (tmp_path / "home").mkdir()
    (tmp_path / "home" / "data").symlink_to(sdk)
    status, _out, err = _init(tmp_path, InitOptions(home="home", backend="qubex_emulator"))
    assert status == EXIT_OK, err
    assert list(sdk.iterdir()) == []


def test_an_unexpandable_default_home_is_a_usage_error(tmp_path: Path) -> None:
    status, _out, err = _init(tmp_path, InitOptions(), QDASH_HOME="~qdash-no-such-user-xyz/q")
    assert status == EXIT_USAGE
    assert "pass --home" in err
    assert "Traceback" not in err


@pytest.mark.parametrize("force", [False, True])
def test_a_stale_temporary_file_is_never_touched(tmp_path: Path, force: bool) -> None:
    """A predictable name beside the file could be a link an attacker placed there."""
    home = tmp_path / "home"
    home.mkdir()
    victim = tmp_path / "victim"
    victim.write_text("keep me\n", encoding="utf-8")
    stale = home / "..env.tmp"
    stale.symlink_to(victim)

    status, _out, err = _init(tmp_path, InitOptions(home="home", force=force))

    assert status == EXIT_OK, err
    assert stale.is_symlink()
    assert victim.read_text(encoding="utf-8") == "keep me\n"
    assert _settings(home / ".env")["QDASH_PORT"] == "5714"
    leftovers = sorted(path.name for path in home.iterdir() if path.name.endswith(".tmp"))
    assert leftovers == ["..env.tmp"]


def test_an_existing_file_or_link_is_never_followed_without_force(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    victim = tmp_path / "victim"
    victim.write_text("keep me\n", encoding="utf-8")
    (home / ".env").symlink_to(victim)
    dangling = home / "config.d" / "plugins" / "qubex.yaml"
    dangling.parent.mkdir(parents=True)
    dangling.symlink_to(tmp_path / "nowhere.yaml")

    status, out, _err = _init(tmp_path, InitOptions(home="home", backend="qubex"))

    assert status == EXIT_OK
    assert victim.read_text(encoding="utf-8") == "keep me\n"
    assert not (tmp_path / "nowhere.yaml").exists()
    assert f"kept        {home / '.env'}" in out
    assert f"kept        {dangling}" in out


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_force_replaces_a_link_with_a_private_file(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    victim = tmp_path / "victim"
    victim.write_text("keep me\n", encoding="utf-8")
    (home / ".env").symlink_to(victim)

    status, out, _err = _init(tmp_path, InitOptions(home="home", force=True))

    assert status == EXIT_OK
    assert victim.read_text(encoding="utf-8") == "keep me\n"
    assert not (home / ".env").is_symlink()
    assert stat.S_IMODE((home / ".env").stat().st_mode) == 0o600
    assert f"overwritten {home / '.env'}" in out
    assert [path.name for path in home.iterdir() if path.name.endswith(".tmp")] == []


def test_a_failed_write_leaves_no_partial_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(_descriptor: int, _data: object) -> int:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("qdash.runtime.init_cli.os.write", fail)
    for force in (False, True):
        status, _out, err = _init(tmp_path, InitOptions(home="home", force=force))
        assert status == 1
        assert "No space left on device" in err
        assert sorted(path.name for path in (tmp_path / "home").iterdir()) == ["config.d"]


def _linked_env_file(tmp_path: Path, *, dangling: bool) -> tuple[Path, Path]:
    """An explicit ``--env-file`` that is a link, and the link's target."""
    target = tmp_path / "elsewhere" / "target.env"
    target.parent.mkdir()
    if not dangling:
        target.write_text("keep me\n", encoding="utf-8")
    link = tmp_path / "settings" / "lab.env"
    link.parent.mkdir()
    link.symlink_to(target)
    return link, target


@pytest.mark.parametrize("dangling", [False, True])
def test_an_explicit_env_file_link_is_kept_without_force(tmp_path: Path, dangling: bool) -> None:
    link, target = _linked_env_file(tmp_path, dangling=dangling)

    status, out, err = _init(tmp_path, InitOptions(home="home", env_file="settings/lab.env"))

    assert status == EXIT_OK, err
    assert link.is_symlink()
    assert link.readlink() == target
    if dangling:
        assert not target.exists(), "the link's target must never be created"
    else:
        assert target.read_text(encoding="utf-8") == "keep me\n"
    assert f"kept        {link}" in out
    assert f"--env-file {link}" in out, "the commands name the link as given"


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
@pytest.mark.parametrize("dangling", [False, True])
def test_force_replaces_an_explicit_env_file_link_itself(tmp_path: Path, dangling: bool) -> None:
    link, target = _linked_env_file(tmp_path, dangling=dangling)

    status, out, err = _init(
        tmp_path, InitOptions(home="home", env_file="settings/lab.env", force=True)
    )

    assert status == EXIT_OK, err
    assert not link.is_symlink()
    assert stat.S_IMODE(link.stat().st_mode) == 0o600
    assert _settings(link)["QDASH_PORT"] == "5714"
    if dangling:
        assert not target.exists(), "the link's target must never be created"
    else:
        assert target.read_text(encoding="utf-8") == "keep me\n"
    assert f"overwritten {link}" in out


def test_a_linked_env_file_directory_is_still_checked(tmp_path: Path) -> None:
    """Resolving the parent keeps the SDK and override checks from being bypassed by a link."""
    sdk = tmp_path / "xdg-config" / "qdash"
    sdk.mkdir(parents=True)
    (tmp_path / "into-sdk").symlink_to(sdk)
    (tmp_path / "home" / "config.d").mkdir(parents=True)
    (tmp_path / "into-override").symlink_to(tmp_path / "home" / "config.d")

    status, _out, err = _init(tmp_path, InitOptions(home="home", env_file="into-sdk/q.env"))
    assert status == EXIT_USAGE
    assert str(sdk) in err

    status, _out, err = _init(tmp_path, InitOptions(home="home", env_file="into-override/q.env"))
    assert status == EXIT_USAGE
    assert "override directory" in err
    assert list(sdk.iterdir()) == []


@pytest.mark.parametrize("env_file", [".", "..", "settings/.."])
def test_an_env_file_that_names_a_directory_is_refused(tmp_path: Path, env_file: str) -> None:
    status, _out, err = _init(tmp_path, InitOptions(home="home", env_file=env_file))
    assert status == EXIT_USAGE
    assert "--env-file" in err


def test_an_explicit_home_ignores_an_unusable_inherited_one(tmp_path: Path) -> None:
    status, _out, err = _init(
        tmp_path, InitOptions(home="home"), QDASH_HOME="~qdash-no-such-user-xyz/q"
    )
    assert status == EXIT_OK, err
    assert (tmp_path / "home" / ".env").is_file()


def test_named_instance_commands_use_the_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for name, value in _env(tmp_path).items():
        monkeypatch.setenv(name, value)
    assert cli.main(["server", "init", "--name", "bench", "--port", "5800", "-y"]) == EXIT_OK
    out = capsys.readouterr().out
    assert "  qdash server config validate --name bench\n" in out
    assert "  qdash server start --name bench\n" in out
    assert "--home" not in out
    home = tmp_path / "xdg-data/qdash/instances/bench"
    assert "#   qdash server start --name bench\n" in (home / ".env").read_text(encoding="utf-8")


def test_a_name_for_another_home_is_not_printed(tmp_path: Path) -> None:
    settings = resolve_settings(
        InitOptions(home=str(tmp_path / "other"), instance_name="bench"), _env(tmp_path), tmp_path
    )
    assert next_commands(settings, _env(tmp_path))[1] == (
        f"qdash server start --home {tmp_path / 'other'}"
    )
