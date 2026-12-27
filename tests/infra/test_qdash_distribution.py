"""Check the ``qdash-app`` application distribution that the root ``pyproject.toml`` builds.

The root project publishes the server modules under ``src/qdash`` as the ``qdash-app`` wheel;
``qdash-app`` is the distribution name until ``qdash`` is available on PyPI, while the import
package and the primary command stay ``qdash``.
``qdash`` is a namespace package shared with ``qdash-sdk``, ``qdash-plugin-sdk``, and
``qdash-client``, so the wheel must not ship ``qdash/__init__.py`` or a module another
distribution owns. It is the only project of the server: the root Dockerfile installs its wheel
in every API and worker image, so no dependency project under ``src/qdash`` remains.

``hatch_build.py`` adds the default configuration under ``qdash/_resources/config``, the Caddy
files under ``qdash/_resources/caddy``, and, when ``ui/dist`` is built, the web UI under ``qdash/web``; ``QDASH_REQUIRE_UI_BUILD=1`` makes a
missing UI build fail.
"""

import importlib.util
import os
import shutil
import subprocess
import sys
import tarfile
import tomllib
import zipfile
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

pytestmark = pytest.mark.xdist_group("qdash_distribution")

REPO_ROOT = Path(__file__).resolve().parents[2]
SDK_PROJECTS = ("sdks/python/pyproject.toml", "sdks/plugin-python/pyproject.toml")
OWNED_MODULES = (
    "qdash/agent/",
    "qdash/api/",
    "qdash/cli/",
    "qdash/common/",
    "qdash/config.py",
    "qdash/datamodel/",
    "qdash/dbmodel/",
    "qdash/repository/",
    "qdash/runtime/",
    "qdash/workflow/",
)
"""The server modules; backend plugins, such as qubex_emulator, ship in their own wheels."""
RESOURCE_DIRS = ("qdash/_resources/config/", "qdash/_resources/caddy/", "qdash/web/")
"""Package data hatch_build.py adds: the configuration, the Caddy files, and the built UI."""
BUNDLED_CADDY = ("Caddyfile", "Caddyfile.common")
BUNDLED_CONFIG = (
    "agent/chat.yaml",
    "agent/classifier.yaml",
    "agent/config.yaml",
    "agent/evaluation.yaml",
    "app/logging/api.yaml",
    "app/logging/prefect.yaml",
    "app/logging/workflow.yaml",
    "app/plugins.yaml",
    "app/settings.yaml",
    "app/workflow.yaml",
    "domain/metrics.yaml",
)
FOREIGN_MODULES = ("qdash/sdk/", "qdash/calibration/", "qdash/plugin_sdk/", "qdash/client/")
REPOSITORY_ONLY_FILES = ("Dockerfile", "pyproject.toml", "AGENTS.md")
SDIST_EXCLUDED_DIRS = (
    ".git",
    "docs",
    "tests",
    "plugins",
    "sdks",
    "clients",
    "agent-runtime",
    "packages",
    "data",
    "calib_data",
    "mongo_data",
    "postgres_data",
)


def _pyproject(path: str = "pyproject.toml") -> dict[str, Any]:
    return tomllib.loads((REPO_ROOT / path).read_text(encoding="utf-8"))


def _requirements(data: dict[str, Any]) -> list[Requirement]:
    return [Requirement(str(dependency)) for dependency in data["project"]["dependencies"]]


def _uv() -> str:
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv is required to build the qdash distribution")
    return uv


def _build(
    source: Path, out_dir: Path, *args: str, require_ui: bool = False
) -> subprocess.CompletedProcess[str]:
    env = {key: value for key, value in os.environ.items() if key != "QDASH_REQUIRE_UI_BUILD"}
    if require_ui:
        env["QDASH_REQUIRE_UI_BUILD"] = "1"
    return subprocess.run(  # noqa: S603 - the uv executable on PATH with fixed arguments
        [_uv(), "build", *args, "--out-dir", str(out_dir), str(source)],
        check=False,
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
        env=env,
    )


@pytest.fixture(scope="module")
def built_distributions(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    """Build the sdist, then the wheel from it, as a release would."""
    out_dir = tmp_path_factory.mktemp("qdash-dist")
    result = _build(REPO_ROOT, out_dir)
    assert result.returncode == 0, result.stderr
    (sdist,) = out_dir.glob("qdash_app-*.tar.gz")
    (wheel,) = out_dir.glob("qdash_app-*.whl")
    return sdist, wheel


@pytest.fixture(scope="module")
def sdist_tree(
    built_distributions: tuple[Path, Path], tmp_path_factory: pytest.TempPathFactory
) -> Path:
    """The extracted sdist without a UI build."""
    target = tmp_path_factory.mktemp("qdash-sdist")
    with tarfile.open(built_distributions[0]) as sdist:
        sdist.extractall(target, filter="data")
    (root,) = target.iterdir()
    shutil.rmtree(root / "ui", ignore_errors=True)
    return root


def _pack(tree: Path, out_dir: Path) -> Path:
    """Pack ``tree`` as an sdist archive; uv builds an archive outside the uv workspace."""
    out_dir.mkdir(parents=True, exist_ok=True)
    archive = out_dir / f"{tree.name}.tar.gz"
    with tarfile.open(archive, "w:gz") as sdist:
        sdist.add(tree, arcname=tree.name)
    return archive


@pytest.fixture(scope="module")
def wheel_entries(built_distributions: tuple[Path, Path]) -> list[str]:
    with zipfile.ZipFile(built_distributions[1]) as wheel:
        return wheel.namelist()


@pytest.fixture(scope="module")
def sdist_entries(built_distributions: tuple[Path, Path]) -> list[str]:
    with tarfile.open(built_distributions[0]) as sdist:
        # Drop the leading "qdash_app-<version>/" directory.
        return [name.partition("/")[2] for name in sdist.getnames() if "/" in name]


def test_root_project_is_the_qdash_app_distribution() -> None:
    project = _pyproject()["project"]
    assert project["name"] == "qdash-app"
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


def test_the_root_project_is_the_only_server_project() -> None:
    """The images install the qdash wheel; no dependency project may come back beside it."""
    nested = sorted(
        path.relative_to(REPO_ROOT).as_posix()
        for path in (REPO_ROOT / "src").rglob("pyproject.toml")
    )
    assert nested == []
    members = _pyproject()["tool"]["uv"]["workspace"]["members"]
    assert not [member for member in members if member.startswith("src/")]


def test_root_dependencies_are_publishable() -> None:
    requirements = _requirements(_pyproject())
    names = {canonicalize_name(requirement.name) for requirement in requirements}
    assert "prefect" in names
    assert "prefect-client" not in names, "prefect already ships prefect-client's modules"
    extras = _pyproject()["project"]["optional-dependencies"].values()
    every = requirements + [Requirement(str(spec)) for specs in extras for spec in specs]
    direct = [str(requirement) for requirement in every if requirement.url is not None]
    assert not direct, f"a published distribution cannot require direct URLs: {direct}"


def test_the_plugin_sdk_floor_excludes_releases_with_the_older_task_contract() -> None:
    """qdash-plugin-sdk 1.12.2 ships API 1.2.0, which core and the plugins cannot run on."""
    [requirement] = [
        requirement
        for requirement in _requirements(_pyproject())
        if canonicalize_name(requirement.name) == "qdash-plugin-sdk"
    ]
    assert not requirement.specifier.contains("1.12.2")
    assert not requirement.specifier.contains("1.12.2b1")
    # The develop images build the next patch's betas before its release is tagged.
    for accepted in ("1.12.3b1", "1.12.3b1859", "1.12.3", "1.13.0"):
        assert requirement.specifier.contains(accepted), accepted


def test_wheel_ships_only_the_modules_qdash_owns(wheel_entries: list[str]) -> None:
    modules = [entry for entry in wheel_entries if ".dist-info/" not in entry]
    assert "qdash/__init__.py" not in modules, "qdash is a namespace package"
    for owned in OWNED_MODULES:
        assert any(entry.startswith(owned) for entry in modules), f"{owned} is missing"
    unexpected = [entry for entry in modules if not entry.startswith(OWNED_MODULES + RESOURCE_DIRS)]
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
    assert "qdash/common/plugins/catalog/plugins.json" in wheel_entries
    assert "qdash/common/plugins/catalog/schema.json" in wheel_entries
    assert "qdash/cli/main.py" in wheel_entries
    assert "qdash/cli/__main__.py" in wheel_entries
    assert "qdash/runtime/__main__.py" in wheel_entries
    (entry_points_file,) = [
        entry for entry in wheel_entries if entry.endswith(".dist-info/entry_points.txt")
    ]
    with zipfile.ZipFile(built_distributions[1]) as wheel:
        text = wheel.read(entry_points_file).decode("utf-8")
    assert "[console_scripts]" in text
    assert "qdash = qdash.cli.main:entrypoint" in text
    assert "qdash-app = qdash.cli.main:entrypoint" in text
    assert "[qdash.plugins]" not in text, "core registers no plugin of its own"


def test_only_the_qdash_app_distribution_declares_the_qdash_command() -> None:
    """``uvx qdash-app`` and ``uvx --from qdash-app qdash`` run the same command."""
    assert _pyproject()["project"]["scripts"] == {
        "qdash": "qdash.cli.main:entrypoint",
        "qdash-app": "qdash.cli.main:entrypoint",
    }
    for path in (*SDK_PROJECTS, "clients/python/pyproject.toml"):
        scripts = _pyproject(path)["project"].get("scripts", {})
        for command in ("qdash", "qdash-app"):
            assert command not in scripts, f"{path} must not install a competing {command}"


def test_sdist_carries_only_the_qdash_sources(sdist_entries: list[str]) -> None:
    assert {"pyproject.toml", "README.md", "LICENSE", "PKG-INFO"} <= set(sdist_entries)
    top_level = {entry.split("/", 1)[0] for entry in sdist_entries}
    assert not top_level & set(SDIST_EXCLUDED_DIRS), (
        f"the sdist ships repository directories: {sorted(top_level & set(SDIST_EXCLUDED_DIRS))}"
    )
    assert "src/qdash/__init__.py" not in sdist_entries
    for foreign in FOREIGN_MODULES:
        assert not any(entry.startswith(f"src/{foreign}") for entry in sdist_entries)


def test_wheel_bundles_the_default_configuration(wheel_entries: list[str]) -> None:
    prefix = "qdash/_resources/config/"
    bundled = sorted(
        entry.removeprefix(prefix) for entry in wheel_entries if entry.startswith(prefix)
    )
    topologies = sorted(
        path.relative_to(REPO_ROOT / "config").as_posix()
        for path in (REPO_ROOT / "config" / "domain" / "topologies").glob("*.yaml")
    )
    assert topologies
    assert bundled == sorted([*BUNDLED_CONFIG, *topologies])


def test_wheel_bundles_the_caddy_files_unchanged(
    built_distributions: tuple[Path, Path], wheel_entries: list[str]
) -> None:
    """The native server runs the Caddyfiles of the Docker image, byte for byte."""
    prefix = "qdash/_resources/caddy/"
    assert sorted(entry for entry in wheel_entries if entry.startswith(prefix)) == [
        f"{prefix}{name}" for name in BUNDLED_CADDY
    ]
    with zipfile.ZipFile(built_distributions[1]) as wheel:
        for name in BUNDLED_CADDY:
            source = REPO_ROOT / "config" / "caddy" / name
            assert wheel.read(f"{prefix}{name}") == source.read_bytes(), name


def test_wheel_leaves_deployment_configuration_out(wheel_entries: list[str]) -> None:
    for excluded in ("qubex-config", "caddy", "agent/profiles", "qubex", "task-knowledge"):
        leaked = [entry for entry in wheel_entries if f"/config/{excluded}/" in entry]
        assert not leaked, f"the wheel ships config/{excluded}: {leaked}"


def test_sdist_carries_the_configuration_and_the_build_hook(sdist_entries: list[str]) -> None:
    assert "hatch_build.py" in sdist_entries
    config = sorted(entry for entry in sdist_entries if entry.startswith("config/"))
    assert config == sorted(
        f"config/{name}"
        for name in [
            *BUNDLED_CONFIG,
            *(f"caddy/{name}" for name in BUNDLED_CADDY),
            *(
                path.relative_to(REPO_ROOT / "config").as_posix()
                for path in (REPO_ROOT / "config" / "domain" / "topologies").glob("*.yaml")
            ),
        ]
    )
    ui = [entry for entry in sdist_entries if entry.startswith("ui/")]
    assert all(entry.startswith("ui/dist/") for entry in ui), "only a UI build may ship"
    assert not any("node_modules" in entry for entry in sdist_entries)


def test_a_wheel_without_a_ui_build_skips_the_ui(sdist_tree: Path, tmp_path: Path) -> None:
    result = _build(_pack(sdist_tree, tmp_path / "src"), tmp_path, "--wheel")
    assert result.returncode == 0, result.stderr
    (wheel,) = tmp_path.glob("qdash_app-*.whl")
    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
    assert not any(name.startswith("qdash/web/") for name in names)
    assert "qdash/_resources/config/app/settings.yaml" in names


def test_a_required_ui_build_fails_without_ui_dist(sdist_tree: Path, tmp_path: Path) -> None:
    result = _build(_pack(sdist_tree, tmp_path / "src"), tmp_path, "--wheel", require_ui=True)
    assert result.returncode != 0
    assert "QDASH_REQUIRE_UI_BUILD is set" in result.stdout + result.stderr
    assert "bun run --cwd ui build" in result.stdout + result.stderr
    assert not list(tmp_path.glob("qdash_app-*.whl"))


def _add_unsafe_files(dist: Path) -> None:
    """Files that must never be published under qdash/web, whatever ui/dist holds."""
    (dist / ".env").write_text("SECRET=1", encoding="utf-8")
    (dist / ".DS_Store").write_bytes(b"")
    (dist / ".git").mkdir()
    (dist / ".git" / "config").write_text("[core]", encoding="utf-8")
    (dist / "assets" / ".hidden.js").write_text("", encoding="utf-8")
    (dist / "node_modules" / "pkg").mkdir(parents=True)
    (dist / "node_modules" / "pkg" / "index.js").write_text("", encoding="utf-8")
    (dist / "__pycache__").mkdir()
    (dist / "__pycache__" / "x.pyc").write_bytes(b"")
    # A link inside ui/dist: symbolic links are never bundled, wherever they point.
    (dist / "assets" / "alias.js").symlink_to("index-abc123.js")


def _hatch_build(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """Load hatch_build.py; a stand-in base class replaces hatchling when it is absent."""
    interface = "hatchling.builders.hooks.plugin.interface"
    if importlib.util.find_spec("hatchling") is None:
        stub = ModuleType(interface)
        stub.__dict__["BuildHookInterface"] = type("BuildHookInterface", (), {})
        monkeypatch.setitem(sys.modules, interface, stub)
    spec = importlib.util.spec_from_file_location("qdash_hatch_build", REPO_ROOT / "hatch_build.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_ui_files_skip_hidden_dependency_and_linked_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "secret.txt").write_text("secret", encoding="utf-8")
    dist = tmp_path / "root" / "ui" / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html>", encoding="utf-8")
    (dist / "assets" / "index-abc123.js").write_text("export {};", encoding="utf-8")
    _add_unsafe_files(dist)
    (dist / "leak.txt").symlink_to(tmp_path / "secret.txt")
    (dist / "linked").symlink_to(tmp_path, target_is_directory=True)

    files = _hatch_build(monkeypatch).ui_files(tmp_path / "root", required=True)

    assert files == ["assets/index-abc123.js", "index.html"]


def test_ui_files_refuse_a_linked_index(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "secret.html").write_text("secret", encoding="utf-8")
    dist = tmp_path / "root" / "ui" / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "assets" / "index-abc123.js").write_text("export {};", encoding="utf-8")
    (dist / "index.html").symlink_to(tmp_path / "secret.html")
    hatch_build = _hatch_build(monkeypatch)

    assert hatch_build.ui_files(tmp_path / "root", required=False) == []
    with pytest.raises(hatch_build.UIBuildMissingError):
        hatch_build.ui_files(tmp_path / "root", required=True)


def test_a_required_ui_build_bundles_ui_dist(sdist_tree: Path, tmp_path: Path) -> None:
    source = tmp_path / "tree" / sdist_tree.name
    shutil.copytree(sdist_tree, source)
    dist = source / "ui" / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html>", encoding="utf-8")
    (dist / "favicon.png").write_bytes(b"\x89PNG")
    (dist / "assets" / "index-abc123.js").write_text("export {};", encoding="utf-8")
    (dist / "assets" / "index-abc123.js.map").write_text("{}", encoding="utf-8")
    (dist / "assets" / "index-abc123.js.gz").write_bytes(b"")
    _add_unsafe_files(dist)
    out_dir = tmp_path / "out"

    result = _build(_pack(source, tmp_path / "src"), out_dir, "--wheel", require_ui=True)

    assert result.returncode == 0, result.stderr
    (wheel,) = out_dir.glob("qdash_app-*.whl")
    with zipfile.ZipFile(wheel) as archive:
        web = sorted(name for name in archive.namelist() if name.startswith("qdash/web/"))
    assert web == [
        "qdash/web/assets/index-abc123.js",
        "qdash/web/favicon.png",
        "qdash/web/index.html",
    ]
