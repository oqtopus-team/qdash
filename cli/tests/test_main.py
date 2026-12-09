from __future__ import annotations

import importlib
from importlib.metadata import PackageNotFoundError, version

import pytest

import qdash_cli
from qdash_cli import __version__

COMMANDS = ("init", "doctor", "up", "down", "status", "logs", "ls", "backup", "upgrade")


@pytest.mark.parametrize("flag", ["--version", "-V"])
def test_version(harness, flag):
    assert harness(flag) == 0
    assert harness.out.strip() == f"qdash-cli {__version__}"


def test_version_comes_from_distribution_metadata():
    assert __version__ == version("qdash-cli")


def test_version_falls_back_without_distribution_metadata(monkeypatch):
    def missing(name):
        raise PackageNotFoundError(name)

    monkeypatch.setattr("importlib.metadata.version", missing)
    try:
        assert importlib.reload(qdash_cli).__version__ == "0.0.0"
    finally:
        monkeypatch.undo()
        importlib.reload(qdash_cli)


def test_help_lists_every_command(harness):
    assert harness("--help") == 0
    for command in COMMANDS:
        assert command in harness.out
    assert "--install-completion" not in harness.out


def test_no_command_prints_help_and_exits_2(harness):
    assert harness() == 2
    assert "Usage: qdash" in harness.out + harness.err


def test_unknown_command_exits_2(harness):
    assert harness("deploy") == 2
    assert "No such command" in harness.err


@pytest.mark.parametrize("command", [*COMMANDS, "list"])
def test_subcommand_help(harness, command):
    assert harness(command, "--help") == 0
    assert "Usage: qdash" in harness.out


def test_cli_error_exits_1_with_message(harness, tmp_path):
    assert harness("status", str(tmp_path)) == 1
    assert harness.err.startswith("error: compose.yaml, .env not found")
