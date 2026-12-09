from __future__ import annotations

import pytest

from qdash_cli import __version__

COMMANDS = ("init", "doctor", "up", "down", "status", "logs", "ls", "backup", "upgrade")


@pytest.mark.parametrize("flag", ["--version", "-V"])
def test_version(harness, flag):
    assert harness(flag) == 0
    assert harness.out.strip() == f"qdash-cli {__version__}"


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
