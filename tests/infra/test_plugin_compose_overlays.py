"""Check every backend overlay, plugins/qdash-<name>/deploy/compose.yaml, with Docker Compose.

An overlay layers over the root compose.yaml from the repository root, with or without
deploy/compose.build.yaml in between. The published ones also run from a directory that holds only
the files a user downloads, under the name of their copy in deploy/. The rendering tests need the
Docker Compose CLI and skip without it.
"""

import json
import os
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
DEPLOY_DIR = REPO_ROOT / "deploy"
BUILD_FILE = "deploy/compose.build.yaml"


@dataclass(frozen=True)
class Overlay:
    """What one overlay adds to the stack, and the variables it cannot render without."""

    backend: str
    worker: str
    pool: str
    api_image: str
    worker_image: str
    base_python: str
    override_dir: str
    published: bool = True
    platform: str | None = None
    required: dict[str, str] = field(default_factory=dict)


REGISTRY = "ghcr.io/oqtopus-team"
OVERLAYS = {
    "qm": Overlay(
        backend="qm",
        worker="qm-worker",
        pool="qm-pool",
        api_image=f"{REGISTRY}/qdash-qm-api:latest",
        worker_image=f"{REGISTRY}/qdash-qm-worker:latest",
        base_python="py312",
        override_dir="/app/qm-config",
        required={"QM_HOST": "qop.example", "QM_CLUSTER_NAME": "lab", "QM_STATE_DIR": "/srv/quam"},
    ),
    "qibocal-emulator": Overlay(
        backend="qibocal_emulator",
        worker="qibocal-worker",
        pool="qibocal-pool",
        api_image=f"{REGISTRY}/qdash-qibocal-emulator-api:latest",
        worker_image=f"{REGISTRY}/qdash-qibocal-emulator-worker:latest",
        base_python="py312",
        override_dir="/app/emulator-config",
    ),
    "tergite-emulator": Overlay(
        backend="tergite_emulator",
        worker="tergite-worker",
        pool="tergite-pool",
        api_image=f"{REGISTRY}/qdash-tergite-emulator-api:latest",
        worker_image=f"{REGISTRY}/qdash-tergite-emulator-worker:latest",
        base_python="py313",
        override_dir="/app/emulator-config",
        platform="linux/amd64",
    ),
    "laboneq": Overlay(
        backend="laboneq",
        worker="laboneq-worker",
        pool="laboneq-pool",
        api_image="qdash-laboneq-api:latest",
        worker_image="qdash-laboneq-worker:latest",
        base_python="py312",
        override_dir="/app/laboneq-config",
        published=False,
    ),
    "qblox": Overlay(
        backend="qblox",
        worker="qblox-worker",
        pool="qblox-pool",
        api_image="qdash-qblox-api:local",
        worker_image="qdash-qblox-worker:local",
        base_python="py312",
        override_dir="/app/qblox-config",
        published=False,
        required={"QBLOX_MODE": "dummy"},
    ),
}
PUBLISHED = sorted(name for name, overlay in OVERLAYS.items() if overlay.published)
BUILT = sorted(name for name, overlay in OVERLAYS.items() if not overlay.published)
REQUIRED = [
    (name, variable) for name, overlay in sorted(OVERLAYS.items()) for variable in overlay.required
]
INLINE = sorted(set(OVERLAYS) - {"laboneq"})


def canonical(name: str) -> str:
    return f"plugins/qdash-{name}/deploy/compose.yaml"


def compose_config(
    directory: Path, files: list[str], variables: dict[str, str]
) -> subprocess.CompletedProcess[str]:
    """Run ``docker compose config`` in ``directory`` with its .env.example."""
    if shutil.which("docker") is None:
        pytest.skip("Docker Compose CLI is not installed")
    command = ["docker", "compose", "--env-file", ".env.example"]
    command += [part for name in files for part in ("-f", name)]
    # Keep the caller's shell variables (QDASH_VERSION, COMPOSE_FILE and so on) out of it.
    environment = {
        key: value
        for key, value in os.environ.items()
        if key in {"PATH", "HOME"} or key.startswith("DOCKER_")
    }
    return subprocess.run(  # noqa: S603
        [*command, "config", "--format", "json"],
        capture_output=True,
        check=False,
        cwd=directory,
        env=environment | variables,
        text=True,
    )


def render(
    name: str,
    *,
    build: bool = False,
    directory: Path = REPO_ROOT,
    file: str | None = None,
    **variables: str,
) -> dict[str, Any]:
    """The stack with one overlay, by default from the repository root."""
    files = ["compose.yaml", *([BUILD_FILE] if build else []), file or canonical(name)]
    result = compose_config(directory, files, OVERLAYS[name].required | variables)
    assert result.returncode == 0, result.stderr
    assert "variable is not set" not in result.stderr, result.stderr
    compose: dict[str, Any] = json.loads(result.stdout)
    return compose


def mounts(service: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {volume["target"]: volume for volume in service["volumes"]}


def inline_plugins(compose: dict[str, Any], name: str, service: str) -> dict[str, Any]:
    """The plugins.yaml an overlay with an inline configuration gives ``service``."""
    [mount] = compose["services"][service]["configs"]
    assert mount["target"] == f"{OVERLAYS[name].override_dir}/app/plugins.yaml"
    plugins: dict[str, Any] = yaml.safe_load(compose["configs"][mount["source"]]["content"])
    return plugins


def test_every_plugin_overlay_is_covered() -> None:
    found = {path.parts[-3] for path in REPO_ROOT.glob("plugins/*/deploy/compose.yaml")}
    assert found == {f"qdash-{name}" for name in OVERLAYS}


def test_deploy_holds_exactly_the_published_overlays() -> None:
    shipped = {path.name for path in DEPLOY_DIR.glob("compose.*.yaml")} - {"compose.build.yaml"}
    assert shipped == {"compose.mcp-access.yaml", *(f"compose.{name}.yaml" for name in PUBLISHED)}


@pytest.mark.parametrize("name", PUBLISHED)
def test_the_deploy_copy_is_identical_to_the_plugin_overlay(name: str) -> None:
    copy = DEPLOY_DIR / f"compose.{name}.yaml"
    assert copy.read_bytes() == (REPO_ROOT / canonical(name)).read_bytes(), (
        f"{canonical(name)} is the source: run `./scripts/generate.sh generate-deploy-bundle`"
    )


@pytest.mark.parametrize("build", [False, True], ids=["images", "source"])
@pytest.mark.parametrize("name", sorted(OVERLAYS))
def test_an_overlay_runs_its_own_images_on_its_own_pool(name: str, *, build: bool) -> None:
    overlay = OVERLAYS[name]
    services = render(name, build=build)["services"]
    api, worker = services["api"], services[overlay.worker]

    assert api["image"] == overlay.api_image
    assert worker["image"] == overlay.worker_image
    assert worker.get("platform") == overlay.platform
    assert api.get("platform") is None
    for service in ("api", "user-flow-worker", overlay.worker):
        environment = services[service]["environment"]
        assert environment["DEFAULT_BACKEND"] == overlay.backend, service
        assert environment["QDASH_CONFIG_OVERRIDE_DIR"] == overlay.override_dir, service
    dockerfile = (REPO_ROOT / f"plugins/qdash-{name}/Dockerfile").read_text(encoding="utf-8")
    assert f"QDASH_WORK_POOL={overlay.pool}" in dockerfile
    assert f"qdash-worker-base-{overlay.base_python}:latest" in dockerfile


@pytest.mark.parametrize("build", [False, True], ids=["images", "source"])
@pytest.mark.parametrize("name", PUBLISHED)
def test_a_published_overlay_leaves_no_build_on_its_services(name: str, *, build: bool) -> None:
    """An image alone would keep the api build and pull policy of deploy/compose.build.yaml."""
    services = render(name, build=build)["services"]
    for service in ("api", OVERLAYS[name].worker):
        assert "build" not in services[service], service
        assert "pull_policy" not in services[service], service


@pytest.mark.parametrize("build", [False, True], ids=["images", "source"])
@pytest.mark.parametrize("name", BUILT)
def test_a_local_overlay_builds_the_plugin_images(name: str, *, build: bool) -> None:
    services = render(name, build=build)["services"]
    context = str(REPO_ROOT / f"plugins/qdash-{name}")
    api, worker = services["api"], services[OVERLAYS[name].worker]

    # Exactly these keys: no target or argument of the vanilla API build is left.
    assert api["build"] == {
        "context": context,
        "dockerfile": "Dockerfile.api",
        "args": {"QDASH_API_IMAGE": f"{REGISTRY}/qdash-api:latest"},
    }
    assert api["pull_policy"] == "build"
    assert worker["build"]["context"] == context
    assert worker["build"]["dockerfile"] == "Dockerfile"
    assert "target" not in worker["build"]
    base = f"{REGISTRY}/qdash-worker-base-{OVERLAYS[name].base_python}:latest"
    assert worker["build"]["args"]["QDASH_WORKER_BASE"] == base
    assert worker["pull_policy"] == "build"


@pytest.mark.parametrize("name", sorted(OVERLAYS))
def test_the_main_worker_keeps_its_image_or_build(name: str) -> None:
    published = render(name)["services"]["user-flow-worker"]
    assert published["image"] == f"{REGISTRY}/qdash-workflow:latest"
    assert "build" not in published

    built = render(name, build=True)["services"]["user-flow-worker"]
    assert built["image"] == "qdash-workflow:local"
    assert built["build"]["context"] == str(REPO_ROOT)
    assert built["build"]["target"] == "worker"
    assert built["pull_policy"] == "build"
    assert "/root/.config/quelware-client" in mounts(built)


@pytest.mark.parametrize("name", sorted(OVERLAYS))
def test_the_backend_worker_has_the_main_worker_s_data_and_dependencies(name: str) -> None:
    services = render(name)["services"]
    main, worker = services["user-flow-worker"], services[OVERLAYS[name].worker]

    assert worker["environment"] == main["environment"]
    assert worker["depends_on"] == main["depends_on"]
    assert worker["networks"] == main["networks"]
    shared, own = mounts(main), mounts(worker)
    own_logs = own.pop("/app/logs")
    assert own_logs["source"] == f"{OVERLAYS[name].worker}-logs"
    shared.pop("/app/logs")
    assert {target: own[target]["source"] for target in shared} == {
        target: volume["source"] for target, volume in shared.items()
    }


@pytest.mark.parametrize("name", PUBLISHED)
def test_a_published_overlay_follows_the_registry_and_version(name: str) -> None:
    services = render(name, QDASH_IMAGE_REGISTRY="registry.example/q", QDASH_VERSION="beta")[
        "services"
    ]
    assert services["api"]["image"] == f"registry.example/q/qdash-{name}-api:beta"
    worker = services[OVERLAYS[name].worker]
    assert worker["image"] == f"registry.example/q/qdash-{name}-worker:beta"


@pytest.mark.parametrize("name", BUILT)
def test_a_local_overlay_builds_on_the_selected_registry_and_version(name: str) -> None:
    services = render(name, QDASH_IMAGE_REGISTRY="registry.example/q", QDASH_VERSION="beta")[
        "services"
    ]
    api_args = services["api"]["build"]["args"]
    assert api_args["QDASH_API_IMAGE"] == "registry.example/q/qdash-api:beta"
    worker_args = services[OVERLAYS[name].worker]["build"]["args"]
    assert worker_args["QDASH_WORKER_BASE"] == "registry.example/q/qdash-worker-base-py312:beta"


@pytest.mark.parametrize("name", PUBLISHED)
def test_a_published_overlay_runs_from_a_directory_of_downloads(name: str, tmp_path: Path) -> None:
    file = f"compose.{name}.yaml"
    for source in ("compose.yaml", ".env.example", file):
        shutil.copy(DEPLOY_DIR / source, tmp_path)
    overlay = OVERLAYS[name]
    services = render(name, directory=tmp_path, file=file)["services"]

    assert services["api"]["image"] == overlay.api_image
    assert services[overlay.worker]["image"] == overlay.worker_image
    for service, spec in services.items():
        assert "build" not in spec, service
        assert spec.get("pull_policy") != "build", service
    # Relative paths, those the worker inherits included, stay in the directory.
    calib = mounts(services[overlay.worker])["/app/calib_data"]["source"]
    assert Path(calib).resolve() == (tmp_path / "data/calib").resolve()
    assert str(REPO_ROOT) not in json.dumps(services)


@pytest.mark.parametrize(("name", "variable"), REQUIRED)
def test_a_missing_required_setting_stops_compose(name: str, variable: str) -> None:
    variables = {key: value for key, value in OVERLAYS[name].required.items() if key != variable}
    result = compose_config(REPO_ROOT, ["compose.yaml", canonical(name)], variables)
    assert result.returncode != 0
    assert f"set {variable} to" in result.stderr


@pytest.mark.parametrize("name", INLINE)
def test_the_inline_configuration_replaces_the_site_overrides(name: str) -> None:
    """Only LabOne Q merges ./config.d; with the others QDash reads this file alone."""
    overlay = OVERLAYS[name]
    compose = render(name)
    for service in ("api", "user-flow-worker", overlay.worker):
        plugins = inline_plugins(compose, name, service)
        assert plugins["default_backend"] == overlay.backend
        assert plugins["backends"][overlay.backend]["work_pool"] == overlay.pool
        # Nothing but the inline file is mounted in the override directory.
        targets = mounts(compose["services"][service])
        assert not any(target.startswith(overlay.override_dir) for target in targets)


def test_qm_reads_the_cluster_and_the_quam_state_from_its_settings() -> None:
    compose = render("qm", QM_STATE_DIR="./quam_state")
    options = inline_plugins(compose, "qm", "qm-worker")["backends"]["qm"]["options"]
    assert options["host"] == "qop.example"
    assert options["cluster_name"] == "lab"
    state = mounts(compose["services"]["qm-worker"])["/quam_state"]
    assert state["source"] == str(REPO_ROOT / "quam_state")
    assert state["read_only"] is True


@pytest.mark.parametrize("mode", ["dummy", "hardware"])
def test_qblox_takes_its_mode_and_device_files_from_its_settings(mode: str) -> None:
    compose = render("qblox", QBLOX_MODE=mode, QBLOX_CONFIG_DIR="/srv/qblox/lab-a")
    options = inline_plugins(compose, "qblox", "qblox-worker")["backends"]["qblox"]["options"]
    assert options["mode"] == mode
    worker = mounts(compose["services"]["qblox-worker"])
    assert worker["/qblox-config"]["source"] == "/srv/qblox/lab-a"
    assert worker["/qblox-config"]["read_only"] is True
    assert worker["/qblox-output"]["source"] == "qblox-worker-output"


def test_qblox_mounts_the_checkout_s_dummy_files_by_default() -> None:
    worker = mounts(render("qblox")["services"]["qblox-worker"])
    source = Path(worker["/qblox-config"]["source"])
    assert source == REPO_ROOT / "plugins/qdash-qblox/src/qdash_qblox/configs/dummy"
    assert (source / "hardware_config.json").is_file()


def test_laboneq_merges_the_site_overrides_before_the_services_start() -> None:
    compose = render("laboneq")
    services = compose["services"]
    init = services["laboneq-config"]

    assert init["image"] == services["api"]["image"]
    assert init["build"] == services["api"]["build"]
    assert mounts(init)["/app/config.d"]["source"] == str(REPO_ROOT / "config.d")
    assert mounts(init)["/app/laboneq-config"]["source"] == "laboneq-config"
    plugins = Path(compose["configs"]["laboneq-plugins"]["file"])
    assert plugins == REPO_ROOT / "plugins/qdash-laboneq/examples/emulation/plugins.yaml"
    assert plugins.is_file()
    for service in ("api", "user-flow-worker", "laboneq-worker"):
        ready = services[service]["depends_on"]["laboneq-config"]
        assert ready["condition"] == "service_completed_successfully", service
        combined = mounts(services[service])["/app/laboneq-config"]
        assert (combined["source"], combined["read_only"]) == ("laboneq-config", True), service
    # The other dependencies are kept.
    assert {"mongo", "prefect-server", "metric-runner"} <= services["api"]["depends_on"].keys()
    assert {"api", "prefect-server"} <= services["laboneq-worker"]["depends_on"].keys()


def test_laboneq_takes_its_device_files_locks_and_options_from_its_settings() -> None:
    default = mounts(render("laboneq")["services"]["laboneq-worker"])
    examples = REPO_ROOT / "plugins/qdash-laboneq/examples/hardware"
    assert default["/laboneq_config"]["source"] == str(examples)
    assert (examples / "device_setup.yaml").is_file()
    assert default["/laboneq_exports"]["source"] == "laboneq-exports"
    assert default["/laboneq_locks"]["source"] == "laboneq-locks"

    compose = render(
        "laboneq",
        LABONEQ_CONFIG_DIR="/srv/laboneq",
        LABONEQ_LOCK_DIR="/srv/locks",
        LABONEQ_PLUGINS="/srv/laboneq/plugins.yaml",
    )
    custom = mounts(compose["services"]["laboneq-worker"])
    assert custom["/laboneq_config"]["source"] == "/srv/laboneq"
    assert custom["/laboneq_config"]["read_only"] is True
    assert custom["/laboneq_locks"]["source"] == "/srv/locks"
    assert compose["configs"]["laboneq-plugins"]["file"] == "/srv/laboneq/plugins.yaml"


@pytest.mark.parametrize("backend", ["qubex", "qubex_emulator"])
def test_qubex_and_its_emulator_need_no_overlay(backend: str) -> None:
    """The source build bakes the emulator in when DEFAULT_BACKEND selects it."""
    variables = {"DEFAULT_BACKEND": backend}
    result = compose_config(REPO_ROOT, ["compose.yaml", BUILD_FILE], variables)
    assert result.returncode == 0, result.stderr
    services = json.loads(result.stdout)["services"]
    for service in ("api", "user-flow-worker"):
        assert services[service]["environment"]["DEFAULT_BACKEND"] == backend
        assert services[service]["build"]["args"]["QDASH_DEFAULT_BACKEND"] == backend
    assert not services.keys() & {overlay.worker for overlay in OVERLAYS.values()}


@pytest.mark.parametrize("wheel", ["", "1.13.0+local"], ids=["derived", "wheel-version"])
@pytest.mark.parametrize("tag", ["beta", "latest", "1.13.0"])
@pytest.mark.parametrize("name", sorted(OVERLAYS))
def test_the_image_tag_and_the_wheel_version_stay_apart(name: str, tag: str, wheel: str) -> None:
    """beta is no PEP 440 version, and 1.13.0+local is no image tag."""
    overlay = OVERLAYS[name]
    services = render(name, build=True, QDASH_VERSION=tag, QDASH_WHEEL_VERSION=wheel)["services"]

    main = services["user-flow-worker"]
    assert main["build"]["args"]["QDASH_VERSION"] == wheel
    assert main["image"] == "qdash-workflow:local"
    api, worker = services["api"], services[overlay.worker]
    if overlay.published:
        assert api["image"] == f"{REGISTRY}/qdash-{name}-api:{tag}"
        assert worker["image"] == f"{REGISTRY}/qdash-{name}-worker:{tag}"
    else:
        assert api["build"]["args"] == {"QDASH_API_IMAGE": f"{REGISTRY}/qdash-api:{tag}"}
        base = f"{REGISTRY}/qdash-worker-base-{overlay.base_python}:{tag}"
        assert worker["build"]["args"]["QDASH_WORKER_BASE"] == base
        assert "QDASH_VERSION" not in worker["build"]["args"]
    assert not [spec["image"] for spec in services.values() if "+" in spec["image"]]
