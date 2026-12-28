"""Check the rendered deploy/compose.yaml, the image-only stack operators run.

It must build nothing, publish only Caddy, keep saved flows out of the filesystem (they live in
MongoDB), and start its core services without the optional profiles.
These tests need the Docker Compose CLI and skip without it.
"""

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from qdash.common.capabilities import resolve_runtime_capabilities

REPO_ROOT = Path(__file__).resolve().parents[2]
DEPLOY_DIR = REPO_ROOT / "deploy"
LEGACY_USER_FLOWS_DIR = "/app/qdash/workflow/user_flows"


def render(*profiles: str, shell: dict[str, str] | None = None) -> dict[str, Any]:
    """Render deploy/compose.yaml with its .env.example and only the given profiles.

    ``shell`` adds variables to the environment, which wins over the env file.
    """
    if shutil.which("docker") is None:
        pytest.skip("Docker Compose CLI is not installed")
    command = ["docker", "compose", "-f", str(DEPLOY_DIR / "compose.yaml")]
    command += ["--env-file", str(DEPLOY_DIR / ".env.example")]
    for profile in profiles:
        command += ["--profile", profile]
    command += ["config", "--format", "json", "--no-env-resolution"]
    # Keep the caller's shell variables (UI_PORT, COMPOSE_PROFILES and so on) out of it.
    environment = {
        key: value
        for key, value in os.environ.items()
        if key in {"PATH", "HOME"} or key.startswith("DOCKER_")
    } | (shell or {})
    result = subprocess.run(  # noqa: S603
        command, capture_output=True, check=False, cwd=DEPLOY_DIR, env=environment, text=True
    )
    assert result.returncode == 0, result.stderr
    compose: dict[str, Any] = json.loads(result.stdout)
    return compose


@pytest.fixture(params=[(), ("agent", "tunnel")], ids=["core", "all-profiles"])
def deploy_compose(request: pytest.FixtureRequest) -> dict[str, Any]:
    return render(*request.param)


def test_deploy_stack_builds_nothing_and_has_no_mongo_express(
    deploy_compose: dict[str, Any],
) -> None:
    services = deploy_compose["services"]
    assert not [name for name, service in services.items() if "build" in service]
    assert not [name for name, service in services.items() if "pull_policy" in service]
    assert "mongo-express" not in services
    assert "calibration-migration" not in services


def test_worker_waits_for_the_api_to_apply_migrations(deploy_compose: dict[str, Any]) -> None:
    """The image's CMD migrates before gunicorn listens, so a healthy api has migrated."""
    services = deploy_compose["services"]
    # The image's CMD runs the migrations; a compose command would replace it.
    assert services["api"].get("command") is None
    probe = services["api"]["healthcheck"]["test"]
    assert probe[0] == "CMD"
    assert "http://127.0.0.1:5715/health" in probe[-1]
    # A proxy from .env must not intercept the loopback probe.
    assert "ProxyHandler({})" in probe[-1]
    worker = services["user-flow-worker"]["depends_on"]
    assert worker["api"]["condition"] == "service_healthy"


def test_only_caddy_publishes_host_ports(deploy_compose: dict[str, Any]) -> None:
    publishing = {
        name for name, service in deploy_compose["services"].items() if service.get("ports")
    }
    assert publishing == {"caddy"}


def test_caddy_serves_the_ui_from_the_ui_image(deploy_compose: dict[str, Any]) -> None:
    """One image is the UI and the proxy; it writes ENV and the theme for the UI at start."""
    services = deploy_compose["services"]
    assert "ui" not in services
    caddy = services["caddy"]
    assert caddy["image"] == "ghcr.io/oqtopus-team/qdash-ui:latest"
    assert caddy["environment"] == {
        "QDASH_API_UPSTREAM": "api:5715",
        "QDASH_AGENT_RUNTIME_UPSTREAM": "agent-runtime:8002",
        # Unset in deploy/.env.example: links are built from QDASH_PORT.
        "CLIENT_URL": "",
        "ENV": "qdash",
        "DEFAULT_THEME": "light",
    }
    assert set(caddy["depends_on"]) == {"api", "prefect-server"}


def test_remote_mcp_and_the_ui_name_the_same_environment() -> None:
    for shell, name in (({}, "qdash"), ({"ENV": "lab-01"}, "lab-01")):
        services = render("agent", shell=shell)["services"]
        assert services["agent-runtime"]["environment"]["ENV"] == name
        assert services["caddy"]["environment"]["ENV"] == name


def test_no_service_mounts_saved_flow_files(deploy_compose: dict[str, Any]) -> None:
    """Flow sources live in MongoDB, so no volume holds them."""
    mounted = {
        name: volume
        for name, service in deploy_compose["services"].items()
        for volume in service.get("volumes", [])
        if volume["target"].startswith(LEGACY_USER_FLOWS_DIR)
    }
    assert mounted == {}
    assert "user-flows" not in deploy_compose.get("volumes", {})


def test_services_run_only_the_built_in_tasks_by_default(
    deploy_compose: dict[str, Any],
) -> None:
    """Custom tasks are opt-in: CALIB_TASKS_EXTRA_PATHS is empty and no task mount is active."""
    services = deploy_compose["services"]
    task_targets = {
        "/app/plugins/calibtasks",
        "/app/qdash/workflow/calibtasks",
        "/app/source/qdash/workflow/calibtasks",
    }
    for name in ("api", "user-flow-worker"):
        environment = services[name]["environment"]
        assert environment["CALIB_TASKS_EXTRA_PATHS"] == "", name
        assert "CALIB_TASKS_PATH" not in environment, name
        targets = {volume["target"] for volume in services[name].get("volumes", [])}
        assert not targets & task_targets, name


def test_core_stack_starts_without_the_agent_profile() -> None:
    services = render()["services"]
    assert not {"agent-runtime", "agent-runtime-auth", "agent-sandbox", "tunnel"} & set(services)
    for name, service in services.items():
        missing = set(service.get("depends_on", {})) - set(services)
        assert not missing, f"{name} depends on services outside the core stack: {missing}"
    assert "agent-runtime-auth" not in render("agent")["services"]["api"].get("depends_on", {})


@pytest.mark.parametrize("profiles", [(), ("agent",)], ids=["core", "agent"])
def test_the_api_reports_the_agent_only_once_it_has_a_credential(
    tmp_path: Path, profiles: tuple[str, ...]
) -> None:
    """The API gets the Agent's address in every stack, so the address alone proves nothing.

    The api image names the token file on the shared volume, which stays empty until the
    Agent Runtime of ``--profile agent`` writes it on its first start.
    """
    services = render(*profiles)["services"]
    assert ("agent-runtime" in services) is bool(profiles)
    environment = services["api"]["environment"]
    assert environment["PI_AGENT_RUNTIME_URL"]
    assert environment["AGENT_RUNTIME_TOKEN"] == ""
    dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "ENV AGENT_RUNTIME_TOKEN_FILE=/run/agent-runtime-auth/token" in dockerfile
    targets = [volume["target"] for volume in services["api"]["volumes"]]
    assert "/run/agent-runtime-auth" in targets

    token = tmp_path / "token"  # The volume, as the container sees it.
    environ = {**environment, "AGENT_RUNTIME_TOKEN_FILE": str(token)}
    before = resolve_runtime_capabilities(environ)
    assert not before.agent_runtime.available
    assert not before.mcp.available

    if profiles:
        token.write_text("written-by-agent-runtime\n", encoding="utf-8")
        started = resolve_runtime_capabilities(environ)
        assert started.agent_runtime.available
        assert started.mcp.available


def test_agent_runtime_writes_its_own_credential() -> None:
    """No init container: the runtime creates the secret, and the API only reads it."""
    services = render("agent")["services"]
    assert "agent-runtime-auth" not in services
    assert not any(
        "agent-runtime-auth" in service.get("depends_on", {}) for service in services.values()
    )
    read_only = {
        name: bool(volume.get("read_only", False))
        for name, service in services.items()
        for volume in service.get("volumes", [])
        if volume.get("source") == "agent-runtime-auth"
    }
    assert read_only == {"api": True, "agent-runtime": False}


def test_config_overrides_mount_read_only_from_deploy_config() -> None:
    """./config.d next to compose.yaml is merged over each image's bundled /app/config."""
    services = render("agent")["services"]
    for name in ("api", "user-flow-worker", "agent-runtime"):
        assert services[name]["environment"]["QDASH_CONFIG_OVERRIDE_DIR"] == "/app/config.d", name
        mounts = {volume["target"]: volume for volume in services[name]["volumes"]}
        override = mounts["/app/config.d"]
        assert override["source"] == str(DEPLOY_DIR / "config.d"), name
        assert override["read_only"] is True, name
        # The image's bundled configuration stays in place underneath.
        assert "/app/config" not in mounts, name


OVERRIDE_SERVICES = ("api", "user-flow-worker", "agent-runtime")


@pytest.mark.parametrize(
    ("shell", "expected"),
    [
        ({}, "config.d"),
        ({"QDASH_CONFIG_OVERRIDE_PATH": "./config"}, "config"),
        ({"QDASH_CONFIG_OVERRIDE_DIR": "./site"}, "site"),
        ({"QDASH_CONFIG_OVERRIDE_DIR": "./site", "QDASH_CONFIG_OVERRIDE_PATH": "./config"}, "site"),
    ],
)
def test_the_override_dir_wins_over_the_legacy_override_path(
    shell: dict[str, str], expected: str
) -> None:
    """QDASH_CONFIG_OVERRIDE_DIR names the host directory; an old .env's PATH still works."""
    services = render("agent", shell=shell)["services"]
    for name in OVERRIDE_SERVICES:
        mounts = {volume["target"]: volume for volume in services[name]["volumes"]}
        assert mounts["/app/config.d"]["source"] == str(DEPLOY_DIR / expected), name
        # The containers always read their mount point, never the host path from .env.
        assert services[name]["environment"]["QDASH_CONFIG_OVERRIDE_DIR"] == "/app/config.d"


@pytest.mark.parametrize(
    ("shell", "published"),
    [
        ({}, "5714"),
        ({"QDASH_PORT": "8080"}, "8080"),
        ({"QDASH_PORT": "", "UI_PORT": "6714"}, "6714"),
        ({"QDASH_PORT": "8080", "UI_PORT": "6714"}, "8080"),
    ],
)
def test_qdash_port_wins_over_the_legacy_ui_port(shell: dict[str, str], published: str) -> None:
    services = render("agent", shell=shell)["services"]
    (port,) = services["caddy"]["ports"]
    assert port["published"] == published
    assert port["target"] == 80
    web_url = services["agent-runtime"]["environment"]["QDASH_WEB_URL"]
    assert web_url == f"http://localhost:{published}"
