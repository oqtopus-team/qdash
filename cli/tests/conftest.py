from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
from typer.testing import CliRunner

from qdash_cli.cli.app import AppState, app
from qdash_cli.infra.github import RELEASE_COMPOSE_URL_TEMPLATE
from qdash_cli.infra.runner import CommandResult
from qdash_cli.infra.runtime import RuntimeContext
from qdash_cli.infra.templates import compose_template

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

FIXED_NOW = datetime(2026, 12, 9, 13, 30, 5, tzinfo=UTC)


def without_project(argv: Sequence[str]) -> list[str]:
    """Drop ``-p NAME`` after ``docker compose``, so results match on the subcommand."""
    if list(argv[:3]) == ["docker", "compose", "-p"]:
        return ["docker", "compose", *argv[4:]]
    return list(argv)


@dataclass
class Call:
    """One command; ``argv`` omits ``-p NAME``, which ``raw`` keeps."""

    raw: list[str]
    cwd: Path | None
    kind: str

    @property
    def argv(self) -> list[str]:
        return without_project(self.raw)


@dataclass
class FakeRunner:
    """Records commands; ``results`` maps an argv prefix to the result it returns."""

    results: dict[tuple[str, ...], CommandResult] = field(default_factory=dict)
    programs: set[str] = field(default_factory=lambda: {"docker"})
    dump_bytes: bytes = b"archive"
    calls: list[Call] = field(default_factory=list)

    def _result(self, argv: Sequence[str]) -> CommandResult:
        key = without_project(argv)
        for prefix in sorted(self.results, key=len, reverse=True):
            if tuple(key[: len(prefix)]) == prefix:
                return self.results[prefix]
        return CommandResult(0)

    def which(self, program: str) -> str | None:
        return f"/usr/bin/{program}" if program in self.programs else None

    def run(self, argv: Sequence[str], *, cwd: Path | None = None) -> CommandResult:
        self.calls.append(Call(list(argv), cwd, "run"))
        return self._result(argv)

    def run_interactive(self, argv: Sequence[str], *, cwd: Path | None = None) -> int:
        self.calls.append(Call(list(argv), cwd, "interactive"))
        return self._result(argv).returncode

    def run_to_file(
        self, argv: Sequence[str], output: Path, *, cwd: Path | None = None
    ) -> CommandResult:
        self.calls.append(Call(list(argv), cwd, "to_file"))
        result = self._result(argv)
        output.write_bytes(self.dump_bytes)
        return result

    def argvs(self) -> list[list[str]]:
        return [call.argv for call in self.calls]

    def raw_argvs(self) -> list[list[str]]:
        return [call.raw for call in self.calls]


# Refs whose deploy/compose.yaml FakeWeb serves by default, so upgrades between the test
# releases find a compose.yaml; tests of the offline paths clear ``texts``.
RELEASED_REFS = ("v1.2.3", "v1.4.0", "v2.0.0", "develop", "main")


def released_composes() -> dict[str, str]:
    """Each released ref's compose.yaml, identical to the bundled template."""
    return {
        RELEASE_COMPOSE_URL_TEMPLATE.format(ref=ref): compose_template() for ref in RELEASED_REFS
    }


@dataclass
class FakeWeb:
    """Serves JSON ``documents`` and ``texts`` by URL, records each request, and is offline
    for other URLs. GitHub's latest-release lookup is offline unless a test adds it."""

    documents: dict[str, object] = field(default_factory=dict)
    texts: dict[str, str] = field(default_factory=released_composes)
    requests: list[str] = field(default_factory=list)

    def __call__(self, url: str) -> object | None:
        self.requests.append(url)
        return self.documents.get(url)

    def text(self, url: str) -> str | None:
        self.requests.append(url)
        return self.texts.get(url)


def make_runtime(runner: FakeRunner, cache_dir: Path, web: FakeWeb | None = None) -> RuntimeContext:
    web = web or FakeWeb()
    return RuntimeContext(
        runner=runner,
        port_in_use=lambda _port: False,
        http_ok=lambda _url: True,
        sleep=lambda _seconds: None,
        now=lambda: FIXED_NOW,
        environ={},
        # Never the network: an unknown URL is offline.
        fetch_json=web,
        fetch_text=web.text,
        cache_dir=cache_dir,
    )


@dataclass
class Harness:
    """Invokes the Typer app; output accumulates until ``reset``."""

    runtime: RuntimeContext
    runner: FakeRunner
    is_tty: bool = False
    input: str = ""
    # 0.0.0 turns the automatic update check off; tests of the check set a release.
    version: str = "0.0.0"
    stdout_parts: list[str] = field(default_factory=list)
    stderr_parts: list[str] = field(default_factory=list)

    def __call__(self, *argv: str) -> int:
        result = CliRunner().invoke(
            app,
            list(argv),
            input=self.input,
            # Wide enough that Rich tables never fold long temporary paths, and colorless
            # so CI runners (where Rich enables ANSI colors under GITHUB_ACTIONS) match local runs.
            env={"COLUMNS": "400", "NO_COLOR": "1", "FORCE_COLOR": "", "TERM": "dumb"},
            catch_exceptions=False,
            obj=AppState(runtime=self.runtime, is_tty=self.is_tty, version=self.version),
            prog_name="qdash",
        )
        self.stdout_parts.append(result.stdout)
        self.stderr_parts.append(result.stderr)
        return result.exit_code

    @property
    def out(self) -> str:
        return "".join(self.stdout_parts)

    @property
    def err(self) -> str:
        return "".join(self.stderr_parts)

    def reset(self) -> None:
        self.stdout_parts.clear()
        self.stderr_parts.clear()


def compose_ls(*entries: tuple[str, str, Path | str]) -> CommandResult:
    """A ``docker compose ls --all --format json`` result for (name, status, file) entries."""
    payload = [
        {"Name": name, "Status": status, "ConfigFiles": str(config)}
        for name, status, config in entries
    ]
    return CommandResult(0, json.dumps(payload))


@pytest.fixture
def runner() -> FakeRunner:
    return FakeRunner()


@pytest.fixture
def web() -> FakeWeb:
    return FakeWeb()


@pytest.fixture
def runtime(runner: FakeRunner, web: FakeWeb, tmp_path: Path) -> RuntimeContext:
    return make_runtime(runner, tmp_path / "cache", web)


@pytest.fixture
def harness(runtime: RuntimeContext, runner: FakeRunner) -> Harness:
    return Harness(runtime, runner)


@pytest.fixture
def installed(harness: Harness, tmp_path: Path) -> Path:
    """An installation created with ``qdash init --local``."""
    target = tmp_path / "site"
    assert harness("init", "--local", str(target)) == 0
    harness.reset()
    harness.runner.calls.clear()
    return target
