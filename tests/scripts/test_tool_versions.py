"""Keep the toolchain pins of the DevContainer and Bun workspace equal to mise.toml."""

import json
import re
import tomllib
from pathlib import Path
from typing import cast

import pytest

ROOT = Path(__file__).resolve().parents[2]
TOOLS = cast("dict[str, object]", tomllib.loads((ROOT / "mise.toml").read_text())["tools"])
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


def test_hadolint_ci_and_nix_match_mise() -> None:
    hadolint = mise_version("github:hadolint/hadolint")
    workflow = (ROOT / ".github/workflows/hadolint.yml").read_text()
    assert re.findall(r"HADOLINT_VERSION:\s*(\S+)", workflow) == [hadolint]
    flake = (ROOT / "flake.nix").read_text()
    assert re.findall(r'hadolintVersion = "([^"]+)";', flake) == [hadolint]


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
    sources = [ROOT / "Taskfile.yaml", *sorted((ROOT / ".github/workflows").glob("*.yml"))]
    pins = [
        (path.name, version)
        for path in sources
        for version in re.findall(r"\bbunx bun@(\S+)", path.read_text())
    ]
    assert pins, "the Bun audit must run a pinned bunx bun@<version>"
    assert [pin for pin in pins if pin[1] != bun] == []
