"""Check the rendered compose.yaml: Caddy on QDASH_PORT (or UI_PORT) is the only published port.

The MongoDB image tests check that MONGO_VERSION in .env selects the image and that
Compose refuses an .env without it, since no default release fits existing data.

These tests need the Docker Compose CLI and skip without it. The two-stack smoke
test at the end also starts containers and runs only with QDASH_COMPOSE_SMOKE=1.
"""

import http.client
import json
import os
import shutil
import socket
import subprocess
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
DEV_OVERLAY = REPO_ROOT / "compose.dev-local.yaml"
UI_DOCKERFILE = REPO_ROOT / "ui/Dockerfile"

# URL and port settings of the .env.example shipped before Caddy, which existing
# deployments still use unchanged, plus the one MONGO_VERSION line that such a
# deployment adds with the MongoDB release it runs now.
LEGACY_ENV = """\
ENV="dev-fake"
DEFAULT_BACKEND="qubex_emulator"
MONGO_PORT=27017
MONGO_EXPRESS_PORT=8081
POSTGRES_PORT=5432
PREFECT_PORT=4200
API_PORT=5715
UI_PORT=5714
CLIENT_URL=http://localhost:${UI_PORT}
NEXT_PUBLIC_API_URL=/api
NEXT_PUBLIC_DEFAULT_THEME=light
NEXT_PUBLIC_PREFECT_URL=http://localhost:${PREFECT_PORT}
PREFECT_API_URL=http://localhost:${PREFECT_PORT}/api
INTERNAL_API_URL=http://api:${API_PORT}
MONGO_INITDB_ROOT_USERNAME=root
MONGO_INITDB_ROOT_PASSWORD=example
POSTGRES_USER=postgres
POSTGRES_PASSWORD=prefect
POSTGRES_DB=prefect
MONGO_VERSION=7.0.12
"""


def clean_environment() -> dict[str, str]:
    """Return the caller's environment without settings that Compose would interpolate."""
    return {
        key: value
        for key, value in os.environ.items()
        if key in {"PATH", "HOME"} or key.startswith("DOCKER_")
    }


def run_config(
    tmp_path: Path,
    env: str = LEGACY_ENV,
    *profiles: str,
    files: tuple[Path, ...] = (REPO_ROOT / "compose.yaml",),
    shell_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run `docker compose config` with only the given .env content and shell variables."""
    if shutil.which("docker") is None:
        pytest.skip("Docker Compose CLI is not installed")
    env_file = tmp_path / "env"
    env_file.write_text(env)
    command = ["docker", "compose"]
    for file in files:
        command += ["-f", str(file)]
    command += ["--env-file", str(env_file)]
    for profile in profiles:
        command += ["--profile", profile]
    command += ["config", "--format", "json", "--no-env-resolution"]
    # Keep the caller's shell variables (UI_PORT and so on) out of the result.
    return subprocess.run(  # noqa: S603
        command,
        capture_output=True,
        check=False,
        cwd=tmp_path,
        env={**clean_environment(), **(shell_env or {})},
        text=True,
    )


def render(
    tmp_path: Path,
    env: str = LEGACY_ENV,
    *profiles: str,
    files: tuple[Path, ...] = (REPO_ROOT / "compose.yaml",),
) -> dict[str, Any]:
    """Render the compose files with only the given .env content for interpolation."""
    result = run_config(tmp_path, env, *profiles, files=files)
    assert result.returncode == 0, result.stderr
    compose: dict[str, Any] = json.loads(result.stdout)
    return compose


def published(compose: dict[str, Any]) -> dict[str, set[tuple[str, str, int]]]:
    """Return each service's (host IP, published port, container port) bindings."""
    return {
        name: {
            (port.get("host_ip", ""), str(port["published"]), port["target"])
            for port in service["ports"]
        }
        for name, service in compose["services"].items()
        if service.get("ports")
    }


def environment(service: dict[str, Any]) -> dict[str, str]:
    """Return a service's environment as a mapping."""
    return dict(service.get("environment") or {})


def ui_image_base() -> str:
    """Return the image of the final stage of ui/Dockerfile, the Caddy release it runs."""
    bases = [
        line.split()[1]
        for line in UI_DOCKERFILE.read_text().splitlines()
        if line.startswith("FROM ")
    ]
    return bases[-1]


def test_legacy_env_publishes_only_caddy(tmp_path: Path) -> None:
    """With an unchanged old .env, Caddy on UI_PORT is the only host port, even on loopback."""
    compose = render(tmp_path, LEGACY_ENV, "tunnel")

    assert published(compose) == {"caddy": {("", "5714", 80)}}
    # The tunnel shares the host network and forwards to UI_PORT, as before.
    assert compose["services"]["tunnel"]["network_mode"] == "host"


@pytest.mark.parametrize(
    ("extra", "port"),
    [
        ("", "5714"),
        ("QDASH_PORT=8080\n", "8080"),
        ("QDASH_PORT=\n", "5714"),
    ],
)
def test_qdash_port_wins_over_a_legacy_ui_port(tmp_path: Path, extra: str, port: str) -> None:
    """An old .env with UI_PORT keeps its port; QDASH_PORT, when set, replaces it."""
    compose = render(tmp_path, LEGACY_ENV + extra, "agent")

    assert published(compose) == {"caddy": {("", port, 80)}}
    # CLIENT_URL of the old .env still names the browser URL of Agent links.
    agent = environment(compose["services"]["agent-runtime"])
    assert agent["QDASH_WEB_URL"] == "http://localhost:5714"
    without_client_url = (LEGACY_ENV + extra).replace(
        "CLIENT_URL=http://localhost:${UI_PORT}\n", ""
    )
    agent = environment(render(tmp_path, without_client_url, "agent")["services"]["agent-runtime"])
    assert agent["QDASH_WEB_URL"] == f"http://localhost:{port}"


def render_resolved(
    tmp_path: Path, compose_file: Path, env: str, shell_env: dict[str, str]
) -> dict[str, Any]:
    """Render with env resolution: env_file values reach each service, as at `up`."""
    if shutil.which("docker") is None:
        pytest.skip("Docker Compose CLI is not installed")
    (tmp_path / ".env").write_text(env)
    command = ["docker", "compose", "--project-directory", str(tmp_path), "-f", str(compose_file)]
    command += ["--profile", "agent", "--profile", "tunnel", "config", "--format", "json"]
    result = subprocess.run(  # noqa: S603
        command,
        capture_output=True,
        check=False,
        cwd=tmp_path,
        env={**clean_environment(), **shell_env},
        text=True,
    )
    assert result.returncode == 0, result.stderr
    compose: dict[str, Any] = json.loads(result.stdout)
    return compose


@pytest.mark.parametrize(
    ("example", "compose_file"),
    [(".env.example", "compose.yaml"), ("deploy/.env.example", "deploy/compose.yaml")],
)
@pytest.mark.parametrize(
    ("shell_env", "port"),
    [({}, "5714"), ({"QDASH_PORT": "8080"}, "8080"), ({"UI_PORT": "6714"}, "5714")],
)
def test_a_shell_qdash_port_reaches_every_service(
    tmp_path: Path, example: str, compose_file: str, shell_env: dict[str, str], port: str
) -> None:
    """A shell QDASH_PORT wins over .env's for Caddy, the links of the API and worker, and Agent."""
    env = (REPO_ROOT / example).read_text()
    assert "\nQDASH_PORT=5714\n" in env
    compose = render_resolved(tmp_path, REPO_ROOT / compose_file, env, shell_env)
    services = compose["services"]

    assert {str(binding["published"]) for binding in services["caddy"]["ports"]} == {port}
    for name in ("api", "user-flow-worker", "tunnel"):
        assert environment(services[name])["QDASH_PORT"] == port, name
    agent = environment(services["agent-runtime"])
    assert agent["QDASH_WEB_URL"] == f"http://localhost:{port}"


def test_the_repository_env_example_publishes_qdash_port(tmp_path: Path) -> None:
    compose = render(tmp_path, (REPO_ROOT / ".env.example").read_text(), "agent")

    assert published(compose) == {"caddy": {("", "5714", 80)}}
    for name in ("api", "user-flow-worker", "agent-runtime"):
        volumes = {volume["target"]: volume for volume in compose["services"][name]["volumes"]}
        assert volumes["/app/config.d"]["source"] == str(REPO_ROOT / "config.d"), name


@pytest.mark.parametrize(
    ("extra", "source"),
    [
        ("", "config.d"),
        ("QDASH_CONFIG_OVERRIDE_PATH=./config.local\n", "config.local"),
        ("QDASH_CONFIG_OVERRIDE_DIR=./site\nQDASH_CONFIG_OVERRIDE_PATH=./config.local\n", "site"),
    ],
)
def test_the_override_dir_defaults_to_config_d(tmp_path: Path, extra: str, source: str) -> None:
    """./config.d by default; an old .env's QDASH_CONFIG_OVERRIDE_PATH keeps its directory."""
    services = render(tmp_path, LEGACY_ENV + extra, "agent")["services"]
    for name in ("api", "user-flow-worker", "agent-runtime"):
        volumes = {volume["target"]: volume for volume in services[name]["volumes"]}
        assert volumes["/app/config.d"]["source"] == str(REPO_ROOT / source), name
        assert environment(services[name])["QDASH_CONFIG_OVERRIDE_DIR"] == "/app/config.d", name


def test_stacks_differing_only_in_env_and_ui_port_do_not_share_host_ports(
    tmp_path: Path,
) -> None:
    """Two stacks with the same internal ports need only distinct ENV and UI_PORT."""
    second_env = LEGACY_ENV.replace('ENV="dev-fake"', 'ENV="dev-fake-2"').replace(
        "UI_PORT=5714", "UI_PORT=6714"
    )
    first_dir = tmp_path / "first"
    second_dir = tmp_path / "second"
    first_dir.mkdir()
    second_dir.mkdir()
    first = render(first_dir, LEGACY_ENV)
    second = render(second_dir, second_env)

    def host_ports(compose: dict[str, Any]) -> set[str]:
        return {port for bindings in published(compose).values() for _, port, _ in bindings}

    assert host_ports(first) == {"5714"}
    assert host_ports(second) == {"6714"}
    assert first["name"] == "dev-fake"
    assert second["name"] == "dev-fake-2"
    assert first["networks"]["custom_net"]["name"] == "dev-fake_custom_net"
    assert second["networks"]["custom_net"]["name"] == "dev-fake-2_custom_net"
    # Data directories are not derived from ENV or UI_PORT; separate checkouts or
    # *_DATA_PATH settings keep them apart.
    assert first["services"]["mongo"]["volumes"] == second["services"]["mongo"]["volumes"]


def test_dev_overlay_publishes_only_host_development_dependencies(tmp_path: Path) -> None:
    """compose.dev-local.yaml adds loopback ports for the host API and nothing else."""
    compose = render(tmp_path, files=(REPO_ROOT / "compose.yaml", DEV_OVERLAY))

    # Browsers still use only Caddy on UI_PORT; the rest is loopback for the host API.
    assert published(compose) == {
        "caddy": {("", "5714", 80)},
        "mongo": {("127.0.0.1", "27017", 27017)},
        "prefect-server": {("127.0.0.1", "4200", 4200)},
        "agent-runtime": {("127.0.0.1", "8002", 8002)},
    }

    custom = (
        LEGACY_ENV.replace("MONGO_PORT=27017", "MONGO_PORT=27018").replace(
            "PREFECT_PORT=4200", "PREFECT_PORT=4201"
        )
        + "AGENT_RUNTIME_PORT=8003\n"
    )
    ports = published(render(tmp_path, custom, files=(REPO_ROOT / "compose.yaml", DEV_OVERLAY)))
    assert ports["mongo"] == {("127.0.0.1", "27018", 27017)}
    assert ports["prefect-server"] == {("127.0.0.1", "4201", 4200)}
    assert ports["agent-runtime"] == {("127.0.0.1", "8003", 8003)}


@pytest.mark.parametrize(
    ("extra_env", "dev_host", "ui_dev_port"),
    [
        # macOS and Linux hosts: Caddy reaches host processes at host.docker.internal.
        ("", "host.docker.internal", "5713"),
        # The DevContainer sets QDASH_DEV_HOST; Caddy reaches it on custom_net.
        ("QDASH_DEV_HOST=devcontainer\nUI_DEV_PORT=3000\n", "devcontainer", "3000"),
    ],
)
def test_dev_overlay_points_caddy_at_the_development_servers(
    tmp_path: Path, extra_env: str, dev_host: str, ui_dev_port: str
) -> None:
    """The shared routes proxy to the hot-reloading API and UI, not their images."""
    env = LEGACY_ENV.replace("API_PORT=5715", "API_PORT=5730") + extra_env
    services = render(tmp_path, env, files=(REPO_ROOT / "compose.yaml", DEV_OVERLAY))["services"]

    caddy = services["caddy"]
    assert environment(caddy) == {
        "QDASH_API_UPSTREAM": f"{dev_host}:5730",
        "QDASH_UI_UPSTREAM": f"{dev_host}:{ui_dev_port}",
        "QDASH_AGENT_RUNTIME_UPSTREAM": "agent-runtime:8002",
        "CLIENT_URL": "http://localhost:5714",
    }
    # Linux Docker Engine resolves host.docker.internal only with this entry.
    assert caddy["extra_hosts"] == ["host.docker.internal=host-gateway"]
    # Starting caddy or agent-runtime must not build and start the api and UI images.
    assert set(caddy["depends_on"]) == {"prefect-server"}
    assert "build" not in caddy
    assert caddy["pull_policy"] == "missing"
    assert set(services["agent-runtime"]["depends_on"]) == {"agent-sandbox"}
    # The runtime calls the development API back; the browser never reaches it.
    runtime = environment(services["agent-runtime"])
    assert runtime["QDASH_BASE_URL"] == f"http://{dev_host}:5730"
    # Plain Caddy of the release the UI image runs, with the shared routes and a Vite proxy.
    assert caddy["image"] == ui_image_base()
    mounts = {volume["target"]: volume["source"] for volume in caddy["volumes"]}
    assert mounts == {
        "/etc/caddy/Caddyfile": str(REPO_ROOT / "config/caddy/Caddyfile.dev"),
        "/etc/caddy/Caddyfile.common": str(REPO_ROOT / "config/caddy/Caddyfile.common"),
    }
    assert all(volume.get("read_only") is True for volume in caddy["volumes"])


def _runtime_auth_mounts(services: dict[str, Any]) -> dict[str, bool]:
    """Whether each service mounts the runtime credential volume read-only."""
    return {
        name: bool(volume.get("read_only", False))
        for name, service in services.items()
        for volume in service.get("volumes", [])
        if volume.get("source") == "agent-runtime-auth"
    }


def test_api_applies_migrations_before_the_worker_starts(tmp_path: Path) -> None:
    """No one-shot migration service: the API migrates, then listens and turns healthy."""
    services = render(tmp_path)["services"]
    assert "calibration-migration" not in services
    api = services["api"]
    assert api["command"][:4] == ["qdash", "server", "start", "--external"]
    assert "--skip-migrations" not in api["command"]
    probe = api["healthcheck"]["test"][-1]
    assert "http://127.0.0.1:5715/health" in probe
    # A proxy from .env must not intercept the loopback probe.
    assert "ProxyHandler({})" in probe
    assert services["user-flow-worker"]["depends_on"]["api"]["condition"] == "service_healthy"

    # The development API runs outside Compose; dev-services must not start the api image.
    dev = render(tmp_path, files=(REPO_ROOT / "compose.yaml", DEV_OVERLAY))["services"]
    assert "calibration-migration" not in dev
    assert set(dev["user-flow-worker"]["depends_on"]) == {"prefect-server", "mongo"}
    assert dev["user-flow-worker"]["depends_on"]["mongo"]["condition"] == "service_healthy"


def test_agent_runtime_writes_its_own_credential(tmp_path: Path) -> None:
    """No init container: the runtime creates the secret, and the API only reads it."""
    for files in ((REPO_ROOT / "compose.yaml",), (REPO_ROOT / "compose.yaml", DEV_OVERLAY)):
        services = render(tmp_path, files=files)["services"]
        assert "agent-runtime-auth" not in services
        assert not any(
            "agent-runtime-auth" in service.get("depends_on", {}) for service in services.values()
        )
    assert _runtime_auth_mounts(render(tmp_path)["services"]) == {
        "api": True,
        "agent-runtime": False,
    }


def _sandbox_settings(tmp_path: Path, compose_file: Path, extra_env: str) -> tuple[Any, ...]:
    services = render(tmp_path, LEGACY_ENV + extra_env, "agent", files=(compose_file,))["services"]
    limits = services["agent-sandbox"]["deploy"]["resources"]["limits"]
    return (
        environment(services["agent-runtime"])["AGENT_SANDBOX_SOCKET"],
        limits["memory"],
        limits["cpus"],
    )


@pytest.mark.parametrize("compose_file", ["compose.yaml", "deploy/compose.yaml"])
def test_agent_sandbox_settings_still_read_their_agent_exec_names(
    tmp_path: Path, compose_file: str
) -> None:
    """An .env that still uses the AGENT_EXEC_* names keeps its workspace socket and limits."""
    path = REPO_ROOT / compose_file
    socket, memory, cpus = _sandbox_settings(tmp_path, path, "")
    assert socket == "/run/agent-sandbox/sandbox.sock"

    legacy = "AGENT_EXEC_SOCKET=\nAGENT_EXEC_MEMORY_LIMIT=3g\nAGENT_EXEC_CPU_LIMIT=3\n"
    current = "AGENT_SANDBOX_SOCKET=\nAGENT_SANDBOX_MEMORY_LIMIT=3g\nAGENT_SANDBOX_CPU_LIMIT=3\n"
    renamed = _sandbox_settings(tmp_path, path, current)
    # An empty socket turns the workspace tools off; it must not fall back to the default.
    assert renamed[0] == ""
    assert (renamed[1], renamed[2]) != (memory, cpus)
    assert _sandbox_settings(tmp_path, path, legacy) == renamed
    # The current name wins over the legacy one.
    assert _sandbox_settings(tmp_path, path, legacy.replace("=3", "=4") + current) == renamed


def test_devcontainer_marks_itself_as_the_development_host(tmp_path: Path) -> None:
    """compose.devcontainer.yaml names itself for Caddy and shares custom_net."""
    compose = render(tmp_path, files=(REPO_ROOT / "compose.devcontainer.yaml",))
    devcontainer = compose["services"]["devcontainer"]

    assert environment(devcontainer)["QDASH_DEV_HOST"] == "devcontainer"
    assert "custom_net" in devcontainer["networks"]
    assert compose["networks"]["custom_net"]["name"] == "dev-fake_custom_net"


def test_only_host_development_tasks_load_the_dev_overlay() -> None:
    """dev-services and dev-local-down add the overlay; deployment tasks do not."""
    tasks = yaml.safe_load((REPO_ROOT / "Taskfile.yaml").read_text())["tasks"]

    def commands(name: str) -> list[str]:
        return [command for command in tasks[name]["cmds"] if isinstance(command, str)]

    overlay = "docker compose -f compose.yaml -f compose.dev-local.yaml"
    wait_for_mongo, migrate, start = commands("dev-services")
    # Migrations run in a one-off api container once MongoDB is healthy, before the
    # worker starts; never on the host, whose CALIB_DATA_PATH differs from the worker's.
    assert wait_for_mongo == f"{overlay} up -d --wait mongo"
    # The images mount no source, so --build keeps the migrations and the worker at the
    # checkout's code.
    assert migrate == (
        f"{overlay} run --build --rm --no-deps api python -m qdash.dbmodel.migration run --execute"
    )
    # Caddy and the Pi Agent Runtime start with the other development services; the
    # API image does not, and the overlay runs caddy without building the UI image.
    assert start.startswith(f"{overlay} up -d --build ")
    started = set(start.removeprefix(f"{overlay} up -d --build ").split())
    assert {"caddy", "agent-runtime", "prefect-server", "mongo"} <= started
    assert "api" not in started
    assert commands("dev-local-down")[-1] == f"{overlay} down"
    for name in ("deploy", "deploy-local", "deploy-local-emulator"):
        assert all("compose.dev-local.yaml" not in command for command in commands(name))


def _task_script(name: str) -> str:
    tasks = yaml.safe_load((REPO_ROOT / "Taskfile.yaml").read_text())["tasks"]
    [script] = [c for c in tasks[name]["cmds"] if isinstance(c, str)]
    return script


def _run_task_script(name: str, cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """Run a Taskfile command with sh, as go-task runs it, outside any QDash environment."""
    clean = {
        key: value
        for key, value in os.environ.items()
        if key
        not in {
            "DEFAULT_BACKEND",
            "SELECTED_BACKEND",
            "FALLBACK_BACKEND",
            "CALIB_TASKS_PATH",
            "CALIBTASKS_PATH",
            "TASKS_ROOT",
        }
    }
    script = _task_script(name).replace("{{.ROOT_DIR}}", str(REPO_ROOT))
    return subprocess.run(  # noqa: S603 - a fixed interpreter and a Taskfile command
        ["sh", "-c", script],  # noqa: S607
        cwd=cwd,
        env={**clean, **env},
        capture_output=True,
        text=True,
        check=False,
    )


def test_deploy_tasks_check_the_config_first() -> None:
    """Every deploy refuses retired settings before it builds or starts anything."""
    tasks = yaml.safe_load((REPO_ROOT / "Taskfile.yaml").read_text())["tasks"]
    for name in ("deploy", "deploy-local", "deploy-image"):
        assert tasks[name]["cmds"][0] == {"task": "check-deploy-config"}, name
    # The emulator task sets DEFAULT_BACKEND itself, so it checks everything else.
    assert tasks["deploy-local-emulator"]["cmds"][:2] == [
        {"task": "check-plugins-config"},
        {"task": "check-calib-tasks-path"},
    ]
    assert tasks["check-deploy-config"]["cmds"] == [
        {"task": "check-plugins-config"},
        {"task": "check-env-config"},
    ]


def test_deploy_does_not_restart_the_api() -> None:
    """A restart would run the migrations again; the worker already waits for a healthy API."""
    tasks = yaml.safe_load((REPO_ROOT / "Taskfile.yaml").read_text())["tasks"]
    commands = [c for c in tasks["deploy"]["cmds"] if isinstance(c, str)]
    assert not any("restart api" in command or "sleep" in command for command in commands)


# Each case resolves as `docker compose config` resolves DEFAULT_BACKEND (Compose v5.5.0).
@pytest.mark.parametrize(
    ("env_text", "shell", "ok"),
    [
        ('DEFAULT_BACKEND="fake"\n', {}, False),
        ("DEFAULT_BACKEND='fake'  # retired\n", {}, False),
        ("export DEFAULT_BACKEND=fake\n", {}, False),
        ('DEFAULT_BACKEND="fake"# no space before the comment\n', {}, False),
        ("SELECTED_BACKEND=fake\nDEFAULT_BACKEND=${SELECTED_BACKEND}\n", {}, False),
        ("DEFAULT_BACKEND=$SELECTED_BACKEND\n", {"SELECTED_BACKEND": "fake"}, False),
        # A reference resolves from the shell before the file's own assignment.
        (
            "SELECTED_BACKEND=qubex\nDEFAULT_BACKEND=${SELECTED_BACKEND}\n",
            {"SELECTED_BACKEND": "fake"},
            False,
        ),
        ("DEFAULT_BACKEND=${UNSET_BACKEND:-fake}\n", {}, False),
        # Nested references balance their braces and expand recursively.
        ("DEFAULT_BACKEND=${SELECTED_BACKEND:-${FALLBACK_BACKEND:-fake}}\n", {}, False),
        ('DEFAULT_BACKEND="${SELECTED_BACKEND:-${FALLBACK_BACKEND:-fake}}"\n', {}, False),
        (
            "SELECTED_BACKEND=1\nDEFAULT_BACKEND=${SELECTED_BACKEND:+${FALLBACK_BACKEND:-fake}}\n",
            {},
            False,
        ),
        (
            "FALLBACK_BACKEND=qubex\nDEFAULT_BACKEND=${SELECTED_BACKEND:-${FALLBACK_BACKEND:-fake}}\n",
            {},
            True,
        ),
        (
            "DEFAULT_BACKEND=${SELECTED_BACKEND:-${FALLBACK_BACKEND:-fake}}\n",
            {"SELECTED_BACKEND": "qubex"},
            True,
        ),
        ("DEFAULT_BACKEND=qubex_emulator\n", {}, True),
        ('DEFAULT_BACKEND="qubex"\n', {}, True),
        # Unquoted, a # without whitespace before it is part of the value.
        ("DEFAULT_BACKEND=fake#x\n", {}, True),
        # Single quotes keep the reference literal.
        ("SELECTED_BACKEND=fake\nDEFAULT_BACKEND='${SELECTED_BACKEND}'\n", {}, True),
        ("DEFAULT_BACKEND=qubex_emulator\n", {"DEFAULT_BACKEND": "fake"}, False),
        ("DEFAULT_BACKEND=fake\n", {"DEFAULT_BACKEND": "qubex_emulator"}, True),
        # An empty export still wins over .env, as it does for Compose.
        ("DEFAULT_BACKEND=fake\n", {"DEFAULT_BACKEND": ""}, True),
        ("", {}, True),
    ],
)
def test_check_default_backend_refuses_fake(
    tmp_path: Path, env_text: str, shell: dict[str, str], *, ok: bool
) -> None:
    (tmp_path / ".env").write_text(env_text)
    env = shell

    result = _run_task_script("check-env-config", tmp_path, env)

    assert (result.returncode == 0) is ok
    if not ok:
        assert "DEFAULT_BACKEND=fake is no longer supported" in result.stderr
        assert "keep ENV unchanged" in result.stderr


def _make_custom_task_dirs(root: Path) -> None:
    """Create the custom task directories the accepted cases name, each with a backend."""
    for directory in (
        "custom_tasks",
        "my_custom_tasks",
        "lab/calibtasks",
        "src/qdash/workflow/calibtasks/qubex",
        "config/src/qdash/workflow/calibtasks",
    ):
        (root / directory / "qubex").mkdir(parents=True)


# The 1.11.0 .env.example set CALIB_TASKS_PATH="./src/qdash/workflow/calibtasks", which now
# names the core package without tasks and hides the plugins' built-in task catalog.
@pytest.mark.parametrize(
    ("env_text", "shell", "ok"),
    [
        ('CALIB_TASKS_PATH="./src/qdash/workflow/calibtasks"\n', {}, False),
        ("CALIB_TASKS_PATH=src/qdash/workflow/calibtasks\n", {}, False),
        ("CALIB_TASKS_PATH=./src/qdash/workflow/calibtasks/  # tasks\n", {}, False),
        ("CALIB_TASKS_PATH=./src/qdash/../qdash/workflow/calibtasks\n", {}, False),
        ("CALIB_TASKS_PATH={root}/src/qdash/workflow/calibtasks\n", {}, False),
        (
            "CALIB_TASKS_PATH=${{TASKS_ROOT}}/workflow/calibtasks\n",
            {"TASKS_ROOT": "./src/qdash"},
            False,
        ),
        ("CALIBTASKS_PATH=./src/qdash/workflow/calibtasks\n", {}, False),
        # Compose mounts ${CALIB_TASKS_PATH:-${CALIBTASKS_PATH:-...}}: the legacy name counts
        # only while CALIB_TASKS_PATH is unset or empty.
        (
            "CALIB_TASKS_PATH=./custom_tasks\nCALIBTASKS_PATH=./src/qdash/workflow/calibtasks\n",
            {},
            True,
        ),
        (
            'CALIB_TASKS_PATH=""\nCALIBTASKS_PATH=./src/qdash/workflow/calibtasks\n',
            {},
            False,
        ),
        (
            "CALIBTASKS_PATH=./src/qdash/workflow/calibtasks\n",
            {"CALIB_TASKS_PATH": "{root}/lab/calibtasks"},
            True,
        ),
        (
            "CALIB_TASKS_PATH=./src/qdash/workflow/calibtasks\nCALIBTASKS_PATH=./custom_tasks\n",
            {},
            False,
        ),
        ("", {"CALIB_TASKS_PATH": "./src/qdash/workflow/calibtasks"}, False),
        ("CALIB_TASKS_PATH=./my_custom_tasks\n", {}, True),
        ("CALIB_TASKS_PATH={root}/lab/calibtasks\n", {}, True),
        ("CALIB_TASKS_PATH=./src/qdash/workflow/calibtasks/qubex\n", {}, True),
        ('CALIB_TASKS_PATH=""\n', {}, True),
        ("CALIB_TASKS_PATH=\n", {}, True),
        ("", {}, True),
        # A shell value wins over .env, even when it is empty.
        ("CALIB_TASKS_PATH=./src/qdash/workflow/calibtasks\n", {"CALIB_TASKS_PATH": ""}, True),
        (
            "CALIB_TASKS_PATH=./src/qdash/workflow/calibtasks\n",
            {"CALIB_TASKS_PATH": "{root}/lab/calibtasks"},
            True,
        ),
    ],
)
@pytest.mark.parametrize("task", ["check-env-config", "check-calib-tasks-path"])
def test_check_calib_tasks_path_refuses_the_legacy_task_directory(
    tmp_path: Path, task: str, env_text: str, shell: dict[str, str], *, ok: bool
) -> None:
    _make_custom_task_dirs(tmp_path)
    (tmp_path / ".env").write_text(env_text.format(root=tmp_path))
    shell = {key: value.format(root=tmp_path) for key, value in shell.items()}

    result = _run_task_script(task, tmp_path, shell)

    assert (result.returncode == 0) is ok, result.stderr
    if not ok:
        assert "holds no tasks since QDash 1.12.0" in result.stderr
        assert "remove" in result.stderr
        assert "set it to another directory" in result.stderr


# Absolute paths tell the bases apart: resolving against the link target's directory
# (project/config) would accept the first and refuse the second.
@pytest.mark.parametrize(
    ("value", "ok"),
    [
        ("{project}/src/qdash/workflow/calibtasks", False),
        ("{project}/config/src/qdash/workflow/calibtasks", True),
        ("./src/qdash/workflow/calibtasks", False),
        ("./custom_tasks", True),
    ],
)
def test_check_calib_tasks_path_resolves_against_the_env_files_directory(
    tmp_path: Path, value: str, *, ok: bool
) -> None:
    """A .env linked to another directory still resolves paths against the project."""
    project = tmp_path / "project"
    _make_custom_task_dirs(project)
    (project / "config" / "site.env").write_text(
        f"CALIB_TASKS_PATH={value.format(project=project)}\n"
    )
    (project / ".env").symlink_to(Path("config") / "site.env")

    result = _run_task_script("check-env-config", project, {})

    assert (result.returncode == 0) is ok, result.stderr


# The pre-rename CALIB_TASKS_PATH="./src/qdash/workflow/caltasks" passed the legacy check, and
# Compose then mounted an empty directory it created in place of the built-in tasks.
@pytest.mark.parametrize(
    ("entries", "reason"),
    [
        (None, "does not exist"),
        ((), "holds neither a task_catalog.json nor a backend directory"),
        (
            (".hidden/", "__pycache__/", "_private/", "my-tasks/", "class/", "README.md"),
            "holds neither a task_catalog.json nor a backend directory",
        ),
        # A task_catalog.json directory is not a file, so it is not the catalog the API reads.
        (("task_catalog.json/",), "holds neither a task_catalog.json nor a backend directory"),
    ],
    ids=["missing", "empty", "no-backend-directory", "catalog-is-a-directory"],
)
@pytest.mark.parametrize("task", ["check-env-config", "check-calib-tasks-path"])
def test_check_calib_tasks_path_refuses_a_directory_without_tasks(
    tmp_path: Path, task: str, entries: tuple[str, ...] | None, reason: str
) -> None:
    tasks_dir = tmp_path / "src/qdash/workflow/caltasks"
    if entries is not None:
        tasks_dir.mkdir(parents=True)
        for entry in entries:
            if entry.endswith("/"):
                (tasks_dir / entry).mkdir()
            else:
                (tasks_dir / entry).write_text("")
    (tmp_path / ".env").write_text('CALIB_TASKS_PATH="./src/qdash/workflow/caltasks"\n')

    result = _run_task_script(task, tmp_path, {})

    assert result.returncode == 1
    assert f"CALIB_TASKS_PATH=./src/qdash/workflow/caltasks names {tasks_dir}" in result.stderr
    assert reason in result.stderr
    assert "remove CALIB_TASKS_PATH from .env" in result.stderr
    assert "CALIB_TASKS_EXTRA_PATHS" in result.stderr


# The API refuses a backend directory that resolves outside the task directory, and the link
# dangles inside the container's bind mount.
@pytest.mark.parametrize(
    ("link", "target"),
    [
        ("qubex", "../outside"),
        ("task_catalog.json", "../outside.json"),
        ("qubex", "missing"),
        ("qubex", "."),
    ],
    ids=["backend-outside", "catalog-outside", "dangling", "the-root-itself"],
)
def test_check_calib_tasks_path_refuses_links_out_of_the_directory(
    tmp_path: Path, link: str, target: str
) -> None:
    (tmp_path / "outside" / "qubex").mkdir(parents=True)
    (tmp_path / "outside.json").write_text("{}")
    tasks_dir = tmp_path / "lab_tasks"
    tasks_dir.mkdir()
    (tasks_dir / link).symlink_to(target)
    (tmp_path / ".env").write_text("CALIB_TASKS_PATH=./lab_tasks\n")

    result = _run_task_script("check-env-config", tmp_path, {})

    assert result.returncode == 1
    assert "holds neither a task_catalog.json nor a backend directory" in result.stderr


def test_check_calib_tasks_path_accepts_a_link_inside_the_directory(tmp_path: Path) -> None:
    tasks_dir = tmp_path / "lab_tasks"
    (tasks_dir / "shared" / "qubex_v2").mkdir(parents=True)
    (tasks_dir / "qubex").symlink_to(Path("shared") / "qubex_v2")
    (tmp_path / ".env").write_text("CALIB_TASKS_PATH=./lab_tasks\n")

    result = _run_task_script("check-env-config", tmp_path, {})

    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root reads any directory"
)
def test_check_calib_tasks_path_reports_an_unreadable_directory(tmp_path: Path) -> None:
    tasks_dir = tmp_path / "lab_tasks"
    (tasks_dir / "qubex").mkdir(parents=True)
    tasks_dir.chmod(0o000)
    (tmp_path / ".env").write_text("CALIB_TASKS_PATH=./lab_tasks\n")
    try:
        result = _run_task_script("check-env-config", tmp_path, {})
    finally:
        tasks_dir.chmod(0o755)

    assert result.returncode == 1
    assert "Traceback" not in result.stderr
    assert f"CALIB_TASKS_PATH=./lab_tasks names {tasks_dir}, which cannot be read" in (
        result.stderr
    )
    assert "remove CALIB_TASKS_PATH from .env" in result.stderr


def test_check_calib_tasks_path_refuses_a_file(tmp_path: Path) -> None:
    (tmp_path / "tasks.py").write_text("")
    (tmp_path / ".env").write_text("CALIBTASKS_PATH=./tasks.py\n")

    result = _run_task_script("check-env-config", tmp_path, {})

    assert result.returncode == 1
    assert "is not a directory" in result.stderr
    assert "remove CALIBTASKS_PATH from .env" in result.stderr


@pytest.mark.parametrize(
    ("entry", "is_dir"),
    [("qubex", True), ("qubex_emulator", True), ("task_catalog.json", False)],
)
def test_check_calib_tasks_path_accepts_a_directory_with_tasks(
    tmp_path: Path, entry: str, *, is_dir: bool
) -> None:
    tasks_dir = tmp_path / "lab_tasks"
    tasks_dir.mkdir()
    (tasks_dir / "__pycache__").mkdir()
    if is_dir:
        (tasks_dir / entry).mkdir()
    else:
        (tasks_dir / entry).write_text("{}")
    (tmp_path / ".env").write_text("CALIB_TASKS_PATH=./lab_tasks\n")

    result = _run_task_script("check-env-config", tmp_path, {})

    assert result.returncode == 0, result.stderr


def test_the_emulator_check_skips_only_default_backend(tmp_path: Path) -> None:
    """deploy-local-emulator sets DEFAULT_BACKEND itself, but still refuses the task path."""
    (tmp_path / ".env").write_text("DEFAULT_BACKEND=fake\n")
    assert _run_task_script("check-calib-tasks-path", tmp_path, {}).returncode == 0

    (tmp_path / ".env").write_text(
        'DEFAULT_BACKEND=fake\nCALIB_TASKS_PATH="./src/qdash/workflow/calibtasks"\n'
    )
    emulator = _run_task_script("check-calib-tasks-path", tmp_path, {})
    full = _run_task_script("check-env-config", tmp_path, {})

    assert emulator.returncode == 1
    assert "DEFAULT_BACKEND" not in emulator.stderr
    assert "CALIB_TASKS_PATH" in emulator.stderr
    assert full.returncode == 1
    assert "DEFAULT_BACKEND=fake" in full.stderr
    assert "CALIB_TASKS_PATH" in full.stderr


@pytest.mark.parametrize(
    ("files", "ok"),
    [
        ((), True),
        (("backend.yaml",), False),
        (("plugins.yaml",), True),
        (("backend.yaml", "plugins.yaml"), True),
    ],
)
def test_check_plugins_config_refuses_a_lone_backend_yaml(
    tmp_path: Path, files: tuple[str, ...], *, ok: bool
) -> None:
    app = tmp_path / "config" / "app"
    app.mkdir(parents=True)
    for name in files:
        (app / name).write_text("{}\n")

    result = _run_task_script("check-plugins-config", tmp_path, {})

    assert (result.returncode == 0) is ok
    if not ok:
        assert "rename it to config/app/plugins.yaml" in result.stderr


def test_source_deploys_remove_orphaned_containers() -> None:
    """Source deploys stop containers of renamed services, such as agent-exec.

    deploy-image shares the checkout's .env and Compose project with deploy-local, so it
    must not remove the other stack's containers.
    """
    tasks = yaml.safe_load((REPO_ROOT / "Taskfile.yaml").read_text())["tasks"]

    def up_commands(name: str) -> list[str]:
        return [c for c in tasks[name]["cmds"] if isinstance(c, str) and " up -d" in c]

    for name in ("deploy", "deploy-local", "deploy-local-emulator"):
        [up] = up_commands(name)
        assert "--remove-orphans" in up, name
    [image_up] = up_commands("deploy-image")
    assert "--remove-orphans" not in image_up


def test_dev_processes_leave_the_ingress_port_to_caddy() -> None:
    """Vite listens on UI_DEV_PORT, and dev-local-down never stops UI_PORT's listener."""
    tasks = yaml.safe_load((REPO_ROOT / "Taskfile.yaml").read_text())["tasks"]
    ui = "\n".join(tasks["dev-ui-local"]["cmds"])
    down = "\n".join(c for c in tasks["dev-local-down"]["cmds"] if isinstance(c, str))

    assert 'bun run dev --host "$bind" --port "${UI_DEV_PORT:-5713}"' in ui
    assert "UI_PORT" not in ui
    assert 'stop_port "${UI_DEV_PORT:-5713}" "UI"' in down
    assert 'stop_port "${UI_PORT' not in down
    # The Next.js rewrites these variables once configured are gone.
    for name in ("dev-api-local", "dev-ui-local"):
        assert "INTERNAL_" not in "\n".join(tasks[name]["cmds"])


def test_prefect_ui_moves_under_prefect_while_services_keep_its_api(tmp_path: Path) -> None:
    """The browser uses /prefect and /prefect/api; services keep Prefect's /api."""
    services = render(tmp_path)["services"]

    prefect = environment(services["prefect-server"])
    assert prefect["PREFECT_SERVER_UI_SERVE_BASE"] == "/prefect"
    assert prefect["PREFECT_SERVER_UI_API_URL"] == "/prefect/api"
    assert prefect["PREFECT_SERVER_API_CSRF_PROTECTION_ENABLED"] == "true"
    for name in ("api", "user-flow-worker"):
        assert environment(services[name])["PREFECT_API_URL"] == "http://prefect-server:4200/api"


def test_ui_image_ignores_browser_urls_from_env(tmp_path: Path) -> None:
    """Old NEXT_PUBLIC_* URLs in .env cannot point the browser past Caddy."""
    env = (
        LEGACY_ENV.replace("NEXT_PUBLIC_API_URL=/api", "NEXT_PUBLIC_API_URL=http://host:5715")
        + "API_URL=http://host:5715\n"
    )
    caddy = render(tmp_path, env)["services"]["caddy"]

    # Caddy serves the UI itself: no separate UI service or upstream.
    assert "ui" not in render(tmp_path, env)["services"]
    assert "QDASH_UI_UPSTREAM" not in environment(caddy)
    # The image takes no build arguments, and Caddy reads no .env, so the browser keeps
    # the default API URL /api, which Caddy proxies.
    assert "args" not in caddy["build"]
    assert "env_file" not in caddy
    assert not {"API_URL", "NEXT_PUBLIC_API_URL", "NEXT_PUBLIC_PREFECT_URL"} & set(
        environment(caddy)
    )
    assert "ARG" not in UI_DOCKERFILE.read_text().split()
    # A plain `docker compose up -d` rebuilds the UI instead of reusing an old image.
    assert caddy["pull_policy"] == "build"


@pytest.mark.parametrize(
    ("extra_env", "theme"),
    [
        ("", "light"),
        ("NEXT_PUBLIC_DEFAULT_THEME=dark\n", "dark"),
        ("NEXT_PUBLIC_DEFAULT_THEME=dark\nDEFAULT_THEME=dracula\n", "dracula"),
    ],
    ids=["legacy-default", "legacy-name", "new-name-wins"],
)
def test_caddy_gets_the_ui_runtime_settings(tmp_path: Path, extra_env: str, theme: str) -> None:
    """ENV and the default theme reach the image's entry point, which writes them for the UI."""
    env = LEGACY_ENV.replace("NEXT_PUBLIC_DEFAULT_THEME=light\n", "") + extra_env
    caddy = environment(render(tmp_path, env)["services"]["caddy"])

    assert caddy["ENV"] == "dev-fake"
    assert caddy["DEFAULT_THEME"] == theme


def test_custom_ports_follow_env(tmp_path: Path) -> None:
    """A non-default UI_PORT moves the entry point; Caddy follows the API port."""
    env = LEGACY_ENV.replace("UI_PORT=5714", "UI_PORT=8080").replace(
        "API_PORT=5715", "API_PORT=5730"
    )
    compose = render(tmp_path, env)
    services = compose["services"]

    assert published(compose)["caddy"] == {("", "8080", 80)}
    assert environment(services["caddy"]) == {
        "QDASH_API_UPSTREAM": "api:5730",
        "QDASH_AGENT_RUNTIME_UPSTREAM": "agent-runtime:8002",
        "CLIENT_URL": "http://localhost:8080",
        "ENV": "dev-fake",
        "DEFAULT_THEME": "light",
    }
    assert "--port 5730" in " ".join(services["api"]["command"])


# The API mounts the tasks only for the Agent's source search and, when CALIB_TASKS_PATH
# is set, reads custom tasks from there; built-in tasks come from its catalog manifest. The
# worker imports the built-in tasks from its installed qdash wheel and mounts none.
API_CUSTOM_TASKS = "/app/source/qdash/workflow/calibtasks"
CALIBTASKS_TARGETS = {"api": (API_CUSTOM_TASKS,)}
LEGACY_WORKER_TASKS = "/app/qdash/workflow/calibtasks"


@pytest.mark.parametrize(
    ("settings", "expected"),
    [
        ({"CALIB_TASKS_PATH": "/srv/tasks"}, "/srv/tasks"),
        ({"CALIB_TASKS_PATH": "/srv/tasks", "CALIBTASKS_PATH": "/srv/legacy"}, "/srv/tasks"),
        ({"CALIBTASKS_PATH": "/srv/legacy"}, "/srv/legacy"),
        ({}, str(REPO_ROOT / "src/qdash/workflow/calibtasks")),
    ],
    ids=["new-name", "new-name-wins", "legacy-name", "default"],
)
def test_services_mount_calibtasks_from_calib_tasks_path(
    tmp_path: Path, settings: dict[str, str], expected: str
) -> None:
    """CALIB_TASKS_PATH, the name the Python services read, sets the API's task mount.

    The earlier Compose-only name CALIBTASKS_PATH still works when the new one is unset.
    """
    env = LEGACY_ENV + "".join(f"{key}={value}\n" for key, value in settings.items())
    services = render(tmp_path, env)["services"]

    for name, targets in CALIBTASKS_TARGETS.items():
        sources = {volume["target"]: volume["source"] for volume in services[name]["volumes"]}
        assert {target: sources.get(target) for target in targets} == dict.fromkeys(
            targets, expected
        ), name
    for name in ("api", "user-flow-worker"):
        targets = {volume["target"] for volume in services[name]["volumes"]}
        assert LEGACY_WORKER_TASKS not in targets, name


@pytest.mark.parametrize(
    ("settings", "expected"),
    [
        ({"CALIB_TASKS_PATH": "/srv/tasks"}, (API_CUSTOM_TASKS, "")),
        ({"CALIBTASKS_PATH": "/srv/legacy"}, ("", API_CUSTOM_TASKS)),
        ({}, ("", "")),
    ],
    ids=["new-name", "legacy-name", "default"],
)
def test_api_reads_task_sources_only_from_a_custom_directory(
    tmp_path: Path, settings: dict[str, str], expected: tuple[str, str]
) -> None:
    """Unset, the API serves its built-in manifest; set, it reads the mounted directory."""
    env = LEGACY_ENV + "".join(f"{key}={value}\n" for key, value in settings.items())
    api_environment = environment(render(tmp_path, env)["services"]["api"])

    assert (api_environment["CALIB_TASKS_PATH"], api_environment["CALTASKS_PATH"]) == expected


@pytest.mark.parametrize(
    ("settings", "expected"),
    [
        (
            {"CALIB_TASKS_EXTRA_PATHS": "/app/plugins/calibtasks:/app/plugins/more"},
            "/app/plugins/calibtasks:/app/plugins/more",
        ),
        ({}, ""),
    ],
    ids=["set", "default"],
)
def test_api_and_worker_read_the_same_extra_task_paths(
    tmp_path: Path, settings: dict[str, str], expected: str
) -> None:
    """Custom task directories add to the built-in tasks without replacing their mounts."""
    env = LEGACY_ENV + "".join(f"{key}={value}\n" for key, value in settings.items())
    services = render(tmp_path, env)["services"]

    for name in ("api", "user-flow-worker"):
        assert environment(services[name])["CALIB_TASKS_EXTRA_PATHS"] == expected, name
    for name, targets in CALIBTASKS_TARGETS.items():
        sources = {volume["target"]: volume["source"] for volume in services[name]["volumes"]}
        assert {target: sources.get(target) for target in targets} == dict.fromkeys(
            targets, str(REPO_ROOT / "src/qdash/workflow/calibtasks")
        ), name
    assert environment(services["api"])["CALIB_TASKS_PATH"] == ""


# The services the root Dockerfile builds, by the target each one runs.
IMAGE_TARGETS = {"api": "api", "user-flow-worker": "worker"}
# Mount targets of the source trees the images used to import from; the wheel images import
# from their installed packages, so a mount there would shadow nothing and is a stale leftover.
SOURCE_MOUNT_PREFIXES = ("/app/qdash", "/app/sdk", "/app/plugins/qdash-")


@pytest.mark.parametrize(("service", "target"), IMAGE_TARGETS.items())
def test_services_run_the_installed_wheels_of_the_root_dockerfile(
    tmp_path: Path, service: str, target: str
) -> None:
    """The api and worker build from the root Dockerfile and mount no importable source.

    A source mount over a path such as /app/qdash would leave the image running its installed
    qdash wheel anyway, so the rendered stack must have none; the read-only source under
    /app/source/qdash is for the Agent's search only.
    """
    rendered = render(tmp_path)["services"][service]
    targets = {volume["target"] for volume in rendered["volumes"]}

    assert rendered["build"]["dockerfile"] == "./Dockerfile"
    assert rendered["build"]["target"] == target
    assert rendered["build"]["args"] == {"QDASH_VERSION": ""}
    assert not [t for t in targets if t.startswith(SOURCE_MOUNT_PREFIXES)], service
    assert {"/app/config", "/app/config.d", "/app/calib_data", "/app/logs"} <= targets


def test_the_worker_starts_through_the_qdash_command(tmp_path: Path) -> None:
    worker = render(tmp_path)["services"]["user-flow-worker"]

    assert worker["command"] == ["qdash", "worker", "start"]


def test_only_the_worker_loads_the_prefect_logging_settings(tmp_path: Path) -> None:
    """prefect.yaml opens the worker log file, so only the worker loads it."""
    services = render(tmp_path)["services"]

    assert (
        environment(services["user-flow-worker"])["PREFECT_LOGGING_SETTINGS_PATH"]
        == "/app/config/app/logging/prefect.yaml"
    )
    for name, service in services.items():
        if name != "user-flow-worker":
            assert "PREFECT_LOGGING_SETTINGS_PATH" not in environment(service), name
    dockerfile = (REPO_ROOT / "Dockerfile").read_text()
    assert "PREFECT_LOGGING_SETTINGS_PATH" not in dockerfile


MONGO_CLIENTS = ("user-flow-worker", "api")


@pytest.mark.parametrize(
    ("extra_env", "username", "password"),
    [
        ("", "root", "example"),
        (
            "MONGO_INITDB_ROOT_USERNAME=admin\nMONGO_INITDB_ROOT_PASSWORD=secret\n",
            "admin",
            "secret",
        ),
    ],
    ids=["defaults", "from-env"],
)
def test_mongo_and_its_clients_share_credentials(
    tmp_path: Path, extra_env: str, username: str, password: str
) -> None:
    """MongoDB and every service that connects to it get the same root credentials.

    A minimal .env without credentials still renders, and the clients use the
    defaults MongoDB was initialized with instead of connecting unauthenticated.
    """
    services = render(tmp_path, "MONGO_VERSION=9.0.8\n" + extra_env)["services"]

    mongo = environment(services["mongo"])
    assert (mongo["MONGO_INITDB_ROOT_USERNAME"], mongo["MONGO_INITDB_ROOT_PASSWORD"]) == (
        username,
        password,
    )
    # The development stack ships no MongoDB web console.
    assert "mongo-express" not in services
    for name in MONGO_CLIENTS:
        client = environment(services[name])
        assert (client["MONGO_INITDB_ROOT_USERNAME"], client["MONGO_INITDB_ROOT_PASSWORD"]) == (
            username,
            password,
        ), name


def env_example_names(example: str) -> set[str]:
    """Return the variable names an .env example sets or shows commented out."""
    names = set()
    for line in (REPO_ROOT / example).read_text().splitlines():
        assignment = line.removeprefix("#").strip()
        name, separator, _ = assignment.partition("=")
        if separator and name.isidentifier() and name.isupper():
            names.add(name)
    return names


# Settings only the prebuilt-image deployment exposes: the image registry. Host data paths,
# QDASH_PORT, QDASH_CONFIG_OVERRIDE_DIR, and QDASH_VERSION (for `task deploy-image`) are in
# both, so one .env serves both stacks.
DEPLOY_ONLY_ENV = {"QDASH_IMAGE_REGISTRY"}
# Settings only a repository checkout uses, for its development tasks.
REPOSITORY_ONLY_ENV = {"KNOWLEDGE_REPO_URL"}


def test_env_examples_list_the_same_variables() -> None:
    """The repository and deploy examples differ only in the settings each one owns."""
    repository = env_example_names(".env.example")
    deploy = env_example_names("deploy/.env.example")

    assert {"QDASH_SLOW_REQUEST_MS", "QUBEX_CONFIGURATION_MODE"} <= repository
    assert deploy - repository == DEPLOY_ONLY_ENV
    assert repository - deploy == REPOSITORY_ONLY_ENV


def test_caddy_gets_client_url_and_the_api_trusts_its_scheme(tmp_path: Path) -> None:
    """Caddy derives the browser scheme from CLIENT_URL; the API uses the header it sets."""
    env = LEGACY_ENV.replace(
        "CLIENT_URL=http://localhost:${UI_PORT}", "CLIENT_URL=https://qdash.example.com"
    )
    services = render(tmp_path, env)["services"]

    assert environment(services["caddy"])["CLIENT_URL"] == "https://qdash.example.com"
    command = services["api"]["command"]
    assert command[command.index("--forwarded-allow-ips") + 1] == "*"

    without_client_url = LEGACY_ENV.replace("CLIENT_URL=http://localhost:${UI_PORT}\n", "")
    caddy = render(tmp_path, without_client_url)["services"]["caddy"]
    assert environment(caddy)["CLIENT_URL"] == ""


def test_caddy_runs_the_ui_image_with_the_repository_caddyfile(tmp_path: Path) -> None:
    """Caddy builds ui/Dockerfile, which bakes in config/caddy/, and gets no .env secrets."""
    caddy = render(tmp_path)["services"]["caddy"]

    assert caddy["build"]["context"] == str(REPO_ROOT)
    assert caddy["build"]["dockerfile"] == "./ui/Dockerfile"
    assert "env_file" not in caddy
    assert not caddy.get("volumes")
    assert set(caddy["depends_on"]) == {"api", "prefect-server"}
    dockerfile = UI_DOCKERFILE.read_text()
    assert "COPY ./config/caddy/Caddyfile ./config/caddy/Caddyfile.common /etc/caddy/" in dockerfile
    assert 'ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]' in dockerfile


def mongo_image(tmp_path: Path, env: str) -> str:
    """Return the image Compose resolves for the mongo service."""
    return cast("str", render(tmp_path, env)["services"]["mongo"]["image"])


def without_mongo_version(env: str) -> str:
    """Return the .env content with its MONGO_VERSION line removed."""
    return "".join(
        line for line in env.splitlines(keepends=True) if not line.startswith("MONGO_VERSION=")
    )


@pytest.mark.parametrize("value", [None, ""], ids=["missing", "empty"])
@pytest.mark.parametrize(
    "files",
    [(REPO_ROOT / "compose.yaml",), (REPO_ROOT / "compose.yaml", DEV_OVERLAY)],
    ids=["compose", "dev-overlay"],
)
def test_compose_refuses_an_env_without_mongo_version(
    tmp_path: Path, value: str | None, files: tuple[Path, ...]
) -> None:
    """Without a release in .env, Compose fails before it creates any container."""
    env = without_mongo_version(LEGACY_ENV)
    assert "MONGO_VERSION" not in env
    if value is not None:
        env += f"MONGO_VERSION={value}\n"

    result = run_config(tmp_path, env, files=files)

    assert result.returncode != 0
    assert "Set MONGO_VERSION in .env" in result.stderr


@pytest.mark.parametrize("example", [".env.example", "deploy/.env.example"])
def test_env_examples_start_the_emulator_without_hardware(example: str) -> None:
    """A .env copied unchanged runs the Qubex emulator, which needs no qubex configuration."""
    lines = (REPO_ROOT / example).read_text().splitlines()
    assert 'DEFAULT_BACKEND="qubex_emulator"' in lines


@pytest.mark.parametrize(
    ("example", "compose_file"),
    [(".env.example", "compose.yaml"), ("deploy/.env.example", "deploy/compose.yaml")],
    ids=["repository", "deploy"],
)
def test_env_examples_pin_new_installations_to_mongodb_9(
    tmp_path: Path, example: str, compose_file: str
) -> None:
    """A .env copied from either example starts MongoDB 9.0.8 without other edits."""
    env = (REPO_ROOT / example).read_text()
    compose = render(tmp_path, env, files=(REPO_ROOT / compose_file,))

    assert compose["services"]["mongo"]["image"] == "mongo:9.0.8"


@pytest.mark.parametrize(
    ("example", "compose_file"),
    [(".env.example", "compose.yaml"), ("deploy/.env.example", "deploy/compose.yaml")],
    ids=["repository", "deploy"],
)
def test_containers_pin_their_data_and_config_paths(
    tmp_path: Path, example: str, compose_file: str
) -> None:
    """The API and worker see the mount points, never the host paths .env names.

    Both read .env, where CALIB_DATA_PATH is the host directory mounted at
    /app/calib_data and QDASH_CONFIG_OVERRIDE_DIR (or the legacy QDASH_CONFIG_OVERRIDE_PATH)
    the one mounted at /app/config.d, and both follow CALIB_DATA_PATH, QDASH_CONFIG_DIR and
    QDASH_CONFIG_OVERRIDE_DIR when set.
    """
    env = (REPO_ROOT / example).read_text()
    env += "CALIB_DATA_PATH=/srv/qdash/calib_data\nQDASH_CONFIG_DIR=/srv/qdash/config\n"
    env += "QDASH_CONFIG_OVERRIDE_PATH=/srv/qdash/config.local\n"
    env += "QDASH_CONFIG_OVERRIDE_DIR=/srv/qdash/config.local\n"
    services = render(tmp_path, env, "agent", files=(REPO_ROOT / compose_file,))["services"]

    for name in ("api", "user-flow-worker"):
        assert environment(services[name])["CALIB_DATA_PATH"] == "/app/calib_data", name
        assert environment(services[name])["QDASH_CONFIG_DIR"] == "/app/config", name
        volumes = {volume["target"]: volume["source"] for volume in services[name]["volumes"]}
        assert volumes["/app/calib_data"] == "/srv/qdash/calib_data", name
    for name in ("api", "user-flow-worker", "agent-runtime"):
        env_vars = environment(services[name])
        assert env_vars["QDASH_CONFIG_OVERRIDE_DIR"] == "/app/config.d", name
        volumes = {volume["target"]: volume for volume in services[name]["volumes"]}
        assert volumes["/app/config.d"]["source"] == "/srv/qdash/config.local", name
        assert volumes["/app/config.d"]["read_only"] is True, name


def _without_tree_vars(example: str) -> str:
    lines = (REPO_ROOT / example).read_text().splitlines(keepends=True)
    return "".join(
        line for line in lines if not line.startswith(("QUBEX_CONFIG_PATH=", "CONFIG_PATH="))
    )


@pytest.mark.parametrize(
    ("example", "compose_file", "default"),
    [
        (".env.example", "compose.yaml", "data/plugins/qubex"),
        ("deploy/.env.example", "deploy/compose.yaml", "deploy/data/plugins/qubex"),
    ],
    ids=["repository", "deploy"],
)
@pytest.mark.parametrize(
    ("tree_env", "source"),
    [
        ("QUBEX_CONFIG_PATH=/srv/qubex-new\nCONFIG_PATH=/srv/qubex-old\n", "/srv/qubex-new"),
        ("CONFIG_PATH=/srv/qubex-old\n", "/srv/qubex-old"),
        ("", None),
    ],
    ids=["canonical-wins", "legacy-only", "default"],
)
def test_the_qubex_tree_mount_prefers_qubex_config_path(
    tmp_path: Path,
    example: str,
    compose_file: str,
    default: str,
    tree_env: str,
    source: str | None,
) -> None:
    """QUBEX_CONFIG_PATH names the mounted tree; the legacy CONFIG_PATH still works."""
    env = _without_tree_vars(example) + tree_env
    services = render(tmp_path, env, "agent", files=(REPO_ROOT / compose_file,))["services"]

    for name in ("api", "user-flow-worker"):
        volumes = {volume["target"]: volume["source"] for volume in services[name]["volumes"]}
        expected = source if source is not None else str(REPO_ROOT / default)
        assert volumes["/app/config/qubex-config"] == expected, name


DATA_LAYOUT_VARIABLES = (
    "CALIB_DATA_PATH=",
    "MONGO_DATA_PATH=",
    "POSTGRES_DATA_PATH=",
    "QUBEX_CONFIG_PATH=",
    "CONFIG_PATH=",
    "QDASH_CONFIG_OVERRIDE_DIR=",
    "QDASH_CONFIG_OVERRIDE_PATH=",
)


@pytest.mark.parametrize(
    ("example", "compose_file", "project"),
    [
        (".env.example", "compose.yaml", REPO_ROOT),
        ("deploy/.env.example", "deploy/compose.yaml", REPO_ROOT / "deploy"),
    ],
    ids=["repository", "deploy"],
)
def test_host_data_defaults_to_the_data_layout(
    tmp_path: Path, example: str, compose_file: str, project: Path
) -> None:
    """Both stacks keep their host data under ./data and overrides in ./config.d by default."""
    lines = (REPO_ROOT / example).read_text().splitlines(keepends=True)
    env = "".join(line for line in lines if not line.startswith(DATA_LAYOUT_VARIABLES))
    services = render(tmp_path, env, "agent", files=(REPO_ROOT / compose_file,))["services"]

    def sources(name: str) -> dict[str, str]:
        return {volume["target"]: volume["source"] for volume in services[name]["volumes"]}

    assert sources("mongo")["/data/db"] == str(project / "data/mongo")
    assert sources("postgres")["/var/lib/postgresql/data"] == str(project / "data/postgres")
    for name in ("api", "user-flow-worker"):
        volumes = sources(name)
        assert volumes["/app/calib_data"] == str(project / "data/calib"), name
        assert volumes["/app/config/qubex-config"] == str(project / "data/plugins/qubex"), name
        assert volumes["/app/config.d"] == str(project / "config.d"), name


@pytest.mark.parametrize(
    ("example", "compose_file"),
    [(".env.example", "compose.yaml"), ("deploy/.env.example", "deploy/compose.yaml")],
    ids=["repository", "deploy"],
)
def test_containers_never_see_a_host_qubex_tree(
    tmp_path: Path, example: str, compose_file: str
) -> None:
    """.env reaches the containers, but they read the tree only at its mount point."""
    env = _without_tree_vars(example)
    env += "QUBEX_CONFIG_PATH=/srv/qubex-new\nCONFIG_PATH=/srv/qubex-old\n"
    services = render_resolved(tmp_path, REPO_ROOT / compose_file, env, {})["services"]

    for name in ("api", "user-flow-worker"):
        env_vars = environment(services[name])
        assert env_vars["QUBEX_CONFIG_PATH"] == "/app/config/qubex-config", name
        assert env_vars["CONFIG_PATH"] == "", name


def test_repository_env_example_selects_the_dev_stack_and_the_emulator(tmp_path: Path) -> None:
    """A .env copied from .env.example names the stack dev and runs the Qubex emulator."""
    compose = render(tmp_path, (REPO_ROOT / ".env.example").read_text())

    assert compose["name"] == "dev"
    assert environment(compose["services"]["caddy"])["ENV"] == "dev"
    assert environment(compose["services"]["api"])["DEFAULT_BACKEND"] == "qubex_emulator"


def test_caddy_env_defaults_to_dev(tmp_path: Path) -> None:
    """Without ENV in .env, Caddy reports the dev environment."""
    env = LEGACY_ENV.replace('ENV="dev-fake"\n', "")
    caddy = environment(render(tmp_path, env)["services"]["caddy"])

    assert caddy["ENV"] == "dev"


@pytest.mark.parametrize("version", ["7.0.12", "8.0.38", "8.3.17", "9.0.8"])
def test_mongo_version_in_env_selects_the_image(tmp_path: Path, version: str) -> None:
    """An existing deployment pins its running release, or each upgrade step, in .env."""
    env = without_mongo_version(LEGACY_ENV) + f"MONGO_VERSION={version}\n"

    assert mongo_image(tmp_path, env) == f"mongo:{version}"
    overlay = render(tmp_path, env, files=(REPO_ROOT / "compose.yaml", DEV_OVERLAY))
    assert overlay["services"]["mongo"]["image"] == f"mongo:{version}"


def test_shell_mongo_version_overrides_env(tmp_path: Path) -> None:
    """A MONGO_VERSION exported in the shell takes precedence over .env."""
    result = run_config(tmp_path, LEGACY_ENV, shell_env={"MONGO_VERSION": "8.0.38"})

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["services"]["mongo"]["image"] == "mongo:8.0.38"


def free_port() -> int:
    """Return a TCP port that is free on all interfaces right now."""
    with socket.socket() as reservation:
        reservation.bind(("", 0))
        return cast("int", reservation.getsockname()[1])


# Loaded with compose.yaml by name. `ui` resolves to no container, so the UI answers 502.
SMOKE_CADDY_OVERRIDE = """\
services:
  caddy:
    image: %s
    build: !reset null
    pull_policy: missing
    volumes:
      - ./config/caddy/Caddyfile.dev:/etc/caddy/Caddyfile:ro
      - ./config/caddy/Caddyfile.common:/etc/caddy/Caddyfile.common:ro
    environment:
      QDASH_UI_UPSTREAM: ui:5714
"""


@pytest.fixture
def smoke_stacks(tmp_path: Path) -> Iterator[list[tuple[str, int]]]:
    """Start Caddy and MongoDB of two stacks from the repository compose.yaml.

    Both stacks keep every internal port setting of LEGACY_ENV and differ only in
    ENV, UI_PORT and data paths. So that nothing is built, an override runs caddy as
    the development overlay does, proxying the UI to an upstream that is not started:
    Caddy answers 502; the test checks host bindings, not the application.
    """
    if os.environ.get("QDASH_COMPOSE_SMOKE") != "1":
        pytest.skip("set QDASH_COMPOSE_SMOKE=1 to start containers")
    if shutil.which("docker") is None:
        pytest.skip("Docker Compose CLI is not installed")
    run_id = uuid.uuid4().hex[:8]
    stacks: list[tuple[str, int, Path]] = []
    for index in range(2):
        # A copy of the checkout files Compose reads, with its own .env.
        directory = tmp_path / f"stack{index}"
        (directory / "config/caddy").mkdir(parents=True)
        shutil.copy(REPO_ROOT / "compose.yaml", directory / "compose.yaml")
        for name in ("Caddyfile.dev", "Caddyfile.common"):
            shutil.copy(REPO_ROOT / "config/caddy" / name, directory / "config/caddy" / name)
        (directory / "compose.override.yaml").write_text(SMOKE_CADDY_OVERRIDE % ui_image_base())
        project = f"qdash-smoke-{run_id}-{index}"
        ui_port = free_port()
        env = LEGACY_ENV.replace('ENV="dev-fake"', f'ENV="{project}"').replace(
            "UI_PORT=5714", f"UI_PORT={ui_port}"
        )
        env += f"MONGO_DATA_PATH={directory / 'mongo'}\n"
        (directory / ".env").write_text(env)
        stacks.append((project, ui_port, directory))

    def compose(directory: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S603
            ["docker", "compose", *arguments],  # noqa: S607
            capture_output=True,
            check=False,
            cwd=directory,
            env=clean_environment(),
            text=True,
            timeout=300,
        )

    try:
        for _, _, directory in stacks:
            started = compose(directory, "up", "-d", "--no-deps", "--no-build", "caddy", "mongo")
            assert started.returncode == 0, started.stderr
            # Each stack keeps its MongoDB data in its own MONGO_DATA_PATH.
            assert (directory / "mongo").is_dir()
        yield [(project, ui_port) for project, ui_port, _ in stacks]
    finally:
        for _, _, directory in stacks:
            compose(directory, "down", "--volumes", "--remove-orphans")


def test_two_stacks_run_side_by_side(smoke_stacks: list[tuple[str, int]]) -> None:
    """Two real stacks with identical internal ports bind only their own UI_PORT."""
    for project, ui_port in smoke_stacks:
        listed = subprocess.run(  # noqa: S603
            ["docker", "compose", "-p", project, "ps", "--format", "json"],  # noqa: S607
            capture_output=True,
            check=True,
            text=True,
        ).stdout
        services = [json.loads(line) for line in listed.splitlines() if line.strip()]
        assert {service["Service"] for service in services} == {"caddy", "mongo"}
        assert all(service["State"] == "running" for service in services)
        host_ports = {
            publisher["PublishedPort"]
            for service in services
            for publisher in service.get("Publishers") or []
            if publisher.get("PublishedPort")
        }
        assert host_ports == {ui_port}

        # Caddy of this stack answers on its UI_PORT; the absent UI gives 502.
        deadline = time.monotonic() + 30
        while True:
            try:
                connection = http.client.HTTPConnection("127.0.0.1", ui_port, timeout=5)
                connection.request("GET", "/")
                status = connection.getresponse().status
                connection.close()
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.5)
        assert status == 502
