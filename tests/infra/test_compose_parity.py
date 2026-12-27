"""Check that the repository compose.yaml and deploy/compose.yaml stay interchangeable.

`task deploy-local` runs compose.yaml (source mounts) and `task deploy-image` runs
deploy/compose.yaml (prebuilt images) with the repository root as the project directory.
Both read the same .env, so switching between them must keep the same Compose project,
services, host data directories, configuration overrides, health checks, and sandboxing.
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
DEPLOY_COMPOSE = REPO_ROOT / "deploy" / "compose.yaml"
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
OVERRIDE_SERVICES = ("api", "user-flow-worker", "agent-runtime")
ISOLATED_RUNNERS = ("agent-sandbox", "metric-runner")
# The development stack runs the Agent without --profile agent.
ROOT_ONLY_CORE_SERVICES = {"agent-runtime", "agent-sandbox"}


def render(compose_file: Path, *profiles: str) -> dict[str, Any]:
    """Render a compose file as `task deploy-image` and `task deploy-local` run it."""
    if shutil.which("docker") is None:
        pytest.skip("Docker Compose CLI is not installed")
    command = ["docker", "compose", "--project-directory", str(REPO_ROOT)]
    command += ["-f", str(compose_file), "--env-file", str(ENV_EXAMPLE)]
    for profile in profiles:
        command += ["--profile", profile]
    command += ["config", "--format", "json", "--no-env-resolution"]
    # Keep the caller's shell variables (UI_PORT, COMPOSE_PROFILES and so on) out of it.
    environment = {
        key: value
        for key, value in os.environ.items()
        if key in {"PATH", "HOME"} or key.startswith("DOCKER_")
    }
    result = subprocess.run(  # noqa: S603
        command, capture_output=True, check=False, cwd=REPO_ROOT, env=environment, text=True
    )
    assert result.returncode == 0, result.stderr
    compose: dict[str, Any] = json.loads(result.stdout)
    return compose


@pytest.fixture(scope="module")
def stacks() -> dict[str, dict[str, Any]]:
    """Both stacks rendered with the repository .env.example and every profile."""
    return {
        "root": render(ROOT_COMPOSE, *ALL_PROFILES),
        "deploy": render(DEPLOY_COMPOSE, *ALL_PROFILES),
    }


def mounts(service: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {volume["target"]: volume for volume in service.get("volumes", [])}


def test_both_stacks_share_the_compose_project(stacks: dict[str, dict[str, Any]]) -> None:
    """With ENV in .env, switching stacks replaces containers instead of adding a project."""
    assert stacks["root"]["name"] == stacks["deploy"]["name"] == "dev"


def test_both_stacks_define_the_same_services(stacks: dict[str, dict[str, Any]]) -> None:
    assert set(stacks["root"]["services"]) == set(stacks["deploy"]["services"])


def test_core_stacks_differ_only_in_the_agent_profile() -> None:
    root = set(render(ROOT_COMPOSE)["services"])
    deploy = set(render(DEPLOY_COMPOSE)["services"])
    assert root - deploy == ROOT_ONLY_CORE_SERVICES
    assert not deploy - root


@pytest.mark.parametrize("target", sorted(SHARED_MOUNTS))
def test_host_data_mounts_match(stacks: dict[str, dict[str, Any]], target: str) -> None:
    """The same .env points both stacks at the same host directory for each mount."""
    sources: dict[str, dict[str, str]] = {}
    for stack, compose in stacks.items():
        sources[stack] = {
            name: mounts(service)[target]["source"]
            for name, service in compose["services"].items()
            if target in mounts(service)
        }
        assert set(sources[stack]) == SHARED_MOUNTS[target], stack
    assert sources["root"] == sources["deploy"]


@pytest.mark.parametrize("name", OVERRIDE_SERVICES)
def test_config_overrides_are_read_only_and_announced(
    stacks: dict[str, dict[str, Any]], name: str
) -> None:
    for stack, compose in stacks.items():
        service = compose["services"][name]
        assert service["environment"]["QDASH_CONFIG_OVERRIDE_DIR"] == "/app/config.d", stack
        assert mounts(service)["/app/config.d"]["read_only"] is True, stack
    # Both stacks default to ./config.d next to their compose file.
    assert mounts(stacks["root"]["services"][name])["/app/config.d"]["source"] == str(
        REPO_ROOT / "config.d"
    )


@pytest.mark.parametrize("name", ["api", "user-flow-worker"])
def test_a_host_qdash_home_never_reaches_the_plugin_services(
    stacks: dict[str, dict[str, Any]], name: str
) -> None:
    # .env may hold the QDASH_HOME of `qdash server start`; in a container it would move the
    # Qubex tree to $QDASH_HOME/data/plugins/qubex instead of the /app/config/qubex-config mount.
    for stack, compose in stacks.items():
        service = compose["services"][name]
        assert service["environment"]["QDASH_HOME"] == "", stack
        assert "/app/config/qubex-config" in mounts(service), stack


def test_health_checks_match(stacks: dict[str, dict[str, Any]]) -> None:
    def healthchecks(compose: dict[str, Any]) -> dict[str, Any]:
        return {
            name: service["healthcheck"]
            for name, service in compose["services"].items()
            if "healthcheck" in service
        }

    root, deploy = healthchecks(stacks["root"]), healthchecks(stacks["deploy"])
    assert set(root) == {"api", "mongo", "postgres", "agent-runtime"}
    assert root == deploy


def test_api_runs_the_unified_server_command(stacks: dict[str, dict[str, Any]]) -> None:
    """compose.yaml names the command; the deploy stack uses the image's CMD, which matches it."""
    command = stacks["root"]["services"]["api"]["command"]
    assert command[:4] == ["qdash", "server", "start", "--external"]
    assert command[command.index("--server") + 1] == "gunicorn"
    assert stacks["deploy"]["services"]["api"].get("command") is None
    for stack, compose in stacks.items():
        assert compose["services"]["api"].get("entrypoint") is None, stack


def test_worker_waits_for_a_healthy_api(stacks: dict[str, dict[str, Any]]) -> None:
    for stack, compose in stacks.items():
        depends_on = compose["services"]["user-flow-worker"]["depends_on"]
        assert depends_on["api"]["condition"] == "service_healthy", stack


@pytest.mark.parametrize("name", ISOLATED_RUNNERS)
def test_isolated_runners_keep_their_sandbox(stacks: dict[str, dict[str, Any]], name: str) -> None:
    sandbox = ("read_only", "network_mode", "cap_drop", "cap_add", "security_opt")
    root = {key: stacks["root"]["services"][name].get(key) for key in sandbox}
    deploy = {key: stacks["deploy"]["services"][name].get(key) for key in sandbox}
    assert root["read_only"] is True
    assert root["network_mode"] == "none"
    assert root["cap_drop"] == ["ALL"]
    assert root["security_opt"] == ["no-new-privileges:true"]
    assert root == deploy
