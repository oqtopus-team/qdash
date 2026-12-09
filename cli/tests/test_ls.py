from __future__ import annotations

import json

import pytest
from conftest import compose_ls

from qdash_cli.runner import CommandResult


@pytest.fixture
def host(harness, tmp_path):
    """Two QDash installations, one unrelated project, and one unreadable entry."""
    for name, port in (("lab-b", "5715"), ("lab-a", "5714")):
        assert harness("init", "--local", "--port", port, str(tmp_path / name)) == 0
    unrelated = tmp_path / "app" / "compose.yaml"
    unrelated.parent.mkdir()
    unrelated.write_text("services:\n  web:\n    image: nginx\n")
    bare = tmp_path / "bare"
    bare.mkdir()
    (bare / "compose.yaml").write_text(
        "services:\n  api:\n    image: ghcr.io/oqtopus-team/qdash-api:1.0.0\n"
    )
    harness.runner.results[("docker", "compose", "ls")] = compose_ls(
        ("lab-b", "exited(9)", tmp_path / "lab-b" / "compose.yaml"),
        ("app", "running(1)", unrelated),
        ("gone", "exited(1)", tmp_path / "missing" / "compose.yaml"),
        ("lab-a", "running(9)", tmp_path / "lab-a" / "compose.yaml"),
        ("bare", "running(1)", bare / "compose.yaml"),
    )
    harness.stdout.seek(0)
    harness.stdout.truncate()
    return tmp_path


def test_ls_table_lists_only_qdash_installations(harness, host):
    assert harness("ls") == 0
    lines = harness.out.splitlines()
    assert lines[0].split() == ["NAME", "STATUS", "VERSION", "BACKEND", "PORT", "DIRECTORY"]
    assert [line.split()[0] for line in lines[1:]] == ["bare", "lab-a", "lab-b"]
    assert lines[2].split() == [
        "lab-a",
        "running(9)",
        "latest",
        "fake",
        "5714",
        str(host / "lab-a"),
    ]
    assert lines[1].split()[2:5] == ["-", "-", "-"]
    assert "app" not in harness.out
    assert "gone" not in harness.out


def test_ls_json(harness, host):
    assert harness("ls", "--json") == 0
    entries = json.loads(harness.out)
    assert [e["name"] for e in entries] == ["bare", "lab-a", "lab-b"]
    assert entries[2] == {
        "name": "lab-b",
        "status": "exited(9)",
        "version": "latest",
        "backend": "fake",
        "port": "5715",
        "directory": str(host / "lab-b"),
    }


def test_list_alias(harness, host):
    assert harness("list") == 0
    assert "lab-a" in harness.out


def test_ls_empty_state(harness):
    assert harness("ls") == 0
    assert harness.out == "No QDash installations found. Create one with `qdash init`.\n"
    harness.stdout.seek(0)
    harness.stdout.truncate()
    assert harness("ls", "--json") == 0
    assert json.loads(harness.out) == []


def test_ls_without_docker(harness):
    harness.runner.results[("docker", "compose", "ls")] = CommandResult(1, stderr="daemon down")
    assert harness("ls") == 1
    assert "cannot query Docker Compose" in harness.err


@pytest.mark.parametrize("flag", [[], ["--json"]])
def test_ls_malformed_compose_output_is_an_error(harness, flag):
    harness.runner.results[("docker", "compose", "ls")] = CommandResult(0, "Error: not json")
    assert harness("ls", *flag) == 1
    assert harness.out == ""
    assert "cannot query Docker Compose" in harness.err
