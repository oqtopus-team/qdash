"""Check the emulator overlays over the root compose.yaml and over deploy/compose.yaml.

Each overlay is written in plugins/qdash-<name>/deploy/compose.yaml, for the root compose.yaml, and
copied to deploy/compose.<name>.yaml, the only file a user downloads next to compose.yaml
(deploy/README.md). Every test runs both layouts. The overlay pulls the API with the
plugin's base package and the backend's worker as published images, makes the backend the
default, and gives every QDash service that reads plugins.yaml an inline configuration, which
puts the backend on the worker's pool. These tests need the Docker Compose CLI and skip without
it.
"""

import json
import os
import shutil
import subprocess
import tomllib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from qdash.common.config.loader import ConfigLoader

REPO_ROOT = Path(__file__).resolve().parents[2]
DEPLOY_DIR = REPO_ROOT / "deploy"
# layout name -> the directory Compose runs in, and the overlay's path there
LAYOUTS = {
    "canonical": (REPO_ROOT, "plugins/qdash-{overlay}-emulator/deploy/compose.yaml"),
    "standalone": (DEPLOY_DIR, "compose.{overlay}-emulator.yaml"),
}
OVERRIDE_DIR = "/app/emulator-config"
PLUGINS_TARGET = f"{OVERRIDE_DIR}/app/plugins.yaml"

# overlay name -> (backend, worker service, work pool, plugin directory)
OVERLAYS = {
    "qibocal": ("qibocal_emulator", "qibocal-worker", "qibocal-pool", "qdash-qibocal-emulator"),
    "tergite": ("tergite_emulator", "tergite-worker", "tergite-pool", "qdash-tergite-emulator"),
}


@pytest.fixture(params=sorted(LAYOUTS))
def layout(request: pytest.FixtureRequest) -> str:
    return str(request.param)


def render(layout: str, overlay: str, **variables: str) -> dict[str, Any]:
    """Render the layout's compose.yaml with an overlay and .env.example, as the READMEs run it."""
    if shutil.which("docker") is None:
        pytest.skip("Docker Compose CLI is not installed")
    directory, path = LAYOUTS[layout]
    command = ["docker", "compose", "-f", "compose.yaml", "-f", path.format(overlay=overlay)]
    command += ["--env-file", ".env.example"]
    command += ["config", "--format", "json"]
    # Keep the caller's shell variables (QDASH_VERSION, COMPOSE_FILE and so on) out of it.
    environment = {
        key: value
        for key, value in os.environ.items()
        if key in {"PATH", "HOME"} or key.startswith("DOCKER_")
    }
    environment.update(variables)
    result = subprocess.run(  # noqa: S603
        command, capture_output=True, check=False, cwd=directory, env=environment, text=True
    )
    assert result.returncode == 0, result.stderr
    assert "variable is not set" not in result.stderr, result.stderr
    compose: dict[str, Any] = json.loads(result.stdout)
    return compose


def _inline_plugins(compose: dict[str, Any], service: dict[str, Any]) -> str:
    """The content of the one config the service mounts as the override plugins.yaml."""
    [mount] = service["configs"]
    assert mount["target"] == PLUGINS_TARGET
    content = compose["configs"][mount["source"]]["content"]
    assert isinstance(content, str)
    return content


@pytest.fixture
def config_loader() -> Iterator[type[ConfigLoader]]:
    ConfigLoader.clear_cache()
    yield ConfigLoader
    ConfigLoader.clear_cache()


@pytest.mark.parametrize("overlay", sorted(OVERLAYS))
def test_overlay_pulls_the_published_api_and_worker_images(layout: str, overlay: str) -> None:
    _backend, worker, _pool, plugin_dir = OVERLAYS[overlay]
    services = render(layout, overlay)["services"]

    assert services["api"]["image"] == f"ghcr.io/oqtopus-team/{plugin_dir}-api:latest"
    assert services[worker]["image"] == f"ghcr.io/oqtopus-team/{plugin_dir}-worker:latest"
    # Nothing is built, so the overlay works without a checkout of plugins/.
    for name, service in services.items():
        assert "build" not in service, name
        assert service.get("pull_policy") != "build", name
    # The main worker keeps the published image; it does not run the backend's tasks.
    assert services["user-flow-worker"]["image"].startswith("ghcr.io/oqtopus-team/qdash-workflow:")


@pytest.mark.parametrize("overlay", sorted(OVERLAYS))
def test_overlay_images_follow_the_stack_registry_and_version(layout: str, overlay: str) -> None:
    _backend, worker, _pool, plugin_dir = OVERLAYS[overlay]
    services = render(
        layout, overlay, QDASH_IMAGE_REGISTRY="registry.example/qdash", QDASH_VERSION="beta"
    )["services"]

    assert services["api"]["image"] == f"registry.example/qdash/{plugin_dir}-api:beta"
    assert services[worker]["image"] == f"registry.example/qdash/{plugin_dir}-worker:beta"
    assert services["caddy"]["image"] == "registry.example/qdash/qdash-ui:beta"


def test_only_the_tergite_worker_is_pinned_to_amd64(layout: str) -> None:
    for overlay, (_backend, worker, _pool, _plugin_dir) in OVERLAYS.items():
        services = render(layout, overlay)["services"]
        expected = "linux/amd64" if overlay == "tergite" else None
        assert services[worker].get("platform") == expected, overlay
        assert services["api"].get("platform") is None, overlay


@pytest.mark.parametrize("overlay", sorted(OVERLAYS))
def test_overlay_worker_matches_the_main_worker(layout: str, overlay: str) -> None:
    _backend, worker, _pool, _plugin_dir = OVERLAYS[overlay]
    compose = render(layout, overlay)
    services = compose["services"]
    main, emulator = services["user-flow-worker"], services[worker]

    assert emulator["depends_on"] == main["depends_on"]
    assert emulator["networks"] == main["networks"]
    assert emulator.get("command") is None
    assert emulator["environment"] == main["environment"]
    assert _inline_plugins(compose, emulator) == _inline_plugins(compose, main)
    targets = {volume["target"]: volume["source"] for volume in main["volumes"]}
    own = {volume["target"]: volume["source"] for volume in emulator["volumes"]}
    assert own.keys() == targets.keys()
    # Its own logs; everything else is the main worker's data and configuration.
    own_logs = own.pop("/app/logs")
    assert own_logs == f"{worker}-logs"
    targets.pop("/app/logs")
    assert own == targets


@pytest.mark.parametrize("overlay", sorted(OVERLAYS))
def test_overlay_mounts_plugins_yaml_outside_the_read_only_config_mount(
    layout: str, overlay: str
) -> None:
    _backend, worker, _pool, _plugin_dir = OVERLAYS[overlay]
    compose = render(layout, overlay)

    for name in ("api", "user-flow-worker", worker):
        service = compose["services"][name]
        assert service["environment"]["QDASH_CONFIG_OVERRIDE_DIR"] == OVERRIDE_DIR
        _inline_plugins(compose, service)
        # Docker cannot create a config's mount point inside the read-only ./config.d mount.
        read_only = [volume["target"] for volume in service["volumes"] if volume.get("read_only")]
        assert not any(PLUGINS_TARGET.startswith(f"{target}/") for target in read_only), name


@pytest.mark.parametrize("overlay", sorted(OVERLAYS))
def test_overlay_makes_the_backend_default_on_its_own_pool(
    layout: str,
    overlay: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    config_loader: type[ConfigLoader],
) -> None:
    backend, worker, pool, plugin_dir = OVERLAYS[overlay]
    compose = render(layout, overlay)
    for name in ("api", "user-flow-worker", worker):
        assert compose["services"][name]["environment"]["DEFAULT_BACKEND"] == backend

    content = _inline_plugins(compose, compose["services"]["api"])
    plugins = yaml.safe_load(content)
    assert plugins["default_backend"] == backend
    assert set(plugins["backends"]) == {backend}

    # QDash's loader merges the inline file over the repository's plugins.yaml, as in the image.
    override = tmp_path / "emulator-config"
    (override / "app").mkdir(parents=True)
    (override / "app" / "plugins.yaml").write_text(content, encoding="utf-8")
    monkeypatch.setenv("QDASH_CONFIG_DIR", str(REPO_ROOT / "config"))
    monkeypatch.setenv("QDASH_CONFIG_OVERRIDE_DIR", str(override))
    loaded = config_loader.load_plugins()
    assert loaded["default_backend"] == backend
    assert loaded["backends"][backend]["work_pool"] == pool
    assert loaded["backends"][backend]["tasks"] == plugins["backends"][backend]["tasks"]
    assert "qubex" in loaded["backends"]

    # The worker image serves the same pool the configuration names.
    dockerfile = (REPO_ROOT / "plugins" / plugin_dir / "Dockerfile").read_text(encoding="utf-8")
    assert f"QDASH_WORK_POOL={pool}" in dockerfile
    assert 'uv pip install "/tmp/plugin[worker]"' in dockerfile


@pytest.mark.parametrize("overlay", sorted(OVERLAYS))
def test_overlay_api_base_package_installs_without_the_worker_extra(overlay: str) -> None:
    """The API image runs Python 3.11 and installs the plugin with --no-deps."""
    _backend, _worker, _pool, plugin_dir = OVERLAYS[overlay]
    pyproject = REPO_ROOT / "plugins" / plugin_dir / "pyproject.toml"
    project = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]
    allowed = {"numpy", "qdash-plugin-sdk", "typing-extensions"}
    names = {dep.split(">")[0].split("<")[0].split("=")[0] for dep in project["dependencies"]}
    assert names <= allowed
    assert "worker" in project["optional-dependencies"]
