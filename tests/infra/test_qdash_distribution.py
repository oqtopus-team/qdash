"""Check the ``qdash`` application distribution that the root ``pyproject.toml`` builds.

The root project publishes the server modules under ``src/qdash`` as the ``qdash`` wheel.
``qdash`` is a namespace package shared with ``qdash-sdk``, ``qdash-plugin-sdk``, and
``qdash-client``, so the wheel must not ship ``qdash/__init__.py`` or a module another
distribution owns. ``src/qdash/api`` and ``src/qdash/workflow`` keep their virtual dependency
projects for the production images; those are repository files, not part of the wheel.
"""

import shutil
import subprocess
import tarfile
import tomllib
import zipfile
from pathlib import Path
from typing import Any

import pytest
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

pytestmark = pytest.mark.xdist_group("qdash_distribution")

REPO_ROOT = Path(__file__).resolve().parents[2]
VIRTUAL_PROJECTS = ("src/qdash/api/pyproject.toml", "src/qdash/workflow/pyproject.toml")
SDK_PROJECTS = ("sdks/python/pyproject.toml", "sdks/plugin-python/pyproject.toml")
OWNED_MODULES = (
    "qdash/agent/",
    "qdash/api/",
    "qdash/common/",
    "qdash/config.py",
    "qdash/datamodel/",
    "qdash/dbmodel/",
    "qdash/repository/",
    "qdash/runtime/",
    "qdash/workflow/",
)
FOREIGN_MODULES = ("qdash/sdk/", "qdash/calibration/", "qdash/plugin_sdk/", "qdash/client/")
REPOSITORY_ONLY_FILES = ("Dockerfile", "pyproject.toml", "AGENTS.md")
SDIST_EXCLUDED_DIRS = (
    ".git",
    "ui",
    "docs",
    "tests",
    "plugins",
    "sdks",
    "clients",
    "agent-runtime",
    "packages",
    "config",
    "calib_data",
    "mongo_data",
    "postgres_data",
)


def _pyproject(path: str = "pyproject.toml") -> dict[str, Any]:
    return tomllib.loads((REPO_ROOT / path).read_text(encoding="utf-8"))


def _requirements(data: dict[str, Any]) -> list[Requirement]:
    return [Requirement(str(dependency)) for dependency in data["project"]["dependencies"]]


@pytest.fixture(scope="module")
def built_distributions(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    """Build the sdist, then the wheel from it, as a release would."""
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv is required to build the qdash distribution")
    out_dir = tmp_path_factory.mktemp("qdash-dist")
    subprocess.run(  # noqa: S603 - the uv executable on PATH with fixed arguments
        [uv, "build", "--quiet", "--out-dir", str(out_dir), str(REPO_ROOT)],
        check=True,
        cwd=REPO_ROOT,
    )
    (sdist,) = out_dir.glob("qdash-*.tar.gz")
    (wheel,) = out_dir.glob("qdash-*.whl")
    return sdist, wheel


@pytest.fixture(scope="module")
def wheel_entries(built_distributions: tuple[Path, Path]) -> list[str]:
    with zipfile.ZipFile(built_distributions[1]) as wheel:
        return wheel.namelist()


@pytest.fixture(scope="module")
def sdist_entries(built_distributions: tuple[Path, Path]) -> list[str]:
    with tarfile.open(built_distributions[0]) as sdist:
        # Drop the leading "qdash-<version>/" directory.
        return [name.partition("/")[2] for name in sdist.getnames() if "/" in name]


def test_root_project_is_the_qdash_distribution() -> None:
    project = _pyproject()["project"]
    assert project["name"] == "qdash"
    assert project["dynamic"] == ["version"]
    assert "version" not in project
    assert project["license"] == "Apache-2.0"
    assert project["urls"] == _pyproject("sdks/python/pyproject.toml")["project"]["urls"]


def test_root_project_versions_from_vcs_like_the_sdks() -> None:
    root = _pyproject()
    assert set(root["build-system"]["requires"]) == {"hatchling", "hatch-vcs"}
    version = root["tool"]["hatch"]["version"]
    assert version["raw-options"]["root"] == "."
    for sdk_project in SDK_PROJECTS:
        sdk_version = _pyproject(sdk_project)["tool"]["hatch"]["version"]
        assert {key: value for key, value in version.items() if key != "raw-options"} == {
            key: value for key, value in sdk_version.items() if key != "raw-options"
        }, f"the version source must match {sdk_project}"
        raw = {key: value for key, value in version["raw-options"].items() if key != "root"}
        sdk_raw = {key: value for key, value in sdk_version["raw-options"].items() if key != "root"}
        assert raw == sdk_raw, f"the version options must match {sdk_project}"


def test_root_dependencies_are_publishable() -> None:
    requirements = _requirements(_pyproject())
    names = {canonicalize_name(requirement.name) for requirement in requirements}
    virtual = {canonicalize_name(_pyproject(path)["project"]["name"]) for path in VIRTUAL_PROJECTS}
    assert not names & virtual, (
        f"{sorted(names & virtual)} are package = false projects and cannot be published"
    )
    assert "prefect" in names
    assert "prefect-client" not in names, "prefect already ships prefect-client's modules"
    extras = _pyproject()["project"]["optional-dependencies"].values()
    every = requirements + [Requirement(str(spec)) for specs in extras for spec in specs]
    direct = [str(requirement) for requirement in every if requirement.url is not None]
    assert not direct, f"a published distribution cannot require direct URLs: {direct}"


def test_root_dependencies_cover_the_virtual_projects() -> None:
    """Root requires every package and extra the image projects install, so the wheel runs both."""
    required: dict[str, set[str]] = {}
    for requirement in _requirements(_pyproject()):
        required.setdefault(canonicalize_name(requirement.name), set()).update(requirement.extras)
    for path in VIRTUAL_PROJECTS:
        missing = [
            str(requirement)
            for requirement in _requirements(_pyproject(path))
            if requirement.name != "prefect-client"
            and (
                canonicalize_name(requirement.name) not in required
                or not requirement.extras <= required[canonicalize_name(requirement.name)]
            )
        ]
        assert not missing, f"qdash must require what {path} installs: {missing}"


def test_wheel_ships_only_the_modules_qdash_owns(wheel_entries: list[str]) -> None:
    modules = [entry for entry in wheel_entries if ".dist-info/" not in entry]
    assert "qdash/__init__.py" not in modules, "qdash is a namespace package"
    for owned in OWNED_MODULES:
        assert any(entry.startswith(owned) for entry in modules), f"{owned} is missing"
    unexpected = [entry for entry in modules if not entry.startswith(OWNED_MODULES)]
    assert not unexpected, f"the wheel ships files qdash does not own: {unexpected}"
    for foreign in FOREIGN_MODULES:
        assert not any(entry.startswith(foreign) for entry in modules)


def test_wheel_leaves_repository_files_out(wheel_entries: list[str]) -> None:
    leaked = [
        entry
        for entry in wheel_entries
        if entry.rsplit("/", 1)[-1] in REPOSITORY_ONLY_FILES
        or "__pycache__/" in entry
        or entry.endswith(".pyc")
    ]
    assert not leaked, f"the wheel ships repository-only files: {leaked}"


def test_wheel_keeps_runtime_data_files(wheel_entries: list[str]) -> None:
    assert "qdash/workflow/templates/templates.json" in wheel_entries
    assert "qdash/workflow/profiles.toml" in wheel_entries


def test_wheel_exposes_the_qdash_command(
    built_distributions: tuple[Path, Path], wheel_entries: list[str]
) -> None:
    assert "qdash/runtime/cli.py" in wheel_entries
    assert "qdash/runtime/__main__.py" in wheel_entries
    (entry_points_file,) = [
        entry for entry in wheel_entries if entry.endswith(".dist-info/entry_points.txt")
    ]
    with zipfile.ZipFile(built_distributions[1]) as wheel:
        text = wheel.read(entry_points_file).decode("utf-8")
    assert "[console_scripts]" in text
    assert "qdash = qdash.runtime.cli:entrypoint" in text


def test_only_the_qdash_distribution_declares_the_qdash_command() -> None:
    assert _pyproject()["project"]["scripts"] == {"qdash": "qdash.runtime.cli:entrypoint"}
    for path in (*SDK_PROJECTS, "clients/python/pyproject.toml"):
        scripts = _pyproject(path)["project"].get("scripts", {})
        assert "qdash" not in scripts, f"{path} must not install a competing qdash command"


def test_sdist_carries_only_the_qdash_sources(sdist_entries: list[str]) -> None:
    assert {"pyproject.toml", "README.md", "LICENSE", "PKG-INFO"} <= set(sdist_entries)
    top_level = {entry.split("/", 1)[0] for entry in sdist_entries}
    assert not top_level & set(SDIST_EXCLUDED_DIRS), (
        f"the sdist ships repository directories: {sorted(top_level & set(SDIST_EXCLUDED_DIRS))}"
    )
    assert "src/qdash/__init__.py" not in sdist_entries
    for foreign in FOREIGN_MODULES:
        assert not any(entry.startswith(f"src/{foreign}") for entry in sdist_entries)
