"""Keep the toolchain pins of the DevContainer, Bun workspace, and CI equal to mise.toml."""

import json
import re
import tomllib
from pathlib import Path
from typing import Any, cast

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
MISE = tomllib.loads((ROOT / "mise.toml").read_text())
TOOLS = cast("dict[str, object]", MISE["tools"])
WORKFLOWS = ROOT / ".github/workflows"
# The CI workflows whose jobs install only the tools they need.
SCOPED_WORKFLOWS = ("arbitre.yml", "backend-ci.yml", "frontend-ci.yml", "hadolint.yml")
DOCKERFILE = (ROOT / ".devcontainer/Dockerfile").read_text()


def mise_version(tool: str) -> str:
    spec = TOOLS[tool]
    version = spec["version"] if isinstance(spec, dict) else spec
    assert isinstance(version, str)
    assert re.fullmatch(r"\d+\.\d+\.\d+", version), f"mise.toml must pin {tool} exactly"
    return version


def dockerfile_arg(name: str) -> str:
    match = re.search(rf"^ARG {name}=v?(\S+)\s*$", DOCKERFILE, re.MULTILINE)
    assert match, f".devcontainer/Dockerfile must declare ARG {name}"
    return cast("str", match.group(1))


@pytest.mark.parametrize(
    ("tool", "arg"),
    [
        ("github:betterleaks/betterleaks", "BETTERLEAKS_VERSION"),
        ("github:astral-sh/uv", "UV_VERSION"),
        ("github:evilmartians/lefthook", "LEFTHOOK_VERSION"),
        ("github:hadolint/hadolint", "HADOLINT_VERSION"),
        ("bun", "BUN_VERSION"),
        ("github:lycheeverse/lychee", "LYCHEE_VERSION"),
        ("trufflehog", "TRUFFLEHOG_VERSION"),
    ],
)
def test_devcontainer_pins_the_mise_version(tool: str, arg: str) -> None:
    assert dockerfile_arg(arg) == mise_version(tool)


def test_devcontainer_python_and_node_match_mise() -> None:
    python = re.search(r"^FROM python:(\d+\.\d+\.\d+)-", DOCKERFILE, re.MULTILINE)
    assert python
    assert python.group(1) == mise_version("python")
    assert dockerfile_arg("NODE_VERSION") == mise_version("node").split(".")[0]


def workflow(name: str) -> dict[Any, Any]:
    return cast("dict[Any, Any]", yaml.safe_load((WORKFLOWS / name).read_text()))


def mise_steps(name: str) -> list[tuple[str, int, list[dict[str, Any]]]]:
    """Return the job, step index, and steps of the job for each mise-action step."""
    return [
        (job, index, config["steps"])
        for job, config in workflow(name)["jobs"].items()
        for index, step in enumerate(config["steps"])
        if step.get("uses", "").startswith("jdx/mise-action@")
    ]


def test_ci_uses_the_minimum_mise_version() -> None:
    for name in ("mise-core-dev.yml", *SCOPED_WORKFLOWS):
        assert workflow(name)["env"]["MISE_VERSION"] == MISE["min_version"], name
        for job, index, steps in mise_steps(name):
            assert steps[index]["with"]["version"] == "${{ env.MISE_VERSION }}", (name, job)


@pytest.mark.parametrize("name", SCOPED_WORKFLOWS)
def test_scoped_jobs_install_named_locked_tools_without_the_mise_env(name: str) -> None:
    """The [env] of mise.toml fails without its Python and would replace the matrix UV_PYTHON."""
    found = mise_steps(name)
    assert {job for job, _, _ in found} == set(workflow(name)["jobs"])
    for job, index, steps in found:
        options = steps[index]["with"]
        locked, *tools = options["install_args"].split()
        assert locked == "--locked", job
        assert tools, f"{job} would install the full toolchain"
        assert set(tools) <= set(TOOLS), job
        assert options["env"] is False, job
        assert options["add_shims_to_path"] is False, job
        assert 'mise bin-paths >> "$GITHUB_PATH"' in steps[index + 1]["run"], job
        assert steps[index].get("if") == steps[index + 1].get("if"), job


@pytest.mark.parametrize("name", ["mise-core-dev.yml", *SCOPED_WORKFLOWS])
def test_toolchain_and_task_changes_run_the_mise_workflows(name: str) -> None:
    # PyYAML reads the key `on` as true.
    for event in ("push", "pull_request"):
        paths = set(workflow(name)[True][event]["paths"])
        assert {"mise.toml", "mise.lock", "mise/**"} <= paths, event


def test_backend_ci_tests_every_supported_python() -> None:
    job = workflow("backend-ci.yml")["jobs"]["test"]
    assert job["strategy"]["matrix"]["python-version"] == ["3.11", "3.12", "3.13"]
    assert job["env"]["UV_PYTHON"] == "${{ matrix.python-version }}"


def test_arbitre_action_matches_mise() -> None:
    text = (WORKFLOWS / "arbitre.yml").read_text()
    versions = re.findall(r"uses: jdx/arbitre@[0-9a-f]{40} # v(\S+)", text)
    assert versions == [mise_version("github:jdx/arbitre")]


def test_renovate_gh_actions_lock_matches_mise() -> None:
    match = re.search(r'ghActionsLock: "v([^"]+)"', (ROOT / "renovate.json5").read_text())
    assert match
    assert match.group(1) == mise_version("github:github/gh-actions-lock")


def test_bun_workspace_package_manager_matches_mise() -> None:
    package = json.loads((ROOT / "package.json").read_text())
    assert package["packageManager"] == f"bun@{mise_version('bun')}"


def test_lychee_installer_default_matches_mise() -> None:
    script = (ROOT / ".devcontainer/install-lychee.sh").read_text()
    match = re.search(r'LYCHEE_VERSION="\$\{LYCHEE_VERSION:-([^}]+)\}"', script)
    assert match
    assert match.group(1) == mise_version("github:lycheeverse/lychee")


def test_ci_bun_versions_match_mise() -> None:
    bun = mise_version("bun")
    pins = [
        (path.name, version)
        for path in sorted((ROOT / ".github/workflows").glob("*.yml"))
        for version in re.findall(r'bun-version:\s*"?([^"\s]+)"?', path.read_text())
    ]
    assert pins, "the CI workflows must pin bun-version"
    assert [pin for pin in pins if pin[1] != bun] == []


def test_bunx_bun_pins_match_mise() -> None:
    bun = mise_version("bun")
    sources = [ROOT / "scripts/ci.sh", *sorted((ROOT / ".github/workflows").glob("*.yml"))]
    pins = [
        (path.name, version)
        for path in sources
        for version in re.findall(r"\bbunx bun@(\S+)", path.read_text())
    ]
    assert pins, "the Bun audit must run a pinned bunx bun@<version>"
    assert [pin for pin in pins if pin[1] != bun] == []
