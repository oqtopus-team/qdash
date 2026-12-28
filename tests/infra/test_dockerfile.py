"""The root Dockerfile builds every QDash API and worker image from same-commit wheels.

Each role installs wheels of the workspace projects into /app/.venv, with every third-party
package pinned by `uv export --locked`, so nothing imports from a source copy or PYTHONPATH.
The API carries the qubex manifests without the qubex library; worker-base carries QDash core
without any workspace plugin, and a custom backend's image starts FROM it and installs its
plugin with uv; worker adds the workspace plugins. deploy/compose.build.yaml builds the api and
worker targets, and publish-images.yml publishes them with worker-base as qdash-api,
qdash-workflow, and qdash-worker-base.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
import yaml
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

REPO_ROOT = Path(__file__).resolve().parents[2]
DOCKERFILE = REPO_ROOT / "Dockerfile"
ROOT_COMPOSE = REPO_ROOT / "compose.yaml"
BUILD_COMPOSE = REPO_ROOT / "deploy" / "compose.build.yaml"

COMPOSE_TARGETS = {"api": "api", "user-flow-worker": "worker"}
CORE_PROJECTS = (".", "sdks/python", "sdks/plugin-python")
PLUGIN_PROJECTS = ("plugins/qdash-qubex", "plugins/qdash-qubex-emulator", "plugins/qdash-slack")
WORKSPACE_PROJECTS = (*CORE_PROJECTS, *PLUGIN_PROJECTS)
# The source trees the images imported before they installed wheels.
LEGACY_SOURCE_DIRS = ("/app/qdash", "/app/sdk", "/app/plugins/")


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


def built_projects(name: str) -> list[str]:
    """The projects the wheel loop of a stage builds, in order."""
    (build,) = stage(name).lines("RUN")
    loop = build.split("for project in ", 1)[1].split("; do", 1)[0]
    return loop.split()


def test_wheels_are_built_for_every_workspace_project() -> None:
    (core,) = stage("core-wheels").lines("RUN")

    assert built_projects("core-wheels") == list(CORE_PROJECTS)
    assert built_projects("wheels") == list(PLUGIN_PROJECTS)
    assert stage("wheels").base == "core-wheels"
    assert "uv build --wheel" in core
    assert "uv build --wheel" in stage("wheels").lines("RUN")[0]
    # Only qdash, qdash-sdk, and qdash-plugin-sdk version from git; the plugins carry theirs.
    assert "SETUPTOOLS_SCM_PRETEND_VERSION" in core
    assert "SETUPTOOLS_SCM_PRETEND_VERSION" not in " ".join(stage("wheels").instructions)
    for project in WORKSPACE_PROJECTS:
        assert (REPO_ROOT / project / "pyproject.toml").is_file(), project


def test_worker_base_installs_no_workspace_plugin() -> None:
    """worker-base reads its wheels from core-wheels, which holds no plugin source.

    A plugin change then leaves qdash-worker-base and the emulator images built FROM it alone.
    """
    builder = " ".join(stage("worker-base-builder").lines("RUN"))

    assert "--mount=type=bind,from=core-wheels,source=/wheels,target=/wheels" in builder
    assert "from=wheels," not in builder
    assert not [line for line in stage("core-wheels").lines("COPY") if "plugins/" in line]
    assert not [line for line in stage("worker-base").lines("COPY") if "plugins/" in line]


def test_worker_base_registers_the_bundled_plugin_sdk() -> None:
    """A plugin image FROM worker-base must not download qdash-plugin-sdk from PyPI.

    worker-base installs qdash without extras, so the plugin SDK must be one of qdash's own
    requirements for its wheel to be in the image.
    """
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())
    names = {
        canonicalize_name(Requirement(dependency).name)
        for dependency in pyproject["project"]["dependencies"]
    }

    assert "qdash-plugin-sdk" in names


def default_version() -> str:
    """Run the wheels stage's fallback for an unset QDASH_VERSION against this checkout."""
    (build,) = stage("core-wheels").lines("RUN")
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
    instructions = " ".join(stage("core-wheels").instructions)

    assert 'ARG QDASH_VERSION=""' in stage("core-wheels").lines("ARG")
    assert "0.0.0" not in instructions
    assert version.local == "local"
    # The floor parses with its pre-release segment (>=1.12.3b0 gives 1.12.3b0+local).
    (floor,) = [str(spec.version) for spec in sdk.specifier if spec.operator == ">="]
    assert str(version) == f"{floor}+local"
    assert sdk.specifier.contains(version)
    compose = load(BUILD_COMPOSE)["services"]
    for service in COMPOSE_TARGETS:
        assert compose[service]["build"]["args"]["QDASH_VERSION"] == "${QDASH_WHEEL_VERSION:-}"


@pytest.mark.parametrize("released", ["1.12.3b1", "1.12.3b1859", "1.12.3", "1.13.0", "1.13.1b42"])
def test_published_versions_satisfy_the_plugin_sdk_requirement(released: str) -> None:
    """publish-images.yml passes a release (X.Y.Z) or a beta (X.Y.ZbN) as QDASH_VERSION.

    develop builds the next patch's betas (1.12.3bN after v1.12.2) before that patch is tagged,
    so `uv pip check` in each role must accept them without allowing pre-releases explicitly.
    """
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())
    (sdk,) = [
        requirement
        for requirement in map(Requirement, pyproject["project"]["dependencies"])
        if requirement.name == "qdash-plugin-sdk"
    ]

    assert str(Version(released)) == released
    assert sdk.specifier.contains(released)
    assert not sdk.specifier.contains("1.12.2")


@pytest.mark.parametrize("name", ["api-builder", "worker-base-builder", "worker-builder"])
def test_each_role_checks_its_installed_metadata(name: str) -> None:
    runs = stage(name).lines("RUN")

    assert runs[-1].endswith("&& uv pip check --python /app/.venv/bin/python")


def test_api_installs_the_qubex_manifests_without_the_qubex_library() -> None:
    api_export = export_line("api")
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())
    extras = pyproject["project"]["optional-dependencies"]
    qubex_extra = [Requirement(spec) for spec in extras["qubex"]]
    emulator_extra = [Requirement(spec) for spec in extras["emulator"]]

    assert "--package qdash-app " in f"{api_export} "
    assert "backend" not in api_export
    assert [requirement.name for requirement in qubex_extra] == ["qdash-qubex"]
    assert [requirement.name for requirement in emulator_extra] == ["qdash-qubex-emulator"]
    assert all(not requirement.extras for requirement in [*qubex_extra, *emulator_extra])
    assert 'ARG API_UV_EXTRAS="--extra qubex --extra slack"' in stage("requirements").lines("ARG")
    assert "install-role api" in " ".join(stage("api-builder").lines("RUN"))


def test_every_role_exports_the_qdash_app_distribution() -> None:
    """The root distribution is qdash-app; uv rejects ``--package qdash``, which no longer exists."""
    for role in ("api", "worker-base", "worker"):
        line = export_line(role)
        assert "--package qdash-app " in f"{line} ", role
        assert "--package qdash " not in f"{line} ", role


def test_worker_adds_the_qubex_backend() -> None:
    worker_export = export_line("worker")

    assert "${WORKFLOW_UV_EXTRAS}" in worker_export
    assert 'ARG WORKFLOW_UV_EXTRAS="--extra qubex --extra slack"' in stage("requirements").lines(
        "ARG"
    )
    assert '*" --extra qubex "*) backend="--package qdash-qubex --extra worker"' in worker_export
    assert (
        '*" --extra emulator "*) backend="${backend} --package qdash-qubex-emulator --extra worker"'
    ) in worker_export
    assert "--extra" not in export_line("worker-base").split("export-role worker-base", 1)[1]
    plugin = tomllib.loads((REPO_ROOT / "plugins/qdash-qubex/pyproject.toml").read_text())
    backend = [
        Requirement(spec).name for spec in plugin["project"]["optional-dependencies"]["worker"]
    ]
    assert backend == ["qubex"]
    emulator = tomllib.loads(
        (REPO_ROOT / "plugins/qdash-qubex-emulator/pyproject.toml").read_text()
    )
    assert emulator["project"]["optional-dependencies"]["worker"] == ["qdash-qubex[worker]"]


@pytest.mark.parametrize(
    ("extras", "packages"),
    [
        ("--extra qubex --extra emulator --extra slack", ["qdash-qubex", "qdash-qubex-emulator"]),
        ("--extra qubex", ["qdash-qubex"]),
        ("--extra emulator --extra slack", ["qdash-qubex-emulator"]),
        ("--extra slack", []),
        ("", []),
    ],
)
def test_the_worker_extra_follows_its_extras(
    tmp_path: Path, extras: str, packages: list[str]
) -> None:
    """Run the worker export's shell with a stub export-role and read the packages it passes."""
    stub = tmp_path / "export-role"
    stub.write_text('#!/bin/sh\necho "$@"\n', encoding="utf-8")
    stub.chmod(0o755)
    script = export_line("worker").removeprefix("RUN ")
    argv = subprocess.run(  # noqa: S603 - /bin/sh with the Dockerfile's own command
        ["/bin/sh", "-c", script],
        capture_output=True,
        text=True,
        check=True,
        env={"PATH": f"{tmp_path}:/usr/bin:/bin", "WORKFLOW_UV_EXTRAS": extras},
    ).stdout.split()

    passed = [argv[i + 1] for i, arg in enumerate(argv) if arg == "--package"]
    assert passed == ["qdash-app", *packages]
    extras_passed = [argv[i + 1] for i, arg in enumerate(argv) if arg == "--extra"]
    assert extras_passed.count("worker") == len(packages)


def test_api_stage_runs_migrations_then_the_installed_app() -> None:
    api = stage("api")
    cmd = json.loads(api.lines("CMD")[-1].removeprefix("CMD "))

    assert cmd[:4] == ["qdash", "server", "start", "--external"]
    assert cmd[cmd.index("--server") + 1] == "gunicorn"
    # One-off commands (`docker compose run --rm api ...`) must not run the migrations.
    assert "--skip-migrations" not in cmd
    assert not api.lines("ENTRYPOINT")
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
    builder = stage("worker-builder")
    runs = builder.lines("RUN")

    assert "install-role worker" in runs[0]
    assert 'ARG WORKFLOW_EXTRA_PLUGINS=""' in builder.lines("ARG")
    assert "${WORKFLOW_EXTRA_PLUGINS}" in runs[1]


def test_worker_installs_with_a_compiler_and_ships_without_one() -> None:
    """Some worker dependencies build from source, such as quel_ic_config on linux/arm64.

    worker-builder derives from the builder stage, which has build-essential, so those builds
    find a compiler; the worker image copies the finished environment and stays slim.
    """
    chain: list[str] = []
    name: str | None = "worker-builder"
    names = {s.name for s in stages()}
    while name in names:
        chain.append(name)
        name = stage(name).base
    assert chain[:2] == ["worker-builder", "worker-base-builder"]
    assert "builder" in chain
    assert " build-essential " in f" {' '.join(stage('builder').lines('RUN'))} "

    worker = stage("worker")
    assert worker.base == "worker-base"
    assert "COPY --from=worker-builder /app/.venv /app/.venv" in worker.lines("COPY")
    assert worker.lines("RUN") == []
    assert worker.lines("ARG") == []


def test_api_installs_extra_plugins_from_a_build_arg() -> None:
    """API_EXTRA_PLUGINS adds external plugins to the API's environment; empty, it is a no-op."""
    runs = stage("api-builder").lines("RUN")

    assert 'ARG API_EXTRA_PLUGINS=""' in stage("api-builder").lines("ARG")
    assert "install-role api" in runs[0]
    install = " ".join(runs[1].split())
    assert (
        'if [ -n "${API_EXTRA_PLUGINS}" ]; then uv pip install ${API_EXTRA_PLUGINS}; fi' in install
    )


def test_api_plugin_images_bring_their_own_uv() -> None:
    """The API image ships no uv; each plugin's Dockerfile.api mounts uv for its install.

    The worker plugin images rely on worker-base's /bin/uv instead.
    """
    api_copies = " ".join(stage("api").lines("COPY"))
    assert "/bin/uv" not in api_copies
    api_images = sorted(REPO_ROOT.glob("plugins/*/Dockerfile.api"))
    assert api_images
    for dockerfile in api_images:
        text = dockerfile.read_text()
        assert "--mount=from=ghcr.io/astral-sh/uv:latest,source=/uv,target=/bin/uv" in text
        assert "uv pip install --python /app/.venv/bin/python --no-deps" in text
    for dockerfile in sorted(REPO_ROOT.glob("plugins/*/Dockerfile")):
        text = dockerfile.read_text()
        assert "ARG QDASH_WORKER_BASE=ghcr.io/oqtopus-team/qdash-worker-base" in text, dockerfile
        assert "uv pip install " in text, dockerfile


class ComposeLoader(yaml.SafeLoader):
    """SafeLoader that reads Compose's ``!reset`` tag, which drops a value, as None."""


ComposeLoader.add_constructor("!reset", lambda _loader, _node: None)


def load(path: Path) -> dict[str, Any]:
    document: dict[str, Any] = yaml.load(path.read_text(), Loader=ComposeLoader)  # noqa: S506
    return document


@pytest.mark.parametrize(("service", "target"), list(COMPOSE_TARGETS.items()))
def test_compose_builds_the_root_dockerfile_without_source_mounts(
    service: str, target: str
) -> None:
    spec = load(BUILD_COMPOSE)["services"][service]
    volumes = [*load(ROOT_COMPOSE)["services"][service]["volumes"], *spec["volumes"]]
    targets = [
        volume.split(":")[-2] if volume.endswith(":ro") else volume.split(":")[-1]
        for volume in volumes
    ]

    assert spec["build"] == {
        "context": ".",
        "dockerfile": "./Dockerfile",
        "target": target,
        "args": {
            "QDASH_VERSION": "${QDASH_WHEEL_VERSION:-}",
            "QDASH_DEFAULT_BACKEND": "${DEFAULT_BACKEND:-}",
        },
        "labels": {"org.opencontainers.image.revision": "${QDASH_BUILD_REVISION:-}"},
    }
    assert not [t for t in targets if t.startswith(LEGACY_SOURCE_DIRS)], service


def test_compose_leaves_the_commands_to_the_images() -> None:
    for compose in (ROOT_COMPOSE, BUILD_COMPOSE):
        services = load(compose)["services"]
        for service in COMPOSE_TARGETS:
            assert not {"command", "entrypoint"} & set(services[service]), (compose.name, service)
    worker = json.loads(stage("worker").lines("CMD")[-1].removeprefix("CMD "))
    assert worker == ["qdash", "worker", "start"]


PLUGIN_DOCKERFILES = sorted(REPO_ROOT.glob("plugins/qdash-*/Dockerfile*"))


@pytest.mark.parametrize(
    "dockerfile", PLUGIN_DOCKERFILES, ids=lambda path: f"{path.parent.name}/{path.name}"
)
def test_plugin_images_inherit_the_command_of_their_base(dockerfile: Path) -> None:
    """Compose sets no command, so a plugin image must keep the CMD of the image it starts FROM."""
    lines = dockerfile.read_text(encoding="utf-8").splitlines()
    overrides = [line for line in lines if line.split(" ")[0].upper() in {"CMD", "ENTRYPOINT"}]
    assert overrides == []
    base = "QDASH_API_IMAGE" if dockerfile.name == "Dockerfile.api" else "QDASH_WORKER_BASE"
    (last_from,) = [line for line in lines if line.startswith("FROM ")][-1:]
    assert last_from.endswith(f"${{{base}}}")


def test_every_plugin_dockerfile_is_checked() -> None:
    assert len(PLUGIN_DOCKERFILES) >= 10


@pytest.mark.parametrize("role", ["api", "worker"])
@pytest.mark.parametrize("backend", ["", "qubex", "qubex_emulator"])
def test_emulator_is_opt_in_for_both_roles(tmp_path: Path, role: str, backend: str) -> None:
    stub = tmp_path / "export-role"
    stub.write_text('#!/bin/sh\necho "$@"\n', encoding="utf-8")
    stub.chmod(0o755)
    result = subprocess.run(  # noqa: S603 - Dockerfile shell with a stub exporter
        ["/bin/sh", "-c", export_line(role).removeprefix("RUN ")],
        capture_output=True,
        text=True,
        check=True,
        env={
            "PATH": f"{tmp_path}:/usr/bin:/bin",
            "QDASH_DEFAULT_BACKEND": backend,
            "API_UV_EXTRAS": "--extra qubex --extra slack",
            "WORKFLOW_UV_EXTRAS": "--extra qubex --extra slack",
        },
    )
    assert ("--extra emulator" in result.stdout) == (backend == "qubex_emulator")
    assert ("--package qdash-qubex-emulator" in result.stdout) == (
        backend == "qubex_emulator" and role == "worker"
    )
