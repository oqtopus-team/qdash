"""Persistent lab setup never needs a running service or an instrument."""

from __future__ import annotations

import io
import sys
from typing import TYPE_CHECKING
from unittest.mock import Mock

import pytest

from qdash.runtime import cli, lab, named_instances
from qdash.runtime.env_file import load_env_file

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture(autouse=True)
def clean_lab(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    monkeypatch.setattr(named_instances, "port_in_use", lambda _: False)
    monkeypatch.setattr(named_instances, "port_reserved", lambda _: False)
    for name in ("DEFAULT_BACKEND", "QUBEX_CONFIG_PATH", "CONFIG_PATH", "QDASH_LAB_MODE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(sys, "stdin", io.StringIO())
    monkeypatch.setattr(lab.lab_setup, "install", lambda home, record: home / "venv/bin/python")
    monkeypatch.setattr(lab.lab_setup, "choose_backend", lambda choices: next(iter(choices)))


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
        "qdash.runtime",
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
    assert lab.main(["--home", str(tmp_path), "--backend", "qubex", "--init-only"]) == 1
    assert env_file.read_text() == "DEFAULT_BACKEND=qubex_emulator\n"


def test_selected_backend_installed_and_reused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install = Mock(return_value=tmp_path / "python")
    select = Mock(return_value="tergite_emulator")
    monkeypatch.setattr(lab.lab_setup, "install", install)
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
    monkeypatch.setattr(lab.lab_setup, "backends", lambda: {"qubex": Mock()})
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
    monkeypatch.setenv("QUBEX_CONFIG_PATH", str(tree))
    assert lab._suggest_config(home) == tree.resolve()


def test_named_instances_shared_with_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("QDASH_HOME", str(tmp_path / "unrelated"))
    assert cli.main(["server", "init", "--name", "first", "--backend", "qubex_emulator", "-y"]) == 0
    home = tmp_path / "xdg/qdash/instances/first"
    saved = (home / ".env").read_text()
    assert lab.main(["--name", "first", "--init-only"]) == 0
    assert (home / ".env").read_text() == saved
    assert not (tmp_path / "unrelated").exists()
    monkeypatch.setattr(named_instances, "port_in_use", lambda port: port == 5715)
    assert lab.main(["--name", "second", "--backend", "qubex-emulator", "--init-only"]) == 0
    assert named_instances.saved_instances()["second"].port == 5716
    capsys.readouterr()
    assert cli.main(["server", "list"]) == 0
    listing = capsys.readouterr().out
    assert "first" in listing and "second" in listing and "5716" in listing
    assert lab.main(["--list"]) == 0
    assert capsys.readouterr().out == listing
    for action in ("status", "stop"):
        handler = Mock(return_value=0)
        monkeypatch.setattr(f"qdash.runtime.local.server_{action}", handler)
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


def test_legacy_lab_is_reused(tmp_path: Path) -> None:
    home = tmp_path / ".qdash/lab"
    home.mkdir(parents=True)
    (home / ".env").write_text("DEFAULT_BACKEND=qubex_emulator\n")
    assert named_instances.named_home("lab") == home
    assert named_instances.saved_instances()["lab"].home == home
    assert lab.main(["--name", "lab", "--init-only"]) == 0
    assert not named_instances.instances_dir().exists()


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
