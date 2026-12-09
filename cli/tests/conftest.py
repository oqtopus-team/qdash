from __future__ import annotations

import io
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest

from qdash_cli.context import CliContext
from qdash_cli.main import run
from qdash_cli.runner import CommandResult

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path


@dataclass
class Call:
    argv: list[str]
    cwd: Path | None
    kind: str


@dataclass
class FakeRunner:
    """Records commands; ``results`` maps an argv prefix to the result it returns."""

    results: dict[tuple[str, ...], CommandResult] = field(default_factory=dict)
    programs: set[str] = field(default_factory=lambda: {"docker"})
    dump_bytes: bytes = b"archive"
    calls: list[Call] = field(default_factory=list)

    def _result(self, argv: Sequence[str]) -> CommandResult:
        for prefix in sorted(self.results, key=len, reverse=True):
            if tuple(argv[: len(prefix)]) == prefix:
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


@dataclass
class Harness:
    ctx: CliContext
    runner: FakeRunner
    stdin: io.StringIO
    stdout: io.StringIO
    stderr: io.StringIO

    def __call__(self, *argv: str) -> int:
        return run(argv, self.ctx)

    @property
    def out(self) -> str:
        return self.stdout.getvalue()

    @property
    def err(self) -> str:
        return self.stderr.getvalue()


@pytest.fixture
def harness() -> Harness:
    runner = FakeRunner()
    stdin, stdout, stderr = io.StringIO(), io.StringIO(), io.StringIO()
    ctx = CliContext(
        stdin=stdin,
        stdout=stdout,
        stderr=stderr,
        runner=runner,
        is_tty=False,
        http_ok=lambda _url: True,
        port_in_use=lambda _port: False,
        sleep=lambda _seconds: None,
        now=lambda: datetime(2026, 12, 9, 13, 30, 5, tzinfo=UTC),
    )
    return Harness(ctx, runner, stdin, stdout, stderr)


def compose_ls(*entries: tuple[str, str, Path | str]) -> CommandResult:
    """A ``docker compose ls --all --format json`` result for (name, status, file) entries."""
    payload = [
        {"Name": name, "Status": status, "ConfigFiles": str(config)}
        for name, status, config in entries
    ]
    return CommandResult(0, json.dumps(payload))


@pytest.fixture
def installed(harness: Harness, tmp_path: Path) -> Path:
    """An installation created with ``qdash init --local``."""
    target = tmp_path / "site"
    assert harness("init", "--local", str(target)) == 0
    harness.stdout.seek(0)
    harness.stdout.truncate()
    harness.runner.calls.clear()
    return target
