"""Persistent lab setup never needs a running service or an instrument."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from typing import TYPE_CHECKING
from unittest.mock import Mock

import pytest

from qdash.cli import lab
from qdash.cli import main as cli
from qdash.runtime import named_instances
from qdash.runtime.env_file import load_env_file
from qdash.runtime.instance import InstanceLayout, instance_lock
from qdash.runtime.lab_setup import install_locked as real_install_locked

if TYPE_CHECKING:
    from pathlib import Path

    from qdash.common.plugins.catalog import PluginRecord


@pytest.fixture(autouse=True)
def clean_lab(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    monkeypatch.setattr(named_instances, "port_in_use", lambda _: False)
    monkeypatch.setattr(named_instances, "port_reserved", lambda _: False)
    for name in ("DEFAULT_BACKEND", "QUBEX_CONFIG_PATH", "CONFIG_PATH", "QDASH_LAB_MODE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(sys, "stdin", io.StringIO())
    monkeypatch.setattr(lab.lab_setup, "install_locked", _install)
    monkeypatch.setattr(lab.lab_setup.shutil, "which", lambda _: "/tools/uv")
    monkeypatch.setattr(lab.lab_setup, "choose_backend", lambda choices: next(iter(choices)))


def _server(name: str) -> Path:
    """Create a server instance."""
    assert cli.main(["server", "init", "--name", name, "--backend", "qubex_emulator", "-y"]) == 0
    return named_instances.named_home(name)


def _install(home: Path, record: PluginRecord) -> Path:
    """Stand in for the installer: record a finished environment, which marks a Lab instance."""
    layout = InstanceLayout(home)
    layout.venv_python.parent.mkdir(parents=True, exist_ok=True)
    layout.venv_python.touch()
    layout.venv_metadata_file.write_text(json.dumps({"state": "ready", "backend": record.id}))
    return layout.venv_python


def _lab(name: str) -> Path:
    """Create a Lab instance."""
    home = _server(name)
    _install(home, lab.lab_setup.backends()["qubex_emulator"])
    return home


def _files(home: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(home)): path.read_bytes() for path in home.rglob("*") if path.is_file()
    }


def _terminal(monkeypatch: pytest.MonkeyPatch, answers: str) -> None:
    stdin = io.StringIO(answers)
    monkeypatch.setattr(stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys, "stdin", stdin)


def test_first_run_and_restart(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = tmp_path / "chip configs"
    config.mkdir()
    home = tmp_path / "lab"

    start = Mock(return_value=0)
    monkeypatch.setattr(lab.os, "execve", start)
    _terminal(monkeypatch, f"{config}\n5814\ny\n")
    args = ["--home", str(home)]
    assert lab.main([*args, "--init-only"]) == 0
    start.assert_not_called()
    saved = home / ".env"
    original = saved.read_bytes()
    assert saved.stat().st_mode & 0o777 == 0o600
    env: dict[str, str] = {}
    load_env_file(str(saved), env)
    assert env["QUBEX_CONFIG_PATH"] == str(config.resolve())
    assert env["DEFAULT_BACKEND"] == "qubex"
    assert env["QDASH_PORT"] == "5814"
    assert (home / "config.d/plugins/qubex.yaml").is_file()
    assert lab.main([*args, "--no-worker", "--no-ui"]) == 0
    python, command, child_env = start.call_args.args
    assert command == [
        str(python),
        "-m",
        "qdash.cli",
        "server",
        "start",
        "--dev",
        "--home",
        str(home.resolve()),
        "--no-worker",
        "--no-ui",
    ]
    assert child_env["QDASH_LAB_MODE"] == "1"
    assert saved.read_bytes() == original


@pytest.mark.parametrize("answer", ["n\n", "no\n", ""])
def test_cancel_keeps_home_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answer: str
) -> None:
    _terminal(monkeypatch, f"{tmp_path}\n\n{answer}")
    home = tmp_path / "lab"
    assert lab.main(["--home", str(home)]) == 1
    assert not home.exists()


def test_unattended_setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "lab"
    args = ["--home", str(home), "--non-interactive", "--init-only"]
    assert lab.main(args) == 1
    assert lab.main([*args, "--qubex-config", str(tmp_path / "missing")]) == 1
    assert not home.exists()
    assert lab.main([*args, "--qubex-config", str(tmp_path)]) == 0
    original = (home / ".env").read_bytes()
    assert lab.main([*args, "--qubex-config", str(home)]) == 1
    monkeypatch.setenv("DEFAULT_BACKEND", "qubex_emulator")
    assert lab.main(args) == 1
    assert (home / ".env").read_bytes() == original


def test_emulator_home_is_never_repurposed(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("DEFAULT_BACKEND=qubex_emulator\n")
    assert lab.main(["--home", str(tmp_path), "--backend", "qubex", "--init-only", "-y"]) == 1
    assert env_file.read_text() == "DEFAULT_BACKEND=qubex_emulator\n"


def test_selected_backend_installed_and_reused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install = Mock(side_effect=_install)
    select = Mock(return_value="tergite_emulator")
    monkeypatch.setattr(lab.lab_setup, "install_locked", install)
    monkeypatch.setattr(lab.lab_setup, "choose_backend", select)
    _terminal(monkeypatch, "\ny\n")
    args = ["--home", str(tmp_path), "--init-only"]
    assert lab.main(args) == 0
    assert lab.main(args) == 0
    select.assert_called_once()
    assert "slack" not in select.call_args.args[0]
    assert install.call_count == 2
    assert install.call_args.args[1].id == "tergite_emulator"
    assert 'DEFAULT_BACKEND="tergite_emulator"' in (tmp_path / ".env").read_text()
    assert not (tmp_path / "config.d/plugins/qubex.yaml").exists()


def test_backend_by_name(tmp_path: Path) -> None:
    args = ["--home", str(tmp_path), "--init-only", "--backend"]
    assert lab.main([*args, "slack"]) == 1
    assert lab.main([*args, "qibocal-emulator"]) == 0
    assert lab.main([*args, "qibocal_emulator"]) == 0
    assert lab.main([*args, "qubex"]) == 1


def test_enter_defaults_create_lab_tree_only_after_confirmation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "checkout"
    monkeypatch.setattr(lab.lab_setup, "ROOT", root)
    monkeypatch.setattr(lab.lab_setup, "backends", lambda: {"qubex": Mock(id="qubex")})
    home = tmp_path / "lab"
    args = ["--home", str(home), "--init-only"]
    _terminal(monkeypatch, "\n\nn\n")
    assert lab.main(args) == 1
    assert not home.exists()
    _terminal(monkeypatch, "\n\n\n")
    assert lab.main(args) == 0
    tree = home / "data/plugins/qubex"
    assert tree.is_dir()
    env: dict[str, str] = {}
    load_env_file(str(home / ".env"), env)
    assert env["QUBEX_CONFIG_PATH"] == str(tree.resolve())
    assert env["QDASH_PORT"] == "5714"
    assert env["DEFAULT_BACKEND"] == "qubex"


def test_config_suggestion_priority(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "checkout"
    monkeypatch.setattr(lab.lab_setup, "ROOT", root)
    home = tmp_path / "lab"
    tree = root / "data/plugins/qubex"
    tree.mkdir(parents=True)
    assert lab._suggest_config(home) == home / "data/plugins/qubex"
    (tree / "chip").mkdir()
    assert lab._suggest_config(home) == tree.resolve()
    sibling = tmp_path / "qubex-config"
    (sibling / "chip").mkdir(parents=True)
    assert lab._suggest_config(home) == sibling.resolve()
    checkout = root / "config/qubex-config"
    checkout.mkdir(parents=True)
    (checkout / ".git").mkdir()
    assert lab._suggest_config(home) == sibling.resolve()
    (checkout / "chip").mkdir()
    assert lab._suggest_config(home) == checkout.resolve()
    local = home / "data/plugins/qubex"
    local.mkdir(parents=True)
    assert lab._suggest_config(home) == local
    monkeypatch.setenv("QUBEX_CONFIG_PATH", str(tree))
    assert lab._suggest_config(home) == tree.resolve()


@pytest.mark.parametrize("backend", ["qubex", "qubex_emulator"])
def test_setup_summary_shows_the_config_locations_before_confirming(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    backend: str,
) -> None:
    home, chips = tmp_path / "lab", tmp_path / "chips"
    chips.mkdir()
    qubex = backend == "qubex"
    _terminal(monkeypatch, (f"{chips}\n" if qubex else "") + "5814\nn\n")
    assert lab.main(["--home", str(home), "--backend", backend, "--init-only"]) == 1
    assert not home.exists()
    summary = capsys.readouterr().out.split("Install and save settings?")[0]
    assert f"Settings:     {home}/.env\n" in summary
    assert f"App config:   {home}/config.d/app\n" in summary
    assert f"Topologies:   {home}/config.d/domain/topologies\n" in summary
    assert f"Agent config: {home}/config.d/agent (API keys in .env)\n" in summary
    assert (f"Qubex config: {chips}\n" in summary) is qubex


@pytest.mark.parametrize(
    ("link", "existing_tree", "interactive"),
    [
        ("data", False, True),
        ("data", True, True),
        ("data", True, False),
        ("data/plugins/qubex", False, True),
        ("data/plugins/qubex", False, False),
    ],
)
def test_a_qubex_tree_linked_into_the_sdk_config_dir_is_refused(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    link: str,
    existing_tree: bool,
    interactive: bool,
) -> None:
    monkeypatch.setattr(lab.lab_setup, "ROOT", tmp_path / "checkout")
    monkeypatch.setattr(lab.lab_setup, "backends", lambda: {"qubex": Mock()})
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    sdk, home = tmp_path / "xdg-config/qdash", tmp_path / "lab"
    sdk.mkdir(parents=True)
    if existing_tree:
        (sdk / "plugins/qubex").mkdir(parents=True)
    (home / link).parent.mkdir(parents=True)
    (home / link).symlink_to(sdk)
    before = sorted(tmp_path.rglob("*"))
    args = ["--home", str(home), "--init-only"]
    if interactive:
        _terminal(monkeypatch, "\n\n\n")
    else:
        args += ["-y", "--qubex-config", str(home / "data/plugins/qubex")]
    assert lab.main(args) == 1
    output = capsys.readouterr()
    assert f"inside {sdk}" in output.err
    assert "Install and save settings" not in output.out
    assert sorted(tmp_path.rglob("*")) == before, "nothing may be created"


@pytest.mark.parametrize("name", ["QUBEX_CONFIG_PATH", "CONFIG_PATH"])
@pytest.mark.parametrize("saved", [False, True])
def test_shell_config_tree_must_match_the_displayed_one(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    name: str,
    saved: bool,
) -> None:
    home = tmp_path / "lab"
    tree = tmp_path / "chips" if saved else home / "data/plugins/qubex"
    other = tmp_path / "other"
    tree.mkdir(parents=True)
    other.mkdir()
    home.mkdir(exist_ok=True)
    settings = "DEFAULT_BACKEND=qubex\n" + (f"QUBEX_CONFIG_PATH={tree}\n" if saved else "")
    (home / ".env").write_text(settings)
    args = ["--home", str(home), "--init-only", "-y"]
    monkeypatch.setenv(name, str(other))
    assert lab.main(args) == 1
    assert f"Unset {name} in the shell" in capsys.readouterr().err
    monkeypatch.setenv(name, str(tree))
    assert lab.main(args) == 0
    assert f"Qubex hardware   {tree}\n" in capsys.readouterr().out


def test_saved_legacy_config_path_is_displayed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tree = tmp_path / "chips"
    tree.mkdir()
    (tmp_path / ".env").write_text(f"DEFAULT_BACKEND=qubex\nCONFIG_PATH={tree}\n")
    assert lab.main(["--home", str(tmp_path), "--init-only", "-y"]) == 0
    assert f"Qubex hardware   {tree}\n" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("setting", "shell"),
    [
        ("CONFIG_PATH={chips}", ("CONFIG_PATH", "")),
        ("CHIPS={chips}\nQUBEX_CONFIG_PATH=${{CHIPS}}", ("CHIPS", "{other}")),
    ],
    ids=["blank-hides-saved", "interpolated"],
)
def test_shell_must_not_change_the_saved_config_tree(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    setting: str,
    shell: tuple[str, str],
) -> None:
    chips, other = tmp_path / "chips", tmp_path / "other"
    chips.mkdir()
    other.mkdir()
    monkeypatch.delenv("CHIPS", raising=False)
    (tmp_path / ".env").write_text(f"DEFAULT_BACKEND=qubex\n{setting.format(chips=chips)}\n")
    args = ["--home", str(tmp_path), "--init-only", "-y"]
    assert lab.main(args) == 0
    assert f"Qubex hardware   {chips}\n" in capsys.readouterr().out
    monkeypatch.setenv(shell[0], shell[1].format(other=other))
    assert lab.main(args) == 1
    output = capsys.readouterr()
    assert "The shell changes the Qubex configuration" in output.err
    assert "Qubex hardware" not in output.out


def test_named_instances_shared_with_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("QDASH_HOME", str(tmp_path / "unrelated"))
    assert cli.main(["server", "init", "--name", "first", "--backend", "qubex_emulator", "-y"]) == 0
    home = tmp_path / "xdg/qdash/instances/first"
    saved = (home / ".env").read_text()
    assert lab.main(["--name", "first", "--init-only", "-y"]) == 0
    assert (home / ".env").read_text() == saved
    assert not (tmp_path / "unrelated").exists()
    monkeypatch.setattr(named_instances, "port_in_use", lambda port: port == 5715)
    assert lab.main(["--name", "second", "--backend", "qubex-emulator", "--init-only"]) == 0
    assert named_instances.saved_instances()["second"].port == 5716
    capsys.readouterr()
    assert cli.main(["server", "list", "--all"]) == 0
    listing = capsys.readouterr().out
    assert "first" in listing and "second" in listing and "5716" in listing
    with pytest.raises(SystemExit, match="2"):
        lab.main(["--list"])
    for action in ("status", "stop"):
        handler = Mock(return_value=0)
        monkeypatch.setattr(f"qdash.runtime.local.runner.server_{action}", handler)
        assert cli.main(["server", action, "--name", "second"]) == 0
        assert handler.call_args.args[0] == home.parent / "second"


def test_new_and_existing_picker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lab.lab_setup, "choose_backend", lambda _: "qubex_emulator")
    _terminal(monkeypatch, "\n\n\n")
    assert lab.main(["--init-only"]) == 0
    home = tmp_path / "xdg/qdash/instances/lab"
    assert (home / ".env").is_file()
    choose = Mock(side_effect=["", "lab"])
    monkeypatch.setattr(lab.lab_setup, "choose", choose)
    _terminal(monkeypatch, "\n\n\n")
    assert lab.main(["--init-only"]) == 0
    assert list(named_instances.saved_instances()) == ["lab", "lab-2"]
    assert lab.main(["--init-only"]) == 0
    assert "lab-2" in choose.call_args.args[1]


def test_only_the_instances_directory_holds_named_instances(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    old = tmp_path / ".qdash/lab"
    old.mkdir(parents=True)
    (old / ".env").write_text("DEFAULT_BACKEND=qubex_emulator\n")
    assert named_instances.named_home("lab") == tmp_path / "xdg/qdash/instances/lab"
    assert cli.main(["server", "list"]) == 0
    assert "No named instances" in capsys.readouterr().out


def test_named_launch_selects_the_instance_by_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    start = Mock(return_value=0)
    monkeypatch.setattr(lab.os, "execve", start)
    assert lab.main(["--name", "sim", "--backend", "qubex_emulator", "-y"]) == 0
    _, command, env = start.call_args.args
    assert command[-3:] == ["--dev", "--name", "sim"]
    home = tmp_path / "xdg/qdash/instances/sim"
    assert env["VIRTUAL_ENV"] == str(home / "venv")
    assert "#   qdash server start --name sim\n" in (home / ".env").read_text()


def test_invalid_name_and_conflicts(tmp_path: Path) -> None:
    assert cli.main(["server", "init", "--name", "../escape", "-y"]) == 2
    assert lab.main(["--name", "../escape", "--init-only"]) == 1
    with pytest.raises(SystemExit, match="2"):
        cli.main(["server", "start", "--name", "test", "--home", str(tmp_path)])
    assert not named_instances.instances_dir().exists()


def test_unreadable_lock_keeps_instance_visible(monkeypatch: pytest.MonkeyPatch) -> None:
    assert cli.main(["server", "init", "--name", "review", "-y"]) == 0
    monkeypatch.setattr(named_instances, "lock_is_held", Mock(side_effect=PermissionError))
    assert named_instances.saved_instances()["review"].state == "unknown"


@pytest.mark.parametrize(
    "error", [subprocess.CalledProcessError(1, "uv"), KeyboardInterrupt()], ids=["failed", "ctrl-c"]
)
def test_interrupted_first_install_resumes_without_asking_again(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    error: BaseException,
) -> None:
    config = tmp_path / "chips"
    config.mkdir()
    select_backend = Mock(return_value="qubex")
    monkeypatch.setattr(lab.lab_setup, "choose_backend", select_backend)
    monkeypatch.setattr(lab.lab_setup, "install_locked", real_install_locked)
    monkeypatch.setattr(lab.lab_setup.shutil, "which", lambda _: "/tools/uv")
    monkeypatch.setattr(lab.lab_setup.subprocess, "run", Mock(side_effect=error))
    _terminal(monkeypatch, f"\n{config}\n5814\ny\n")
    assert lab.main(["--init-only"]) == 1

    home = tmp_path / "xdg/qdash/instances/lab"
    layout = InstanceLayout(home)
    settings = (home / ".env").read_bytes()
    saved = named_instances.saved_instances()
    assert saved == {"lab": named_instances.NamedInstance(home, "qubex", 5814, "incomplete", "lab")}
    capsys.readouterr()
    assert cli.main(["server", "list", "--all"]) == 0
    assert "incomplete" in capsys.readouterr().out

    def create_python(*_: object, **__: object) -> None:
        layout.venv_python.parent.mkdir(parents=True, exist_ok=True)
        layout.venv_python.touch()

    monkeypatch.setattr(lab.lab_setup.subprocess, "run", Mock(side_effect=create_python))
    choose = Mock(return_value="lab")
    monkeypatch.setattr(lab.lab_setup, "choose", choose)
    # Any further prompt reads the end of the input and cancels.
    _terminal(monkeypatch, "")
    assert lab.main(["--init-only"]) == 0
    assert "incomplete" in choose.call_args.args[1]["lab"]
    select_backend.assert_called_once()
    assert (home / ".env").read_bytes() == settings
    assert f"Qubex hardware   {config}\n" in capsys.readouterr().out
    assert named_instances.saved_instances()["lab"].state == "stopped"


@pytest.mark.parametrize(
    ("metadata", "backend"),
    [
        (json.dumps({"state": "installing", "backend": "tergite_emulator"}), "tergite_emulator"),
        ("[", "default"),
    ],
    ids=["installing", "corrupt"],
)
def test_environment_without_settings_is_listed_as_incomplete(metadata: str, backend: str) -> None:
    home = named_instances.named_home("lab")
    layout = InstanceLayout(home)
    layout.venv_dir.mkdir(parents=True)
    layout.venv_metadata_file.write_text(metadata)
    expected = named_instances.NamedInstance(home, backend, None, "incomplete", "lab")
    assert named_instances.saved_instances() == {"lab": expected}
    with instance_lock(layout):
        assert named_instances.saved_instances()["lab"].state == "active"


@pytest.mark.parametrize("leftover", ["", "run", "run/server.lock"])
@pytest.mark.parametrize("answer", ["", "lab"], ids=["default", "typed"])
def test_leftover_without_settings_keeps_its_name(
    monkeypatch: pytest.MonkeyPatch, leftover: str, answer: str
) -> None:
    home = named_instances.named_home("lab")
    (home / leftover).parent.mkdir(parents=True, exist_ok=True)
    if leftover.endswith(".lock"):
        (home / leftover).touch()
    else:
        (home / leftover).mkdir(exist_ok=True)
    monkeypatch.setattr(lab.lab_setup, "choose_backend", lambda _: "qubex_emulator")
    _terminal(monkeypatch, f"{answer}\n\n\n")
    assert lab.main(["--init-only"]) == 0
    assert list(named_instances.saved_instances()) == ["lab"]


@pytest.mark.parametrize("content", ["notes.txt", "run/server.json"])
def test_home_with_other_files_keeps_its_name_taken(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], content: str
) -> None:
    path = named_instances.named_home("lab") / content
    path.parent.mkdir(parents=True)
    path.touch()
    _terminal(monkeypatch, "lab\n")
    assert lab.main(["--init-only"]) == 1
    output = capsys.readouterr()
    assert "[lab-2]" in output.out
    assert "already exists" in output.err


def test_leftover_locked_by_another_process_is_not_reused(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _terminal(monkeypatch, "lab\n")
    with instance_lock(InstanceLayout(named_instances.named_home("lab"))):
        assert lab.main(["--init-only"]) == 1
    assert "[lab-2]" in capsys.readouterr().out


def test_environment_of_the_user_is_refused_before_saving_settings(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "venv").mkdir()
    args = ["--home", str(tmp_path), "--backend", "qubex_emulator", "--init-only"]
    assert lab.main(args) == 1
    assert "not created by mise run lab" in capsys.readouterr().err
    assert [path.name for path in tmp_path.iterdir()] == ["venv"]


def test_locked_instance_receives_no_settings(capsys: pytest.CaptureFixture[str]) -> None:
    home = named_instances.named_home("lab")
    args = ["--name", "lab", "--backend", "qubex_emulator", "--port", "5814", "--init-only", "-y"]
    with instance_lock(InstanceLayout(home)):
        assert lab.main(args) == 1
    assert "is running, or its Python environment" in capsys.readouterr().err
    assert not (home / ".env").exists()
    assert not (home / "config.d").exists()
    assert lab.main(args) == 0
    assert named_instances.saved_instances()["lab"].port == 5814


@pytest.mark.parametrize("interactive", [True, False], ids=["picker", "non-interactive"])
@pytest.mark.parametrize("override", [None, "qubex_emulator"], ids=["recorded", "override"])
def test_environment_without_settings_resumes_its_backend(
    monkeypatch: pytest.MonkeyPatch, interactive: bool, override: str | None
) -> None:
    layout = InstanceLayout(named_instances.named_home("lab"))
    layout.venv_dir.mkdir(parents=True)
    layout.venv_metadata_file.write_text(
        json.dumps({"state": "installing", "backend": "tergite_emulator"})
    )
    install = Mock(return_value=layout.venv_python)
    select_backend = Mock()
    monkeypatch.setattr(lab.lab_setup, "install_locked", install)
    monkeypatch.setattr(lab.lab_setup, "choose_backend", select_backend)
    monkeypatch.setattr(lab.lab_setup, "choose", Mock(return_value="lab"))
    args = ["--init-only", *(["--backend", override] if override is not None else [])]
    if interactive:
        _terminal(monkeypatch, "5814\ny\n")
    else:
        args += ["--name", "lab", "--port", "5814", "-y"]
    assert lab.main(args) == 0
    select_backend.assert_not_called()
    backend = override or "tergite_emulator"
    assert install.call_args.args[1].id == backend
    saved = named_instances.saved_instances()["lab"]
    assert (saved.backend, saved.port) == (backend, 5814)


def test_unknown_recorded_backend_is_asked_again(monkeypatch: pytest.MonkeyPatch) -> None:
    layout = InstanceLayout(named_instances.named_home("lab"))
    layout.venv_dir.mkdir(parents=True)
    layout.venv_metadata_file.write_text(json.dumps({"backend": "removed"}))
    monkeypatch.setattr(lab.lab_setup, "choose_backend", lambda _: "qubex_emulator")
    _terminal(monkeypatch, "\ny\n")
    assert lab.main(["--name", "lab", "--init-only"]) == 0
    assert named_instances.saved_instances()["lab"].backend == "qubex_emulator"


@pytest.mark.parametrize("kind", ["directory", "dangling-lock", "dangling-run"])
def test_malformed_lock_path_keeps_its_name_taken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    layout = InstanceLayout(named_instances.named_home("lab"))
    layout.home.mkdir(parents=True)
    if kind == "dangling-run":
        layout.run_dir.symlink_to(tmp_path / "missing")
    else:
        layout.run_dir.mkdir()
        if kind == "directory":
            layout.lock_file.mkdir()
        else:
            layout.lock_file.symlink_to(tmp_path / "missing")
    monkeypatch.setattr(lab.lab_setup, "choose_backend", lambda _: "qubex_emulator")
    _terminal(monkeypatch, "\n\n\n")
    assert lab.main(["--init-only"]) == 0
    assert list(named_instances.saved_instances()) == ["lab-2"]


def test_server_list_hides_lab_instances(capsys: pytest.CaptureFixture[str]) -> None:
    prod, first = _server("prod"), _lab("lab")
    capsys.readouterr()
    assert cli.main(["server", "list"]) == 0
    server, hint = capsys.readouterr().out.splitlines()
    assert server.split() == ["prod", "qubex_emulator", "port", "5714", "stopped", str(prod)]
    assert hint == "1 lab instance hidden; run 'qdash server list --all' to show all."

    _lab("lab-2")
    capsys.readouterr()
    assert cli.main(["server", "list"]) == 0
    assert "\n2 lab instances hidden;" in capsys.readouterr().out

    assert cli.main(["server", "list", "--all"]) == 0
    output = capsys.readouterr().out
    assert "hidden" not in output
    rows = output.splitlines()
    assert [row.split()[0] for row in rows] == ["lab", "lab-2", "prod"]
    assert [row.split()[5] for row in rows] == ["lab", "lab", "server"]
    assert rows[0].endswith(str(first))
    assert len({row.index(str(first.parent)) for row in rows}) == 1


@pytest.mark.parametrize(("count", "noun"), [(1, "instance"), (2, "instances")])
def test_server_list_with_only_lab_instances(
    capsys: pytest.CaptureFixture[str], count: int, noun: str
) -> None:
    for number in range(count):
        _lab(f"lab-{number}")
    capsys.readouterr()
    assert cli.main(["server", "list"]) == 0
    assert capsys.readouterr().out == (
        f"No server instances. {count} lab {noun} hidden; "
        "run 'qdash server list --all' to show all.\n"
    )


@pytest.mark.parametrize("flags", [[], ["--all"]])
def test_server_list_without_instances(
    capsys: pytest.CaptureFixture[str], flags: list[str]
) -> None:
    assert cli.main(["server", "list", *flags]) == 0
    assert capsys.readouterr().out == (
        "No named instances. Use qdash server init --name NAME or mise run lab.\n"
    )


def test_unreadable_environment_is_listed_as_server(monkeypatch: pytest.MonkeyPatch) -> None:
    home = _lab("lab")
    metadata = InstanceLayout(home).venv_metadata_file
    is_file = type(home).is_file

    def refuse_metadata(path: Path) -> bool:
        if path == metadata:
            raise PermissionError
        return is_file(path)

    monkeypatch.setattr(type(home), "is_file", refuse_metadata)
    saved = named_instances.saved_instances()["lab"]
    assert (saved.kind, saved.state) == ("server", "unknown")


def test_picker_lists_only_lab_instances(monkeypatch: pytest.MonkeyPatch) -> None:
    _server("prod")
    _lab("dev")
    choose = Mock(return_value="dev")
    monkeypatch.setattr(lab.lab_setup, "choose", choose)
    _terminal(monkeypatch, "")
    assert lab.main(["--init-only"]) == 0
    assert list(choose.call_args.args[1]) == ["dev", ""]
    assert list(named_instances.saved_instances(kind="lab")) == ["dev"]
    assert list(named_instances.saved_instances(kind="server")) == ["prod"]


def test_new_lab_avoids_the_names_and_ports_of_hidden_servers(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    server = _server("lab")
    before = _files(server)
    choose = Mock()
    monkeypatch.setattr(lab.lab_setup, "choose", choose)
    monkeypatch.setattr(lab.lab_setup, "choose_backend", lambda _: "qubex_emulator")
    _terminal(monkeypatch, "lab\n")
    assert lab.main(["--init-only"]) == 1
    assert "already exists" in capsys.readouterr().err
    _terminal(monkeypatch, "\n\n\n")
    assert lab.main(["--init-only"]) == 0
    choose.assert_not_called()
    assert named_instances.saved_instances()["lab-2"].port == 5715
    assert _files(server) == before


@pytest.mark.parametrize("answer", ["\n", "n\n", "sure\n", ""])
@pytest.mark.parametrize("by_name", [True, False], ids=["name", "home"])
def test_server_instance_is_not_opened_by_default(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    answer: str,
    by_name: bool,
) -> None:
    home = _server("prod")
    before = _files(home)
    install = Mock()
    monkeypatch.setattr(lab.lab_setup, "install_locked", install)
    capsys.readouterr()
    _terminal(monkeypatch, answer)
    selector = ["--name", "prod"] if by_name else ["--home", str(home)]
    assert lab.main(selector) == 1
    output = capsys.readouterr()
    assert output.out.count("[y/N]") == 1
    assert "is a qdash server instance" in output.err
    assert str(home / "venv") in output.err
    assert "QDASH_LAB_MODE=1" in output.err
    assert f"qdash server start {' '.join(selector)}\n" in output.err
    assert "Lab setup cancelled" in output.err
    install.assert_not_called()
    assert _files(home) == before


@pytest.mark.parametrize("answer", ["y\n", "YES\n", None], ids=["y", "yes", "non-interactive"])
def test_server_instance_opens_when_accepted(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], answer: str | None
) -> None:
    _server("prod")
    start = Mock(return_value=0)
    monkeypatch.setattr(lab.os, "execve", start)
    capsys.readouterr()
    _terminal(monkeypatch, answer or "")
    assert lab.main(["--name", "prod", *(["-y"] if answer is None else [])]) == 0
    start.assert_called_once()
    output = capsys.readouterr()
    assert "is a qdash server instance" in output.err
    assert output.out.count("[y/N]") == (0 if answer is None else 1)


@pytest.mark.parametrize(("answer", "code"), [("\n", 1), ("y\n", 0)])
def test_server_data_without_settings_is_confirmed_once(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], answer: str, code: int
) -> None:
    home = named_instances.named_home("prod")
    (home / "data").mkdir(parents=True)
    monkeypatch.setattr(lab.lab_setup, "choose_backend", lambda _: "qubex_emulator")
    _terminal(monkeypatch, f"\n{answer}")
    assert lab.main(["--name", "prod", "--init-only"]) == code
    output = capsys.readouterr()
    assert "is a qdash server instance" in output.err
    assert "[Y/n]" not in output.out
    assert output.out.count("[y/N]") == 1
    assert (home / ".env").exists() == (code == 0)


def test_lab_instance_reopens_without_a_warning(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _lab("lab")
    capsys.readouterr()
    _terminal(monkeypatch, "")
    assert lab.main(["--name", "lab", "--init-only"]) == 0
    output = capsys.readouterr()
    assert output.err == ""
    assert "[y/N]" not in output.out


def test_missing_uv_fails_before_saving_settings(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(lab.lab_setup.shutil, "which", lambda _: None)
    assert lab.main(["--name", "lab", "--backend", "qubex_emulator", "-y"]) == 1
    assert "Lab needs uv" in capsys.readouterr().err
    assert not named_instances.named_home("lab").exists()


@pytest.mark.parametrize("by_name", [True, False], ids=["name", "home"])
def test_redirected_input_needs_explicit_consent_for_a_server_instance(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], by_name: bool
) -> None:
    home = _server("prod")
    before = _files(home)
    install = Mock(side_effect=_install)
    monkeypatch.setattr(lab.lab_setup, "install_locked", install)
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))
    capsys.readouterr()
    args = [*(["--name", "prod"] if by_name else ["--home", str(home)]), "--init-only"]
    assert lab.main(args) == 1
    assert "without confirmation. Pass -y to confirm." in capsys.readouterr().err
    install.assert_not_called()
    assert _files(home) == before

    assert lab.main([*args, "-y"]) == 0
    assert "is a qdash server instance" in capsys.readouterr().err
    install.assert_called_once()


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs enforced file permissions"
)
@pytest.mark.parametrize("denied", ["", ".env"], ids=["home", "settings"])
def test_unreadable_home_does_not_hide_the_others(
    capsys: pytest.CaptureFixture[str], denied: str
) -> None:
    locked = _server("locked")
    _server("prod")
    path = locked / denied
    mode = path.stat().st_mode
    capsys.readouterr()
    path.chmod(0)
    try:
        saved = named_instances.saved_instances()
        assert saved["prod"].port == 5715
        # Only a home whose contents cannot even be checked disappears.
        assert ("locked" in saved) == bool(denied)
        assert cli.main(["server", "list"]) == 0
        assert "prod" in capsys.readouterr().out
        assert named_instances.suggest_port() == 5714
    finally:
        path.chmod(mode)


def test_unreadable_instances_directory_lists_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    directory = Mock()
    directory.glob.side_effect = PermissionError
    monkeypatch.setattr(named_instances, "instances_dir", lambda: directory)
    assert named_instances.saved_instances() == {}
    assert named_instances.suggest_port() == 5714


def test_long_names_keep_the_columns_aligned(capsys: pytest.CaptureFixture[str]) -> None:
    homes = [_lab("lab"), _server("very-long-production-instance-name")]
    with (homes[1] / ".env").open("a") as settings:
        settings.write("DEFAULT_BACKEND=a_backend_with_a_very_long_name\n")
    capsys.readouterr()
    assert cli.main(["server", "list", "--all"]) == 0
    rows = capsys.readouterr().out.splitlines()
    assert "a_backend_with_a_very_long_name" in rows[1]
    kinds = [row.index(f" {kind} ") for row, kind in zip(rows, ("lab", "server"), strict=True)]
    paths = [row.index(str(home)) for row, home in zip(rows, homes, strict=True)]
    assert len(set(kinds)) == 1
    assert len(set(paths)) == 1
