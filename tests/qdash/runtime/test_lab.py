"""Persistent lab setup never needs a running service or an instrument."""

from __future__ import annotations

import io
import sys
from typing import TYPE_CHECKING
from unittest.mock import Mock

import pytest

from qdash.runtime import lab
from qdash.runtime.env_file import load_env_file

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture(autouse=True)
def clean_lab(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("DEFAULT_BACKEND", "QUBEX_CONFIG_PATH", "CONFIG_PATH", "QDASH_LAB_TASK_CATALOG"):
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
    assert child_env["QDASH_LAB_TASK_CATALOG"] == "1"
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
