"""The workflow image's worker-base stage is QDash core without the workspace plugins.

A lab builds it with ``--target worker-base --build-arg WORKFLOW_UV_EXTRAS=""`` and starts
its own backend worker image FROM it; the default build adds the workspace plugins on top.

The workflow and API images install the workspace plugins as editable packages before their
sources are copied, so each package must exist, with a file in it, when ``uv sync`` runs.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

REPO_ROOT = Path(__file__).resolve().parents[2]
DOCKERFILE = REPO_ROOT / "src/qdash/workflow/Dockerfile"
API_DOCKERFILE = REPO_ROOT / "src/qdash/api/Dockerfile"


@dataclass
class Stage:
    """One ``FROM`` stage: its base, name, and instructions with continuations joined."""

    base: str
    name: str | None
    instructions: list[str] = field(default_factory=list)

    def copies(self) -> list[str]:
        return [line for line in self.instructions if line.startswith("COPY ")]

    def last(self, keyword: str) -> str:
        return [line for line in self.instructions if line.startswith(f"{keyword} ")][-1]


def stages(dockerfile: Path = DOCKERFILE) -> list[Stage]:
    """The Dockerfile's stages, in order, without comments."""
    joined: list[str] = []
    pending = ""
    for raw in dockerfile.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.endswith("\\"):
            pending += line[:-1] + " "
            continue
        joined.append(pending + line)
        pending = ""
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


def test_worker_base_carries_core_without_workspace_plugins() -> None:
    base = stage("worker-base")
    copies = base.copies()

    assert not any("plugins/" in line for line in copies)
    assert "COPY --from=builder /app/.venv /app/.venv" in copies
    assert "COPY src/qdash /app/qdash" in copies
    assert "COPY sdks/python/src/qdash/calibration /app/sdk/qdash/calibration" in copies
    assert "COPY sdks/plugin-python/src/qdash/plugin_sdk /app/sdk/qdash/plugin_sdk" in copies
    assert "COPY config /app/config" in copies


def test_worker_base_runs_the_worker_and_installs_plugins_with_uv() -> None:
    """FROM qdash-worker-base, a plugin image needs only uv pip install and no new CMD."""
    base = stage("worker-base")

    assert base.last("CMD") == 'CMD ["python", "start_worker.py"]'
    assert base.last("WORKDIR") == "WORKDIR /app/qdash/workflow"
    assert "ENV VIRTUAL_ENV=/app/.venv" in base.instructions
    assert any(line.startswith("ENV PYTHONPATH=/app:/app/sdk:") for line in base.instructions)
    assert "COPY --from=builder /bin/uv /bin/uv" in base.copies()


def test_the_default_target_adds_the_workspace_plugins_to_worker_base() -> None:
    """The last stage, built without --target, keeps the image compose.yaml has always run."""
    *_, final = stages()
    plugin_sources = [line for line in final.copies() if line.startswith("COPY plugins/")]

    assert (final.name, final.base) == ("runtime", "worker-base")
    assert {line.split()[1].split("/")[1] for line in plugin_sources} == {
        "qdash-qubex",
        "qdash-qubex-emulator",
        "qdash-slack",
    }
    assert not any(line.startswith(("CMD ", "WORKDIR ", "ENV ")) for line in final.instructions)


def test_the_builder_syncs_the_extras_the_build_arg_names() -> None:
    builder = stage("builder")

    assert 'ARG WORKFLOW_UV_EXTRAS="--extra qubex --extra slack"' in builder.instructions
    (sync,) = [line for line in builder.instructions if "uv sync --locked" in line]
    assert sync.endswith("--package qdash-workflow --no-dev ${WORKFLOW_UV_EXTRAS}")


@pytest.mark.parametrize("dockerfile", [DOCKERFILE, API_DOCKERFILE], ids=["workflow", "api"])
def test_the_builder_stands_in_for_each_copied_plugin_package_before_uv_sync(
    dockerfile: Path,
) -> None:
    """hatchling writes an editable install's .pth only for a package that holds a file.

    Without it the image carries the plugin sources but cannot import them, and every
    workspace plugin is reported unavailable.
    """
    all_stages = stages(dockerfile)
    copied = {
        line.split()[1]
        for candidate in all_stages
        for line in candidate.copies()
        if line.startswith("COPY plugins/") and "/src/" in line
    }
    (builder,) = [candidate for candidate in all_stages if candidate.name == "builder"]
    (placeholder,) = [line for line in builder.instructions if "__init__.py" in line]
    stand_ins = {
        f"plugins/{package}" for package in placeholder.split(" in ", 1)[1].split(";", 1)[0].split()
    }
    sync = next(index for index, line in enumerate(builder.instructions) if "uv sync" in line)

    assert len(copied) == 3
    assert stand_ins == copied
    assert builder.instructions.index(placeholder) < sync


def test_worker_base_registers_the_bundled_plugin_sdk_without_extras() -> None:
    """A plugin image FROM worker-base must not download qdash-plugin-sdk from PyPI.

    ``uv sync --package qdash-workflow`` installs only what qdash-workflow declares, so without
    this dependency a worker synced with ``WORKFLOW_UV_EXTRAS=""`` has no qdash-plugin-sdk
    distribution and ``uv pip install`` of a plugin fetches a release from PyPI.
    """
    pyproject = tomllib.loads((REPO_ROOT / "src/qdash/workflow/pyproject.toml").read_text())

    names = {
        canonicalize_name(Requirement(dependency).name)
        for dependency in pyproject["project"]["dependencies"]
    }
    assert "qdash-plugin-sdk" in names
