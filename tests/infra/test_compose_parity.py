"""Check that the canonical, source-build, and deploy stacks stay interchangeable.

compose.yaml is the canonical topology of published images. `mise run deploy-local` layers
deploy/compose.build.yaml over it to build from source, and
`docker compose --project-directory . -f deploy/compose.yaml` runs the published images. All read
the same .env, so switching between them must keep the same Compose project, services, host
data directories, configuration overrides, runtime environment, health checks, and sandboxing.
These tests need the Docker Compose CLI and skip without it.
"""

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

# The module-scoped render must stay in one worker process.
pytestmark = pytest.mark.xdist_group("compose_parity")

REPO_ROOT = Path(__file__).resolve().parents[2]
ROOT_COMPOSE = REPO_ROOT / "compose.yaml"
BUILD_COMPOSE = REPO_ROOT / "deploy" / "compose.build.yaml"
DEPLOY_COMPOSE = REPO_ROOT / "deploy" / "compose.yaml"
STACKS = {
    "canonical": (ROOT_COMPOSE,),
    "source": (ROOT_COMPOSE, BUILD_COMPOSE),
    "deploy": (DEPLOY_COMPOSE,),
}
IMAGE_STACKS = ("canonical", "deploy")
ENV_EXAMPLE = REPO_ROOT / ".env.example"

ALL_PROFILES = ("agent", "tunnel")
# Mount targets holding host data or host configuration, by the services that mount them.
SHARED_MOUNTS = {
    "/data/db": {"mongo"},
    "/var/lib/postgresql/data": {"postgres"},
    "/app/calib_data": {"api", "user-flow-worker"},
    "/app/config/qubex-config": {"api", "user-flow-worker"},
    "/app/config.d": {"api", "user-flow-worker", "agent-runtime"},
}
# The services that read .env, which may hold the host's QDASH_HOME.
ENV_FILE_SERVICES = (
    "mongo",
    "postgres",
    "prefect-server",
    "api",
    "user-flow-worker",
    "agent-runtime",
    "tunnel",
)
OVERRIDE_SERVICES = ("api", "user-flow-worker", "agent-runtime")
ISOLATED_RUNNERS = ("agent-sandbox", "metric-runner")
AGENT_SERVICES = {"agent-runtime", "agent-sandbox"}
# The QDash images, by the service that runs each one.
QDASH_IMAGES = {
    "caddy": "qdash-ui",
    "api": "qdash-api",
    "user-flow-worker": "qdash-workflow",
    "agent-runtime": "qdash-agent-runtime",
    "agent-sandbox": "qdash-agent-sandbox",
    "metric-runner": "qdash-metric-runner",
}
# Mount targets only the source stack has, by service: each source is a path of the checkout or,
# for quelware-client, of the operator's home.
CHECKOUT_MOUNTS = {
    "api": {
        "/app/config",
        "/app/source/qdash",
        "/app/source/qdash/workflow/calibtasks",
    },
    "user-flow-worker": {"/app/config", "/root/.config/quelware-client"},
    "agent-runtime": {
        "/app/agent-runtime/src",
        "/app/agent-runtime/sandbox",
        "/app/config",
    },
    "metric-runner": {"/app/metric-runtime/qdash/api/metric_runtime"},
}
# The API variables that only point at the source stack's task mount.
CHECKOUT_API_ENV = {"CALIB_TASKS_PATH", "CALTASKS_PATH"}


def render(
    compose_files: tuple[Path, ...],
    *profiles: str,
    shell: dict[str, str] | None = None,
    project: Path | None = None,
    resolve_env_files: bool = False,
) -> dict[str, Any]:
    """Render compose files with the repository root as the project directory, as deploys do.

    ``shell`` adds variables to the environment, which wins over the env file. ``project``
    renders another project directory with its own ``.env``, and ``resolve_env_files`` merges
    each service's ``env_file`` into its environment, as ``up`` does.
    """
    if shutil.which("docker") is None:
        pytest.skip("Docker Compose CLI is not installed")
    command = ["docker", "compose", "--project-directory", str(project or REPO_ROOT)]
    for compose_file in compose_files:
        command += ["-f", str(compose_file)]
    command += ["--env-file", str(ENV_EXAMPLE if project is None else project / ".env")]
    for profile in profiles:
        command += ["--profile", profile]
    command += ["config", "--format", "json"]
    if not resolve_env_files:
        command.append("--no-env-resolution")
    # Keep the caller's shell variables (UI_PORT, COMPOSE_PROFILES and so on) out of it.
    environment = {
        key: value
        for key, value in os.environ.items()
        if key in {"PATH", "HOME"} or key.startswith("DOCKER_")
    } | (shell or {})
    result = subprocess.run(  # noqa: S603
        command, capture_output=True, check=False, cwd=REPO_ROOT, env=environment, text=True
    )
    assert result.returncode == 0, result.stderr
    compose: dict[str, Any] = json.loads(result.stdout)
    return compose


@pytest.fixture(scope="module")
def stacks() -> dict[str, dict[str, Any]]:
    """Every stack rendered with the repository .env.example and every profile."""
    return {name: render(files, *ALL_PROFILES) for name, files in STACKS.items()}


def mounts(service: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {volume["target"]: volume for volume in service.get("volumes", [])}


def test_the_stacks_share_the_compose_project(stacks: dict[str, dict[str, Any]]) -> None:
    """With ENV in .env, switching stacks replaces containers instead of adding a project."""
    assert {compose["name"] for compose in stacks.values()} == {"dev"}


def test_the_stacks_define_the_same_services(stacks: dict[str, dict[str, Any]]) -> None:
    canonical = set(stacks["canonical"]["services"])
    for stack, compose in stacks.items():
        assert set(compose["services"]) == canonical, stack


def test_the_agent_is_opt_in_except_in_the_source_stack() -> None:
    core = {stack: set(render(files)["services"]) for stack, files in STACKS.items()}
    assert core["canonical"] == core["deploy"]
    assert not core["canonical"] & AGENT_SERVICES
    assert core["source"] - core["canonical"] == AGENT_SERVICES
    assert not core["canonical"] - core["source"]
    for stack in IMAGE_STACKS:
        agent = set(render(STACKS[stack], "agent")["services"])
        assert agent == core["source"], stack


@pytest.mark.parametrize("stack", IMAGE_STACKS)
def test_image_stacks_only_run_published_images(
    stacks: dict[str, dict[str, Any]], stack: str
) -> None:
    services = stacks[stack]["services"]
    for name, service in services.items():
        assert not {"build", "pull_policy"} & set(service), name
    for name, image in QDASH_IMAGES.items():
        assert services[name]["image"] == f"ghcr.io/oqtopus-team/{image}:latest", name


@pytest.mark.parametrize("stack", IMAGE_STACKS)
def test_image_stacks_follow_the_registry_and_version(stack: str) -> None:
    shell = {"QDASH_IMAGE_REGISTRY": "registry.example/qdash", "QDASH_VERSION": "1.13.0"}
    services = render(STACKS[stack], *ALL_PROFILES, shell=shell)["services"]
    for name, image in QDASH_IMAGES.items():
        assert services[name]["image"] == f"registry.example/qdash/{image}:1.13.0", name


@pytest.mark.parametrize(
    ("settings", "tag"),
    [
        ({}, "local"),
        ({"QDASH_VERSION": "1.13.0"}, "local"),
        # Tags of published images; the wheel build rejects the first two as versions.
        ({"QDASH_VERSION": "beta"}, "local"),
        ({"QDASH_VERSION": "latest"}, "local"),
        # A PEP 440 local version is a valid wheel version but not a valid image tag.
        ({"QDASH_WHEEL_VERSION": "1.13.0+local"}, "local"),
        ({"QDASH_VERSION": "beta", "QDASH_WHEEL_VERSION": "1.13.0+local"}, "local"),
        ({"QDASH_VERSION": "1.13.0", "QDASH_LOCAL_IMAGE_TAG": "lab"}, "lab"),
    ],
)
def test_the_source_stack_builds_local_images_and_never_pulls_them(
    settings: dict[str, str], tag: str
) -> None:
    """Even with a registry and version for the published images in .env, source mode builds."""
    shell = {"QDASH_IMAGE_REGISTRY": "ghcr.io/oqtopus-team", **settings}
    services = render(STACKS["source"], *ALL_PROFILES, shell=shell)["services"]
    assert {name for name, service in services.items() if "build" in service} == set(QDASH_IMAGES)
    for name, image in QDASH_IMAGES.items():
        assert services[name]["image"] == f"{image}:{tag}", name
        assert "+" not in services[name]["image"], name
        assert services[name]["pull_policy"] == "build", name
        assert services[name]["build"]["context"] == str(REPO_ROOT), name
    for name in ("api", "user-flow-worker"):
        assert services[name]["build"]["args"]["QDASH_VERSION"] == settings.get(
            "QDASH_WHEEL_VERSION", ""
        ), name


REVISION_LABEL = "org.opencontainers.image.revision"


@pytest.mark.parametrize(
    ("shell", "revision"),
    [({"QDASH_BUILD_REVISION": "0123abc"}, "0123abc"), ({}, "")],
    ids=["set", "unset"],
)
def test_source_builds_label_every_image_with_the_revision(
    shell: dict[str, str], revision: str
) -> None:
    """The label publish-images.yml gives the published images; only the source stack builds."""
    services = render(STACKS["source"], *ALL_PROFILES, shell=shell)["services"]
    labels = {
        name: service["build"]["labels"] for name, service in services.items() if "build" in service
    }
    assert labels == {name: {REVISION_LABEL: revision} for name in QDASH_IMAGES}
    assert services["agent-runtime"]["build"]["args"]["QDASH_BUILD_REVISION"] == revision
    workflow = (REPO_ROOT / ".github/workflows/publish-images.yml").read_text()
    assert f"{REVISION_LABEL}=${{{{ github.sha }}}}" in workflow


def test_only_the_source_stack_mounts_the_checkout(stacks: dict[str, dict[str, Any]]) -> None:
    canonical, source = stacks["canonical"]["services"], stacks["source"]["services"]
    for name, service in canonical.items():
        shared = mounts(service)
        added = {k: v for k, v in mounts(source[name]).items() if k not in shared}
        assert set(added) == CHECKOUT_MOUNTS.get(name, set()), name
        assert {k: v for k, v in mounts(source[name]).items() if k in shared} == shared, name
        assert shared == mounts(stacks["deploy"]["services"][name]), name


def test_the_stacks_share_the_runtime_environment(stacks: dict[str, dict[str, Any]]) -> None:
    canonical = stacks["canonical"]["services"]
    for name, service in canonical.items():
        expected = service.get("environment")
        assert stacks["deploy"]["services"][name].get("environment") == expected, name
        source = dict(stacks["source"]["services"][name].get("environment") or {})
        if name == "api":
            checkout_env = {key: source.pop(key) for key in CHECKOUT_API_ENV}
            assert checkout_env == dict.fromkeys(CHECKOUT_API_ENV, "")
        assert source == (expected or {}), name


@pytest.mark.parametrize("target", sorted(SHARED_MOUNTS))
def test_host_data_mounts_match(stacks: dict[str, dict[str, Any]], target: str) -> None:
    """The same .env points every stack at the same host directory for each mount."""
    sources: dict[str, dict[str, str]] = {}
    for stack, compose in stacks.items():
        sources[stack] = {
            name: mounts(service)[target]["source"]
            for name, service in compose["services"].items()
            if target in mounts(service)
        }
        assert set(sources[stack]) == SHARED_MOUNTS[target], stack
    assert sources["canonical"] == sources["source"] == sources["deploy"]


def test_named_volumes_match(stacks: dict[str, dict[str, Any]]) -> None:
    """The same project and volume names, so the Agent's state survives a switch."""

    def volumes(compose: dict[str, Any]) -> dict[str, str]:
        return {name: volume["name"] for name, volume in compose["volumes"].items()}

    canonical = volumes(stacks["canonical"])
    assert canonical["agent-runtime-state"] == "dev_agent-runtime-state"
    assert canonical == volumes(stacks["source"]) == volumes(stacks["deploy"])


# Host paths of a site's own .env, by the mount target each one feeds.
SITE_DATA = {
    "MONGO_DATA_PATH": ("/srv/lab/mongo", "/data/db"),
    "POSTGRES_DATA_PATH": ("/srv/lab/postgres", "/var/lib/postgresql/data"),
    "CALIB_DATA_PATH": ("/srv/lab/calib", "/app/calib_data"),
    "QUBEX_CONFIG_PATH": ("/srv/lab/qubex", "/app/config/qubex-config"),
    "QDASH_CONFIG_OVERRIDE_DIR": ("/srv/lab/config.d", "/app/config.d"),
}
DEFAULT_DATA = {
    "/data/db": "data/mongo/db",
    "/var/lib/postgresql/data": "data/postgres",
    "/app/calib_data": "data/calib",
    "/app/config/qubex-config": "data/plugins/qubex",
    "/app/config.d": "config.d",
}


@pytest.mark.parametrize("custom", [False, True], ids=["default-paths", "site-paths"])
def test_switching_modes_with_one_env_file_keeps_the_project_and_data(
    tmp_path: Path, *, custom: bool
) -> None:
    settings = {"ENV": "lab", "MONGO_VERSION": "9.0.8"}
    if custom:
        settings |= {name: source for name, (source, _) in SITE_DATA.items()}
        expected = {target: source for source, target in SITE_DATA.values()}
    else:
        expected = {target: str(tmp_path / path) for target, path in DEFAULT_DATA.items()}
    (tmp_path / ".env").write_text("".join(f"{k}={v}\n" for k, v in settings.items()))
    for stack, files in STACKS.items():
        compose = render(files, *ALL_PROFILES, project=tmp_path)
        assert compose["name"] == "lab", stack
        for service in compose["services"].values():
            mounted = {k: v["source"] for k, v in mounts(service).items() if k in expected}
            assert mounted == {target: expected[target] for target in mounted}, stack
        assert {
            target
            for service in compose["services"].values()
            for target in mounts(service)
            if target in expected
        } == set(expected), stack


@pytest.mark.parametrize("stack", STACKS)
@pytest.mark.parametrize("source", ["env-file", "shell"])
def test_qdash_home_roots_every_host_mount(tmp_path: Path, stack: str, source: str) -> None:
    home = {"QDASH_HOME": "/srv/qdash"}
    settings = {"MONGO_VERSION": "9.0.8"} | (home if source == "env-file" else {})
    (tmp_path / ".env").write_text("".join(f"{k}={v}\n" for k, v in settings.items()))
    shell = home if source == "shell" else None
    services = render(
        STACKS[stack], *ALL_PROFILES, shell=shell, project=tmp_path, resolve_env_files=True
    )["services"]
    for target, users in SHARED_MOUNTS.items():
        sources = {name: mounts(services[name])[target]["source"] for name in users}
        assert sources == dict.fromkeys(users, f"/srv/qdash/{DEFAULT_DATA[target]}"), target
    for name in ENV_FILE_SERVICES:
        assert services[name]["environment"]["QDASH_HOME"] == "", name


@pytest.mark.parametrize("stack", STACKS)
@pytest.mark.parametrize(
    ("variable", "target"),
    [
        *((variable, target) for variable, (_, target) in SITE_DATA.items()),
        ("CONFIG_PATH", "/app/config/qubex-config"),
        ("QDASH_CONFIG_OVERRIDE_PATH", "/app/config.d"),
    ],
)
def test_a_path_variable_wins_over_qdash_home(
    tmp_path: Path, stack: str, variable: str, target: str
) -> None:
    (tmp_path / ".env").write_text(
        f"MONGO_VERSION=9.0.8\nQDASH_HOME=/srv/qdash\n{variable}=/nas/site\n"
    )
    services = render(STACKS[stack], *ALL_PROFILES, project=tmp_path)["services"]
    for mounted, users in SHARED_MOUNTS.items():
        expected = "/nas/site" if mounted == target else f"/srv/qdash/{DEFAULT_DATA[mounted]}"
        for name in users:
            assert mounts(services[name])[mounted]["source"] == expected, (name, mounted)


def test_the_emulator_mode_needs_only_docker_compose() -> None:
    """The emulator backend and its own project name, given to the source files directly."""
    shell = {"DEFAULT_BACKEND": "qubex_emulator", "ENV": "dev-fake"}
    compose = render(STACKS["source"], shell=shell)
    assert compose["name"] == "dev-fake"
    for name in ("api", "user-flow-worker"):
        service = compose["services"][name]
        assert service["environment"]["DEFAULT_BACKEND"] == "qubex_emulator", name
        assert service["build"]["args"]["QDASH_DEFAULT_BACKEND"] == "qubex_emulator", name


@pytest.mark.parametrize("name", OVERRIDE_SERVICES)
def test_config_overrides_are_read_only_and_announced(
    stacks: dict[str, dict[str, Any]], name: str
) -> None:
    for stack, compose in stacks.items():
        service = compose["services"][name]
        assert service["environment"]["QDASH_CONFIG_OVERRIDE_DIR"] == "/app/config.d", stack
        assert mounts(service)["/app/config.d"]["read_only"] is True, stack
        assert mounts(service)["/app/config.d"]["source"] == str(REPO_ROOT / "config.d"), stack


def test_a_host_qdash_home_never_reaches_a_container(stacks: dict[str, dict[str, Any]]) -> None:
    # QDASH_HOME is a host path; in a container it would move the Qubex tree to
    # $QDASH_HOME/data/plugins/qubex instead of the /app/config/qubex-config mount.
    for stack, compose in stacks.items():
        readers = {name for name, service in compose["services"].items() if "env_file" in service}
        assert readers == set(ENV_FILE_SERVICES), stack
        for name in readers:
            assert compose["services"][name]["environment"]["QDASH_HOME"] == "", (stack, name)


def test_health_checks_match(stacks: dict[str, dict[str, Any]]) -> None:
    def healthchecks(compose: dict[str, Any]) -> dict[str, Any]:
        return {
            name: service["healthcheck"]
            for name, service in compose["services"].items()
            if "healthcheck" in service
        }

    canonical = healthchecks(stacks["canonical"])
    assert set(canonical) == {"api", "mongo", "postgres", "agent-runtime"}
    assert canonical == healthchecks(stacks["source"]) == healthchecks(stacks["deploy"])


@pytest.mark.parametrize("name", ["api", "user-flow-worker"])
def test_the_image_command_runs_in_every_stack(
    stacks: dict[str, dict[str, Any]], name: str
) -> None:
    """The Dockerfile's CMD is the one definition of how the API and the worker start.

    Without an entrypoint, `docker compose run --rm api qdash --help` replaces that command and
    runs no migrations; tests/infra/test_dockerfile.py checks the image's side of it.
    """
    for stack, compose in stacks.items():
        assert compose["services"][name].get("command") is None, stack
        assert compose["services"][name].get("entrypoint") is None, stack


@pytest.mark.parametrize("stack", STACKS)
@pytest.mark.parametrize(
    ("shell", "port", "workers", "log_level"),
    [
        ({}, "5715", "4", "info"),
        (
            {"API_PORT": "6000", "API_WORKERS": "2", "API_LOG_LEVEL": "debug"},
            "6000",
            "2",
            "debug",
        ),
    ],
    ids=["default", "shell"],
)
def test_api_server_settings_agree_across_services(
    stack: str, shell: dict[str, str], port: str, workers: str, log_level: str
) -> None:
    services = render(STACKS[stack], *ALL_PROFILES, shell=shell)["services"]
    api = services["api"]
    assert api["environment"]["API_PORT"] == port
    assert api["environment"]["API_WORKERS"] == workers
    assert api["environment"]["API_LOG_LEVEL"] == log_level
    assert f"http://127.0.0.1:{port}/health" in api["healthcheck"]["test"][-1]
    assert services["caddy"]["environment"]["QDASH_API_UPSTREAM"] == f"api:{port}"
    assert services["agent-runtime"]["environment"]["QDASH_BASE_URL"] == f"http://api:{port}"


@pytest.mark.parametrize("stack", STACKS)
def test_shell_api_settings_win_over_the_env_file(stack: str, tmp_path: Path) -> None:
    """With env_file resolved, as at `up`, .env must not reach the API past the shell values."""
    (tmp_path / ".env").write_text(
        "MONGO_VERSION=9.0.8\nAPI_PORT=7000\nAPI_WORKERS=7\nAPI_LOG_LEVEL=error\n"
    )

    def api_settings(shell: dict[str, str]) -> tuple[list[str], str, str]:
        services = render(STACKS[stack], shell=shell, project=tmp_path, resolve_env_files=True)[
            "services"
        ]
        env = services["api"]["environment"]
        return (
            [env[name] for name in ("API_PORT", "API_WORKERS", "API_LOG_LEVEL")],
            str(services["caddy"]["environment"]["QDASH_API_UPSTREAM"]),
            str(services["api"]["healthcheck"]["test"][-1]),
        )

    values, upstream, probe = api_settings({})
    assert (values, upstream) == (["7000", "7", "error"], "api:7000")
    assert "http://127.0.0.1:7000/health" in probe

    shell = {"API_PORT": "6000", "API_WORKERS": "2", "API_LOG_LEVEL": "debug"}
    values, upstream, probe = api_settings(shell)
    assert (values, upstream) == (["6000", "2", "debug"], "api:6000")
    assert "http://127.0.0.1:6000/health" in probe


def test_worker_waits_for_a_healthy_api(stacks: dict[str, dict[str, Any]]) -> None:
    for stack, compose in stacks.items():
        depends_on = compose["services"]["user-flow-worker"]["depends_on"]
        assert depends_on["api"]["condition"] == "service_healthy", stack


@pytest.mark.parametrize("name", ISOLATED_RUNNERS)
def test_isolated_runners_keep_their_sandbox(stacks: dict[str, dict[str, Any]], name: str) -> None:
    sandbox = ("read_only", "network_mode", "cap_drop", "cap_add", "security_opt")
    canonical = {key: stacks["canonical"]["services"][name].get(key) for key in sandbox}
    assert canonical["read_only"] is True
    assert canonical["network_mode"] == "none"
    assert canonical["cap_drop"] == ["ALL"]
    assert canonical["security_opt"] == ["no-new-privileges:true"]
    for stack, compose in stacks.items():
        assert {key: compose["services"][name].get(key) for key in sandbox} == canonical, stack


SITE_OVERRIDE = """\
services:
  api:
    environment:
      SITE_SETTING: "on"
    volumes:
      - /nas/calib_data:/app/calib_data
  user-flow-worker:
    mem_limit: 48g
    volumes:
      - /nas/tasks:/app/plugins/calibtasks:ro
"""


def test_a_site_override_layers_over_the_source_stack(
    stacks: dict[str, dict[str, Any]], tmp_path: Path
) -> None:
    override = tmp_path / "compose.override.yaml"
    override.write_text(SITE_OVERRIDE)
    base = stacks["source"]["services"]
    services = render((*STACKS["source"], override), *ALL_PROFILES)["services"]

    api, worker = services["api"], services["user-flow-worker"]
    assert api["environment"] == {**base["api"]["environment"], "SITE_SETTING": "on"}
    api_mounts = mounts(api)
    calib_data_mount = api_mounts.pop("/app/calib_data")
    assert calib_data_mount["source"] == "/nas/calib_data"
    assert api_mounts == {k: v for k, v in mounts(base["api"]).items() if k != "/app/calib_data"}
    worker_mounts = mounts(worker)
    calibtasks_mount = worker_mounts.pop("/app/plugins/calibtasks")
    assert calibtasks_mount["source"] == "/nas/tasks"
    assert worker_mounts == mounts(base["user-flow-worker"])
    assert "mem_limit" in worker
    for name in ("api", "user-flow-worker"):
        assert services[name]["image"] == base[name]["image"], name
        assert services[name]["build"] == base[name]["build"], name
        assert services[name]["pull_policy"] == "build", name
