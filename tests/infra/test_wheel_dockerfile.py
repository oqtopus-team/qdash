"""The root Dockerfile builds the QDash images from same-commit wheels; compose.wheel.yaml runs them.

Each role installs wheels of the workspace projects into /app/.venv, with every third-party
package pinned by `uv export --locked`, so nothing imports from a source copy or PYTHONPATH.
The API carries the qubex manifests without the qubex library; worker-base carries no
workspace plugin; worker adds them. compose.wheel.yaml swaps only the api and worker builds
and drops the source mounts, so `docker compose up -d` without it is the rollback.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
import yaml
from packaging.requirements import Requirement
from packaging.version import Version

# The module-scoped compose render must stay in one worker process.
pytestmark = pytest.mark.xdist_group("wheel_dockerfile")

REPO_ROOT = Path(__file__).resolve().parents[2]
DOCKERFILE = REPO_ROOT / "Dockerfile"
ROOT_COMPOSE = REPO_ROOT / "compose.yaml"
WHEEL_COMPOSE = REPO_ROOT / "compose.wheel.yaml"
ENV_EXAMPLE = REPO_ROOT / ".env.example"

WHEEL_SERVICES = {"api": "api", "user-flow-worker": "worker"}
WORKSPACE_PROJECTS = (
    ".",
    "sdks/python",
    "sdks/plugin-python",
    "plugins/qdash-qubex",
    "plugins/qdash-qubex-emulator",
    "plugins/qdash-slack",
)
# Mount targets of the source trees the legacy images import; the wheel images import none.
SOURCE_MOUNT_PREFIXES = ("/app/qdash", "/app/sdk/", "/app/plugins/")


@dataclass
class Stage:
    """One ``FROM`` stage: its base, name, and instructions with continuations joined."""

    base: str
    name: str | None
    instructions: list[str] = field(default_factory=list)

    def lines(self, keyword: str) -> list[str]:
        return [line for line in self.instructions if line.startswith(f"{keyword} ")]


def stages() -> list[Stage]:
    """The Dockerfile's stages, in order, without comments or heredoc bodies."""
    joined: list[str] = []
    pending = ""
    heredoc_end: str | None = None
    for raw in DOCKERFILE.read_text().splitlines():
        line = raw.strip()
        if heredoc_end is not None:
            if line == heredoc_end:
                heredoc_end = None
            continue
        if not line or line.startswith("#"):
            continue
        if line.endswith("\\"):
            pending += line[:-1] + " "
            continue
        joined.append(pending + line)
        pending = ""
        if "<<'" in line:
            heredoc_end = line.split("<<'", 1)[1].split("'", 1)[0]
    result: list[Stage] = []
    for line in joined:
        if line.startswith("FROM "):
            words = line.split()
            name = words[3] if len(words) > 3 and words[2].upper() == "AS" else None
            result.append(Stage(base=words[1], name=name))
        elif result:
            result[-1].instructions.append(line)
    return result


def stage(name: str) -> Stage:
    (found,) = [candidate for candidate in stages() if candidate.name == name]
    return found


def export_line(role: str) -> str:
    (line,) = [
        line for line in stage("requirements").lines("RUN") if f"export-role {role} " in line
    ]
    return line


def test_final_stage_is_the_default_worker() -> None:
    names = [candidate.name for candidate in stages()]

    assert {"api", "worker-base", "worker"} <= set(names)
    assert names[-1] == "worker"
    assert stage("worker").base == "worker-base"
    assert (
        stage("api").base == stage("worker-base").base == "python:${PYTHON_VERSION}-slim-bookworm"
    )
    assert DOCKERFILE.read_text().splitlines().count("ARG PYTHON_VERSION=3.11") == 1


def test_imports_resolve_from_the_installed_environment() -> None:
    instructions = "\n".join(line for candidate in stages() for line in candidate.instructions)

    assert "PYTHONPATH" not in instructions
    assert "__init__.py" not in instructions
    assert "/app/sdk" not in instructions
    for candidate in stages():
        for copy in candidate.lines("COPY"):
            assert not copy.endswith(" /app/qdash"), copy
            assert " /app/plugins/" not in copy, copy


def test_no_stage_uses_the_legacy_dependency_projects() -> None:
    text = DOCKERFILE.read_text()

    for legacy in ("qdash-api", "qdash-workflow"):
        assert f"--package {legacy}" not in text
    assert "uv sync" not in text


def test_requirements_are_exported_from_the_lock() -> None:
    script = DOCKERFILE.read_text().split("/usr/local/bin/export-role\n", 1)[1].split("\nEOF", 1)[0]
    exports = [line for line in script.splitlines() if line.startswith("uv export")]

    assert len(exports) == 2
    assert all("--locked" in line and "--no-dev" in line for line in exports)
    assert "--no-emit-workspace" in exports[0]


def test_roles_install_without_resolution() -> None:
    script = (
        DOCKERFILE.read_text().split("/usr/local/bin/install-role\n", 1)[1].split("\nEOF", 1)[0]
    )
    installs = [line for line in script.splitlines() if line.startswith("uv pip install")]

    assert len(installs) == 2
    assert all("--no-deps" in line for line in installs)


def test_wheels_are_built_for_every_workspace_project() -> None:
    (build,) = stage("wheels").lines("RUN")

    assert "uv build --wheel" in build
    assert "SETUPTOOLS_SCM_PRETEND_VERSION" in build
    for project in WORKSPACE_PROJECTS:
        assert f" {project} " in f" {build.replace(';', ' ')} ", project
        assert (REPO_ROOT / project / "pyproject.toml").is_file()


def default_version() -> str:
    """Run the wheels stage's fallback for an unset QDASH_VERSION against this checkout."""
    (build,) = stage("wheels").lines("RUN")
    code = build.split("python -c '", 1)[1].split("'", 1)[0]
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code],
        capture_output=True,
        check=True,
        cwd=REPO_ROOT,
        text=True,
    )
    return result.stdout.strip()


def test_unset_version_satisfies_the_plugin_sdk_requirement() -> None:
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())
    (sdk,) = [
        requirement
        for requirement in map(Requirement, pyproject["project"]["dependencies"])
        if requirement.name == "qdash-plugin-sdk"
    ]
    version = Version(default_version())
    instructions = " ".join(stage("wheels").instructions)

    assert 'ARG QDASH_VERSION=""' in stage("wheels").lines("ARG")
    assert "0.0.0" not in instructions
    assert version.local == "local"
    assert sdk.specifier.contains(version)
    assert "${QDASH_VERSION:-}" in WHEEL_COMPOSE.read_text()
    assert "QDASH_VERSION:-0.0.0" not in WHEEL_COMPOSE.read_text()


@pytest.mark.parametrize("name", ["api-builder", "worker-base-builder", "worker"])
def test_each_role_checks_its_installed_metadata(name: str) -> None:
    runs = stage(name).lines("RUN")

    assert runs[-1].endswith("&& uv pip check --python /app/.venv/bin/python")


def test_api_installs_the_qubex_manifests_without_the_qubex_library() -> None:
    api_export = export_line("api")
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())
    qubex_extra = [
        Requirement(spec) for spec in pyproject["project"]["optional-dependencies"]["qubex"]
    ]

    assert "--package qdash " in f"{api_export} "
    assert "backend" not in api_export
    assert {requirement.name for requirement in qubex_extra} == {
        "qdash-qubex",
        "qdash-qubex-emulator",
    }
    assert all(not requirement.extras for requirement in qubex_extra)
    assert 'ARG API_UV_EXTRAS="--extra qubex --extra slack"' in stage("requirements").lines("ARG")
    assert "install-role api" in " ".join(stage("api-builder").lines("RUN"))


def test_worker_adds_the_qubex_backend() -> None:
    worker_export = export_line("worker")

    assert "${WORKFLOW_UV_EXTRAS}" in worker_export
    assert '*" --extra qubex "*) backend="--package qdash-qubex --extra backend"' in worker_export
    assert "--extra" not in export_line("worker-base").split("export-role worker-base", 1)[1]
    plugin = tomllib.loads((REPO_ROOT / "plugins/qdash-qubex/pyproject.toml").read_text())
    backend = [
        Requirement(spec).name for spec in plugin["project"]["optional-dependencies"]["backend"]
    ]
    assert backend == ["qubex"]


def test_api_stage_runs_migrations_then_the_installed_app() -> None:
    api = stage("api")
    cmd = json.loads(api.lines("CMD")[-1].removeprefix("CMD "))

    assert cmd[:2] == ["sh", "-c"]
    assert cmd[2].startswith("python -m qdash.dbmodel.migration run --execute && exec gunicorn ")
    assert " qdash.api.main:app " in cmd[2]
    assert "COPY --from=api-builder /app/.venv /app/.venv" in api.lines("COPY")
    assert "COPY config /app/config" in api.lines("COPY")
    assert "COPY src/qdash /app/source/qdash" in api.lines("COPY")
    assert "ENV QDASH_SOURCE_ROOT=/app/source/qdash" in api.lines("ENV")
    assert "ENV AGENT_RUNTIME_TOKEN_FILE=/run/agent-runtime-auth/token" in api.lines("ENV")
    assert "RUN mkdir -p /app/logs" in api.lines("RUN")


def test_worker_base_carries_uv_and_the_core_environment() -> None:
    base = stage("worker-base")
    copies = base.lines("COPY")
    packages = " ".join(base.lines("RUN"))

    assert "COPY --from=worker-base-builder /app/.venv /app/.venv" in copies
    assert any(line.endswith(" /bin/uv") for line in copies)
    assert "COPY config /app/config" in copies
    assert "ENV VIRTUAL_ENV=/app/.venv" in base.lines("ENV")
    assert 'ENV PATH="/app/.venv/bin:$PATH"' in base.lines("ENV")
    assert "ENV TZ=Asia/Tokyo" in base.lines("ENV")
    for package in ("libhdf5-dev", "tzdata", "curl", "libcairo2", "libgirepository-1.0-1", "git"):
        assert f" {package} " in f" {packages} ", package
    assert "install-role worker-base" in " ".join(stage("worker-base-builder").lines("RUN"))


@pytest.mark.parametrize("name", ["worker-base", "worker"])
def test_workers_start_through_the_qdash_command(name: str) -> None:
    assert stage(name).lines("CMD")[-1] == 'CMD ["qdash", "worker", "start"]'


def test_worker_installs_its_role_and_extra_plugins() -> None:
    worker = stage("worker")
    runs = worker.lines("RUN")

    assert "install-role worker" in runs[0]
    assert 'ARG WORKFLOW_EXTRA_PLUGINS=""' in worker.lines("ARG")
    assert "${WORKFLOW_EXTRA_PLUGINS}" in runs[1]


def load(path: Path) -> dict[str, Any]:
    """Parse a compose file; the !override merge tag only marks a list compose.yaml replaces."""
    document: dict[str, Any] = yaml.safe_load(path.read_text().replace(" !override", ""))
    return document


def test_overlay_replaces_only_the_api_and_worker_builds() -> None:
    overlay = load(WHEEL_COMPOSE)["services"]

    assert set(overlay) == set(WHEEL_SERVICES)
    for service, target in WHEEL_SERVICES.items():
        assert set(overlay[service]) == {"build", "volumes", "command"}
        assert overlay[service]["build"]["dockerfile"] == "./Dockerfile"
        assert overlay[service]["build"]["target"] == target
    assert "volumes: !override" in WHEEL_COMPOSE.read_text()
    assert overlay["user-flow-worker"]["command"] == ["qdash", "worker", "start"]
    assert " qdash.api.main:app " in overlay["api"]["command"][2]


@pytest.mark.parametrize("service", list(WHEEL_SERVICES))
def test_overlay_keeps_every_mount_but_the_source(service: str) -> None:
    base = load(ROOT_COMPOSE)["services"][service]["volumes"]
    overlay = load(WHEEL_COMPOSE)["services"][service]["volumes"]
    data = [
        volume
        for volume in base
        if not any(f":{prefix}" in volume for prefix in SOURCE_MOUNT_PREFIXES)
    ]

    assert len(data) < len(base)
    assert sorted(overlay) == sorted(data)


def render(*files: Path) -> dict[str, Any]:
    """Render compose files with .env.example and every profile, as test_compose_parity does."""
    if shutil.which("docker") is None:
        pytest.skip("Docker Compose CLI is not installed")
    command = ["docker", "compose", "--project-directory", str(REPO_ROOT)]
    for path in files:
        command += ["-f", str(path)]
    command += ["--env-file", str(ENV_EXAMPLE), "--profile", "agent", "--profile", "tunnel"]
    command += ["config", "--format", "json", "--no-env-resolution"]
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
def stacks() -> tuple[dict[str, Any], dict[str, Any]]:
    return render(ROOT_COMPOSE), render(ROOT_COMPOSE, WHEEL_COMPOSE)


def test_rendered_overlay_leaves_other_services_alone(
    stacks: tuple[dict[str, Any], dict[str, Any]],
) -> None:
    base, wheel = stacks

    assert set(base["services"]) == set(wheel["services"])
    for name, service in base["services"].items():
        if name in WHEEL_SERVICES:
            changed = {"build", "volumes", "command"}
            assert {k: v for k, v in service.items() if k not in changed} == {
                k: v for k, v in wheel["services"][name].items() if k not in changed
            }
        else:
            assert wheel["services"][name] == service, name
    assert wheel["volumes"] == base["volumes"]


@pytest.mark.parametrize(("service", "target"), list(WHEEL_SERVICES.items()))
def test_rendered_overlay_runs_the_wheel_images(
    stacks: tuple[dict[str, Any], dict[str, Any]], service: str, target: str
) -> None:
    base, wheel = stacks
    rendered = wheel["services"][service]
    targets = {volume["target"] for volume in rendered["volumes"]}
    base_targets = {volume["target"] for volume in base["services"][service]["volumes"]}

    assert rendered["build"]["dockerfile"] == "./Dockerfile"
    assert rendered["build"]["target"] == target
    assert not any(t.startswith(SOURCE_MOUNT_PREFIXES) for t in targets)
    assert targets == {t for t in base_targets if not t.startswith(SOURCE_MOUNT_PREFIXES)}
