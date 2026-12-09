from __future__ import annotations

import json
from pathlib import Path

import pytest

from qdash_cli.domain.models import sanitize_env_name, validate_env_name
from qdash_cli.infra.docker import (
    ComposeProject,
    list_compose_projects,
    name_conflict,
    parse_compose_ls,
)
from qdash_cli.infra.project import Project
from qdash_cli.infra.runner import CommandResult


def test_parse_json_array_with_comma_separated_files():
    output = json.dumps(
        [
            {
                "Name": "lab-a",
                "Status": "running(9)",
                "ConfigFiles": "/srv/a/compose.yaml,/srv/a/override.yaml",
            },
            {"Name": "lab-b", "Status": "exited(2)", "ConfigFiles": "/srv/b/compose.yaml"},
        ]
    )
    projects = parse_compose_ls(output)
    assert projects == [
        ComposeProject(
            name="lab-a",
            status="running(9)",
            config_files=(Path("/srv/a/compose.yaml"), Path("/srv/a/override.yaml")),
        ),
        ComposeProject(
            name="lab-b", status="exited(2)", config_files=(Path("/srv/b/compose.yaml"),)
        ),
    ]
    assert projects[0].running
    assert not projects[1].running
    assert projects[1].directory == Path("/srv/b")


def test_parse_ndjson_skips_entries_without_a_name():
    output = "\n".join(
        [
            json.dumps(
                {"Name": "a", "Status": "exited(1), running(2)", "ConfigFiles": "/a/compose.yaml"}
            ),
            "",
            json.dumps({"Status": "running(1)"}),
            json.dumps({"Name": "b", "ConfigFiles": ["/b/compose.yaml"]}),
        ]
    )
    projects = parse_compose_ls(output)
    assert projects is not None
    assert [p.name for p in projects] == ["a", "b"]
    assert projects[0].running
    assert projects[1].status == ""
    assert projects[1].config_files == (Path("/b/compose.yaml"),)


@pytest.mark.parametrize("output", ["", "  \n", "[]"])
def test_parse_empty_output_means_no_projects(output):
    assert parse_compose_ls(output) == []


@pytest.mark.parametrize(
    "output",
    [
        "garbage",
        "Error response from daemon",
        '{"Name": "a"}\nnot json',
        '[{"Name": "a"}, "unexpected"]',
        '["unexpected"]',
        "42",
        '"text"',
    ],
)
def test_parse_malformed_output_is_unknown_not_empty(output):
    assert parse_compose_ls(output) is None


def test_parse_single_object():
    projects = parse_compose_ls('{"Name": "only", "ConfigFiles": ""}')
    assert projects is not None
    assert [p.name for p in projects] == ["only"]
    assert projects[0].directory is None


def test_belongs_to_compares_resolved_paths(tmp_path):
    project = Project.at(str(tmp_path / "site"))
    (tmp_path / "site").mkdir()
    via_dots = tmp_path / "site" / ".." / "site" / "compose.yaml"
    assert ComposeProject(name="x", status="running(1)", config_files=(via_dots,)).belongs_to(
        project
    )
    assert not ComposeProject(
        name="x", status="running(1)", config_files=(tmp_path / "other" / "compose.yaml",)
    ).belongs_to(project)


def test_name_conflict_ignores_own_project(tmp_path):
    project = Project.at(str(tmp_path / "a"))
    own = ComposeProject(name="lab", status="running(1)", config_files=(project.compose_path,))
    other = ComposeProject(
        name="lab", status="exited(1)", config_files=(tmp_path / "b" / "compose.yaml",)
    )
    assert name_conflict([own], "lab", project) is None
    assert name_conflict([own, other], "lab", project) == other
    assert name_conflict([other], "else", project) is None


def test_list_compose_projects(harness):
    harness.runner.results[("docker", "compose", "ls")] = CommandResult(0, '[{"Name": "a"}]')
    assert [p.name for p in list_compose_projects(harness.runtime) or []] == ["a"]
    assert harness.runner.argvs() == [["docker", "compose", "ls", "--all", "--format", "json"]]
    harness.runner.results[("docker", "compose", "ls")] = CommandResult(0, "not json")
    assert list_compose_projects(harness.runtime) is None
    harness.runner.results[("docker", "compose", "ls")] = CommandResult(1)
    assert list_compose_projects(harness.runtime) is None
    harness.runner.programs.clear()
    assert list_compose_projects(harness.runtime) is None


@pytest.mark.parametrize(
    ("name", "valid"),
    [
        ("qdash", True),
        ("lab-2_b", True),
        ("9lab", True),
        ("Lab", False),
        ("lab\n", False),
        ("lab\nx", False),
        ("\nlab", False),
        ("-lab", False),
        ("_lab", False),
        ("a b", False),
        ("", False),
    ],
)
def test_validate_env_name(name, valid):
    assert validate_env_name(name) is valid


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("QDash Lab", "qdash-lab"),
        ("lab.prod", "lab-prod"),
        ("__x__", "x__"),
        ("--a--b--", "a-b"),
        ("...", ""),
        ("ok_1", "ok_1"),
    ],
)
def test_sanitize_env_name(raw, expected):
    name = sanitize_env_name(raw)
    assert name == expected
    assert name == "" or validate_env_name(name)
