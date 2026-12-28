"""``qdash-agent-runtime`` as a binary of the release; test_mcp.py covers the shared resolver."""

from __future__ import annotations

import hashlib
import io
import os
import shutil
import tarfile
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
import yaml

from qdash.runtime import version
from qdash.runtime.binaries import agent_runtime, mcp
from qdash.runtime.binaries.agent_runtime import (
    AgentRuntimeError,
    InvalidAgentRuntimePathError,
    Release,
    ResolvedAgentRuntime,
)
from qdash.runtime.child_env import os_env
from qdash.runtime.instance import SupervisorError

if TYPE_CHECKING:
    from collections.abc import Callable

TARGET = "linux-amd64"
RELEASE = Release("qdash-agent-runtime", "1.12.0", TARGET)
SCRIPT = b"#!/bin/sh\necho 1.12.0\n"
WAYS = (
    "--agent-path",
    "QDASH_AGENT_RUNTIME_PATH",
    "--no-agent",
    "bun agent-runtime/scripts/build-binary.ts",
)


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in (agent_runtime.AGENT_RUNTIME_PATH_ENV, agent_runtime.AGENT_RUNTIME_VERSION_ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setattr(version, "qdash_version", lambda: "1.12.0")


@pytest.fixture
def entry(tmp_path: Path) -> Path:
    """The cache entry of ``RELEASE``."""
    return tmp_path / "cache" / "qdash" / "agent-runtime" / "1.12.0" / TARGET


def _archive(*, link: bool = False) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        info = tarfile.TarInfo("other" if link else "qdash-agent-runtime")
        info.size = len(SCRIPT)
        archive.addfile(info, io.BytesIO(SCRIPT))
        if link:
            alias = tarfile.TarInfo("qdash-agent-runtime")
            alias.type, alias.linkname = tarfile.SYMTYPE, "other"
            archive.addfile(alias)
    return buffer.getvalue()


def _fetcher(data: bytes, *, digest: str | None = None) -> Callable[..., None]:
    checksums = f"{digest or hashlib.sha256(data).hexdigest()}  {RELEASE.filename}\n".encode()

    def fetch(url: str, destination: Path, _cancelled: Callable[[], bool]) -> None:
        contents = {RELEASE.checksums_url: checksums, RELEASE.url: data}
        destination.write_bytes(contents[url])

    return fetch


def _never(*_args: object) -> None:
    pytest.fail("nothing is downloaded")


def test_a_release_names_its_github_assets() -> None:
    base = "https://github.com/oqtopus-team/qdash/releases/download/v1.12.0/"
    assert RELEASE.url == f"{base}qdash-agent-runtime_1.12.0_linux-amd64.tar.gz"
    assert RELEASE.checksums_url == f"{base}qdash-agent-runtime_1.12.0_checksums.txt"


def test_the_release_workflow_attaches_both_binaries_for_every_target() -> None:
    path = Path(__file__).resolve().parents[3] / ".github" / "workflows" / "release.yaml"
    jobs = yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"]
    built = {item["target"] for item in jobs["mcp-binary"]["strategy"]["matrix"]["include"]}
    assert built == set(agent_runtime.TARGETS)
    build = "\n".join(step.get("run", "") for step in jobs["mcp-binary"]["steps"])
    publish = "\n".join(step.get("run", "") for step in jobs["release"]["steps"])
    for binary in (mcp.BINARY.name, agent_runtime.BINARY.name):
        assert f"{binary}_${{release}}_${{TARGET}}.tar.gz" in build
        assert f"assets/{binary}_*" in publish
    assert "for binary in qdash-mcp qdash-agent-runtime; do" in publish
    assert f"for target in {' '.join(agent_runtime.TARGETS)}; do" in publish


def test_download_is_verified_and_cached_apart_from_qdash_mcp(entry: Path) -> None:
    first = agent_runtime.resolve_agent_runtime(target=TARGET, fetch=_fetcher(_archive()))
    assert first == ResolvedAgentRuntime(entry / "qdash-agent-runtime", "download")
    assert agent_runtime.agent_runtime_version(first.path) == "1.12.0"
    second = agent_runtime.resolve_agent_runtime(target=TARGET, fetch=_never)
    assert second == ResolvedAgentRuntime(first.path, "cache")
    assert agent_runtime.cache_root() != mcp.cache_root()


def test_an_unverified_or_linked_binary_is_refused(entry: Path) -> None:
    with pytest.raises(agent_runtime.ChecksumMismatchError, match="--agent-path or --no-agent"):
        agent_runtime.resolve_agent_runtime(
            target=TARGET, fetch=_fetcher(_archive(), digest="0" * 64)
        )
    with pytest.raises(AgentRuntimeError, match="holds no qdash-agent-runtime binary"):
        agent_runtime.resolve_agent_runtime(target=TARGET, fetch=_fetcher(_archive(link=True)))
    assert not entry.exists()


def test_a_link_in_the_cache_is_replaced(entry: Path, tmp_path: Path) -> None:
    other = tmp_path / "other"
    other.write_bytes(b"#!/bin/sh\necho unverified\n")
    other.chmod(0o755)
    entry.mkdir(parents=True)
    (entry / "qdash-agent-runtime").symlink_to(other)
    resolved = agent_runtime.resolve_agent_runtime(target=TARGET, fetch=_fetcher(_archive()))
    assert resolved.source == "download"
    assert resolved.path.read_bytes() == SCRIPT


def test_a_linked_cache_directory_is_never_a_hit(entry: Path, tmp_path: Path) -> None:
    planted = tmp_path / "planted"
    (planted / TARGET).mkdir(parents=True)
    for directory in (planted, planted / TARGET):
        binary = directory / "qdash-agent-runtime"
        binary.write_bytes(b"#!/bin/sh\necho unverified\n")
        binary.chmod(0o755)
    entry.parent.mkdir(parents=True)
    entry.symlink_to(planted, target_is_directory=True)
    resolved = agent_runtime.resolve_agent_runtime(target=TARGET, fetch=_fetcher(_archive()))
    assert resolved.source == "download"
    assert resolved.path.read_bytes() == SCRIPT
    assert not entry.is_symlink()
    assert binary.exists(), "the target of the link is left alone"

    shutil.rmtree(entry.parent)
    entry.parent.symlink_to(planted, target_is_directory=True)
    with pytest.raises(AgentRuntimeError, match="is a symbolic link"):
        agent_runtime.resolve_agent_runtime(target=TARGET, fetch=_never)
    assert not (planted / f"{TARGET}.lock").exists()


def test_the_version_probe_inherits_no_credentials(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for name in ("QDASH_ADMIN_PASSWORD", "GITHUB_TOKEN", "GH_TOKEN", "QDASH_TOKEN"):
        monkeypatch.setenv(name, "s3cret")
    monkeypatch.setenv("OPENAI_API_KEY", "s3cret")
    monkeypatch.setenv("LC_ALL", "C")
    binary = tmp_path / "agent"
    binary.write_text(f"#!/bin/sh\nenv > '{tmp_path}/env'\necho 1.12.0\n", encoding="utf-8")
    binary.chmod(0o755)
    assert agent_runtime.agent_runtime_version(binary) == "1.12.0"
    lines = (tmp_path / "env").read_text(encoding="utf-8").splitlines()
    env = dict(line.split("=", 1) for line in lines if "=" in line)
    assert "s3cret" not in env.values()
    assert (env["PATH"], env["LC_ALL"]) == (os.environ["PATH"], "C")
    # The shell adds the rest itself.
    assert set(env) <= set(os_env(os.environ)) | {"PWD", "OLDPWD", "SHLVL", "_"}


def test_a_build_without_a_release_names_the_ways_on(monkeypatch: pytest.MonkeyPatch) -> None:
    assert agent_runtime.unreleased_problem() is None
    monkeypatch.setattr(version, "qdash_version", lambda: "0.0.0")
    problem = agent_runtime.unreleased_problem()
    assert problem is not None
    for way in WAYS:
        assert way in str(problem)
    assert agent_runtime.unreleased_problem("/a/agent") is None
    for name in ("QDASH_AGENT_RUNTIME_PATH", "QDASH_AGENT_RUNTIME_VERSION"):
        assert agent_runtime.unreleased_problem(environ={name: "x"}) is None
        assert mcp.unreleased_problem(environ={name: "x"}) is not None, "qdash-mcp has its own"


def test_the_version_variable_must_name_a_release() -> None:
    environ = {"QDASH_AGENT_RUNTIME_VERSION": "v1.13.1", "QDASH_MCP_VERSION": "1.11.0"}
    assert agent_runtime.release_version(environ) == "1.13.1"
    with pytest.raises(AgentRuntimeError, match=r"^QDASH_AGENT_RUNTIME_VERSION must be") as exc:
        agent_runtime.release_version({"QDASH_AGENT_RUNTIME_VERSION": "s3cret"})
    assert "s3cret" not in str(exc.value)


def test_the_user_names_a_binary(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    binary = tmp_path / "agent"
    binary.write_bytes(SCRIPT)
    binary.chmod(0o755)
    expected = ResolvedAgentRuntime(binary, "override")
    assert agent_runtime.resolve_agent_runtime(str(binary), fetch=_never) == expected
    monkeypatch.setenv("QDASH_AGENT_RUNTIME_PATH", str(binary))
    assert agent_runtime.resolve_agent_runtime(fetch=_never) == expected
    binary.chmod(0o644)
    with pytest.raises(InvalidAgentRuntimePathError, match="is not executable"):
        agent_runtime.resolve_agent_runtime()
    assert issubclass(AgentRuntimeError, SupervisorError), "the start reports it"
