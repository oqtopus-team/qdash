"""Check the emulator overlays of deploy/compose.yaml (deploy/README.md).

Each overlay builds an API with the plugin's base package and the backend's worker from the
plugin source, makes the backend the default, and points every QDash service that reads
plugins.yaml at its override directory, which puts the backend on the worker's pool.
These tests need the Docker Compose CLI and skip without it.
"""

import json
import os
import shutil
import subprocess
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
DEPLOY_DIR = REPO_ROOT / "deploy"

# overlay name -> (backend, worker service, work pool, plugin directory, worker base image)
OVERLAYS = {
    "qibocal": (
        "qibocal_emulator",
        "qibocal-worker",
        "qibocal-pool",
        "qdash-qibocal-emulator",
        "qdash-worker-base-py312",
    ),
    "tergite": (
        "tergite_emulator",
        "tergite-worker",
        "tergite-pool",
        "qdash-tergite-emulator",
        "qdash-worker-base-py313",
    ),
}


def render(overlay: str) -> dict[str, Any]:
    """Render deploy/compose.yaml with an overlay and .env.example, as the README runs it."""
    if shutil.which("docker") is None:
        pytest.skip("Docker Compose CLI is not installed")
    command = ["docker", "compose", "-f", str(DEPLOY_DIR / "compose.yaml")]
    command += ["-f", str(DEPLOY_DIR / f"compose.{overlay}-emulator.yaml")]
    command += ["--env-file", str(DEPLOY_DIR / ".env.example")]
    command += ["config", "--format", "json"]
    # Keep the caller's shell variables (QDASH_VERSION, COMPOSE_FILE and so on) out of it.
    environment = {
        key: value
        for key, value in os.environ.items()
        if key in {"PATH", "HOME"} or key.startswith("DOCKER_")
    }
    result = subprocess.run(  # noqa: S603
        command, capture_output=True, check=False, cwd=DEPLOY_DIR, env=environment, text=True
    )
    assert result.returncode == 0, result.stderr
    assert "variable is not set" not in result.stderr, result.stderr
    compose: dict[str, Any] = json.loads(result.stdout)
    return compose


def _config_override_source(service: dict[str, Any]) -> str:
    [mount] = [volume for volume in service["volumes"] if volume["target"] == "/app/config.d"]
    assert mount["read_only"] is True
    source = mount["source"]
    assert isinstance(source, str)
    return source


@pytest.mark.parametrize("overlay", sorted(OVERLAYS))
def test_overlay_builds_the_api_and_worker_from_the_plugin(overlay: str) -> None:
    _backend, worker, _pool, plugin_dir, worker_base = OVERLAYS[overlay]
    services = render(overlay)["services"]
    plugin_source = str(REPO_ROOT / "plugins" / plugin_dir)

    api = services["api"]["build"]
    assert api["context"] == plugin_source
    assert api["args"]["QDASH_API_IMAGE"] == "ghcr.io/oqtopus-team/qdash-api:latest"
    # The base package only: the backend extra would pull its runtime into the API.
    assert "--no-deps /tmp/plugin " in api["dockerfile_inline"]
    assert "[backend]" not in api["dockerfile_inline"]

    build = services[worker]["build"]
    assert build["context"] == plugin_source
    assert build["dockerfile"] == "Dockerfile"
    assert build["args"]["QDASH_WORKER_BASE"] == f"ghcr.io/oqtopus-team/{worker_base}:latest"
    for name in ("api", worker):
        assert services[name]["pull_policy"] == "build"
        assert services[name]["image"].endswith(":local")
    # The main worker keeps the published image; it does not run the backend's tasks.
    assert services["user-flow-worker"]["image"].startswith("ghcr.io/oqtopus-team/qdash-workflow:")


@pytest.mark.parametrize("overlay", sorted(OVERLAYS))
def test_overlay_worker_matches_the_main_worker(overlay: str) -> None:
    _backend, worker, _pool, _plugin_dir, _base = OVERLAYS[overlay]
    services = render(overlay)["services"]
    main, emulator = services["user-flow-worker"], services[worker]

    assert emulator["depends_on"] == main["depends_on"]
    assert emulator["networks"] == main["networks"]
    assert emulator.get("command") is None
    assert emulator["environment"] == main["environment"]
    targets = {volume["target"]: volume["source"] for volume in main["volumes"]}
    own = {volume["target"]: volume["source"] for volume in emulator["volumes"]}
    assert own.keys() == targets.keys()
    # Its own logs; everything else is the main worker's data and configuration.
    assert own.pop("/app/logs") == f"{worker}-logs"
    targets.pop("/app/logs")
    assert own == targets


@pytest.mark.parametrize("overlay", sorted(OVERLAYS))
def test_overlay_makes_the_backend_default_on_its_own_pool(overlay: str) -> None:
    backend, worker, pool, plugin_dir, _base = OVERLAYS[overlay]
    services = render(overlay)["services"]
    override_dir = DEPLOY_DIR / "emulators" / overlay

    for name in ("api", "user-flow-worker", worker):
        assert services[name]["environment"]["DEFAULT_BACKEND"] == backend
        assert _config_override_source(services[name]) == str(override_dir)

    plugins = yaml.safe_load((override_dir / "app" / "plugins.yaml").read_text(encoding="utf-8"))
    assert plugins["default_backend"] == backend
    assert set(plugins["backends"]) == {backend}
    assert plugins["backends"][backend]["work_pool"] == pool

    # The worker image serves the same pool the configuration names.
    dockerfile = (REPO_ROOT / "plugins" / plugin_dir / "Dockerfile").read_text(encoding="utf-8")
    assert f"QDASH_WORK_POOL={pool}" in dockerfile
    assert 'uv pip install "/tmp/plugin[backend]"' in dockerfile


@pytest.mark.parametrize("overlay", sorted(OVERLAYS))
def test_overlay_api_base_package_installs_without_the_backend_extra(overlay: str) -> None:
    """The API image runs Python 3.11 and installs the plugin with --no-deps."""
    _backend, _worker, _pool, plugin_dir, _base = OVERLAYS[overlay]
    pyproject = REPO_ROOT / "plugins" / plugin_dir / "pyproject.toml"
    project = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]
    allowed = {"numpy", "qdash-plugin-sdk", "typing-extensions"}
    names = {dep.split(">")[0].split("<")[0].split("=")[0] for dep in project["dependencies"]}
    assert names <= allowed
    assert "backend" in project["optional-dependencies"]
