from __future__ import annotations

import pytest

from qdash_cli import __version__
from qdash_cli.main import HANDLERS


def test_version(harness):
    assert harness("--version") == 0
    assert harness.out.strip() == f"qdash-cli {__version__}"


def test_help(harness):
    assert harness("--help") == 0
    for command in HANDLERS:
        assert command in harness.out


def test_no_command_prints_help_and_exits_2(harness):
    assert harness() == 2
    assert "usage: qdash" in harness.out


def test_unknown_command_exits_2(harness):
    assert harness("deploy") == 2
    assert "invalid choice" in harness.err


@pytest.mark.parametrize("command", sorted(HANDLERS))
def test_subcommand_help(harness, command):
    assert harness(command, "--help") == 0
    assert f"usage: qdash {command}" in harness.out
