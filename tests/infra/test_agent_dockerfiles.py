"""The Agent Runtime images install with the repository's Bun lockfile.

``bun install --frozen-lockfile`` refuses to run when a workspace the installed package
depends on (``workspace:*``), directly or through another workspace, is in ``bun.lock`` but
not on disk. Both images copy the workspace manifests one by one before installing, so each
new workspace dependency of ``agent-runtime`` must be copied in both Dockerfiles too.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
RUNTIME_DIR = "agent-runtime"
DOCKERFILES = [
    REPO_ROOT / "agent-runtime/Dockerfile",
    REPO_ROOT / "agent-runtime/sandbox/Dockerfile",
]
DEPENDENCY_FIELDS = (
    "dependencies",
    "devDependencies",
    "optionalDependencies",
    "peerDependencies",
)


def _manifest(directory: str) -> dict[str, object]:
    data = json.loads((REPO_ROOT / directory / "package.json").read_text())
    assert isinstance(data, dict), f"{directory}/package.json is not an object"
    return cast("dict[str, object]", data)


def workspace_dirs() -> dict[str, str]:
    """Each workspace package's name, mapped to its directory relative to the repository."""
    patterns = _manifest(".")["workspaces"]
    assert isinstance(patterns, list)
    result: dict[str, str] = {}
    for pattern in patterns:
        for manifest in sorted(REPO_ROOT.glob(f"{pattern}/package.json")):
            directory = manifest.parent.relative_to(REPO_ROOT).as_posix()
            name = _manifest(directory)["name"]
            assert isinstance(name, str)
            result[name] = directory
    return result


def workspace_closure(root: str) -> set[str]:
    """``root`` and every workspace it reaches through ``workspace:`` dependencies."""
    by_name = workspace_dirs()
    seen: set[str] = set()
    pending = [root]
    while pending:
        directory = pending.pop()
        if directory in seen:
            continue
        seen.add(directory)
        manifest = _manifest(directory)
        for field in DEPENDENCY_FIELDS:
            dependencies = manifest.get(field, {})
            assert isinstance(dependencies, dict)
            for name, spec in dependencies.items():
                if isinstance(spec, str) and spec.startswith("workspace:"):
                    assert name in by_name, f"{directory} depends on unknown workspace {name}"
                    pending.append(by_name[name])
    return seen


@dataclass(frozen=True)
class Copy:
    sources: tuple[str, ...]
    destination: str


def _strip(path: str) -> str:
    return path.removeprefix("/app/").removeprefix("./").rstrip("/")


def copies_before_install(dockerfile: Path) -> list[Copy]:
    """The build-context COPYs of the stage that runs ``bun install``, up to that install."""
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
    copies: list[Copy] = []
    for line in joined:
        if line.startswith("FROM "):
            copies = []
        elif line.startswith("RUN ") and "bun install" in line:
            return copies
        elif line.startswith("COPY "):
            words = line.split()[1:]
            if any(word.startswith("--from=") for word in words):
                continue
            paths = [word for word in words if not word.startswith("--")]
            copies.append(
                Copy(
                    sources=tuple(_strip(path) for path in paths[:-1]),
                    destination=_strip(paths[-1]),
                )
            )
    raise AssertionError(f"{dockerfile.relative_to(REPO_ROOT)} runs no bun install")


def copied_manifests(dockerfile: Path) -> set[str]:
    """The workspace directories whose ``package.json`` reaches its own path in the image."""
    copied: set[str] = set()
    for copy in copies_before_install(dockerfile):
        for source in copy.sources:
            if source.endswith("/package.json") and copy.destination == source:
                copied.add(source.removesuffix("/package.json"))
            elif (REPO_ROOT / source / "package.json").is_file() and copy.destination == source:
                copied.add(source)
    return copied


def test_the_runtime_closure_follows_transitive_workspace_dependencies() -> None:
    closure = workspace_closure(RUNTIME_DIR)
    # qdash-mcp is a direct dependency; the SDK is reached only through pi-qdash and qdash-mcp.
    assert {RUNTIME_DIR, "packages/qdash-mcp", "packages/pi-qdash", "sdks/typescript"} <= closure


@pytest.mark.parametrize("dockerfile", DOCKERFILES, ids=lambda path: path.parent.name)
def test_dockerfile_copies_every_runtime_workspace_before_bun_install(dockerfile: Path) -> None:
    missing = workspace_closure(RUNTIME_DIR) - copied_manifests(dockerfile)
    assert not missing, (
        f"{dockerfile.relative_to(REPO_ROOT)} must copy these workspaces' package.json "
        f"before bun install --frozen-lockfile: {sorted(missing)}"
    )
