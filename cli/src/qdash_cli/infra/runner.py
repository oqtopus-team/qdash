"""External command execution behind a protocol, so commands are testable without Docker."""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path


_STDERR_FD = 2


@dataclass(frozen=True)
class CommandResult:
    """Exit status and captured output of one command."""

    returncode: int
    stdout: str = ""
    stderr: str = ""

    @property
    def ok(self) -> bool:
        """Whether the command exited with status 0."""
        return self.returncode == 0


class CommandRunner(Protocol):
    """Runs external programs from explicit argument lists."""

    def which(self, program: str) -> str | None:
        """Return the absolute path of ``program`` on PATH, or None."""
        ...

    def run(self, argv: Sequence[str], *, cwd: Path | None = None) -> CommandResult:
        """Run ``argv`` and capture its output as text."""
        ...

    def run_interactive(self, argv: Sequence[str], *, cwd: Path | None = None) -> int:
        """Run ``argv`` attached to this process's terminal and return its exit status."""
        ...

    def run_to_file(
        self, argv: Sequence[str], output: Path, *, cwd: Path | None = None
    ) -> CommandResult:
        """Run ``argv`` with its standard output written to ``output`` as bytes."""
        ...


@dataclass(frozen=True)
class SubprocessRunner:
    """CommandRunner on :mod:`subprocess`; never uses a shell.

    With ``stdout_to_stderr``, interactive commands write to standard error, which keeps
    standard output for the one ``--json`` document.
    """

    stdout_to_stderr: bool = False

    def which(self, program: str) -> str | None:
        """Return the absolute path of ``program`` on PATH, or None."""
        return shutil.which(program)

    def _resolve(self, argv: Sequence[str]) -> list[str]:
        if not argv:
            raise ValueError("empty command")
        program = shutil.which(argv[0])
        if program is None:
            raise FileNotFoundError(f"{argv[0]} not found on PATH")
        return [program, *argv[1:]]

    def run(self, argv: Sequence[str], *, cwd: Path | None = None) -> CommandResult:
        """Run ``argv`` and capture its output as text."""
        try:
            command = self._resolve(argv)
        except FileNotFoundError as err:
            return CommandResult(returncode=127, stderr=str(err))
        # The argument list is built by this package, never parsed from a shell string.
        completed = subprocess.run(  # noqa: S603
            command, cwd=cwd, capture_output=True, text=True, check=False
        )
        return CommandResult(completed.returncode, completed.stdout, completed.stderr)

    def run_interactive(self, argv: Sequence[str], *, cwd: Path | None = None) -> int:
        """Run ``argv`` attached to this process's terminal and return its exit status."""
        try:
            command = self._resolve(argv)
        except FileNotFoundError:
            return 127
        # The descriptor, not sys.stderr: a replaced sys.stderr may have no file behind it.
        stdout = _STDERR_FD if self.stdout_to_stderr else None
        return subprocess.run(command, cwd=cwd, stdout=stdout, check=False).returncode  # noqa: S603

    def run_to_file(
        self, argv: Sequence[str], output: Path, *, cwd: Path | None = None
    ) -> CommandResult:
        """Run ``argv`` with its standard output written to ``output`` as bytes."""
        try:
            command = self._resolve(argv)
        except FileNotFoundError as err:
            return CommandResult(returncode=127, stderr=str(err))
        with output.open("wb") as sink:
            completed = subprocess.run(  # noqa: S603
                command, cwd=cwd, stdout=sink, stderr=subprocess.PIPE, check=False
            )
        return CommandResult(completed.returncode, stderr=completed.stderr.decode(errors="replace"))
