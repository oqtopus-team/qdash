"""The I/O, clock, and process dependencies every command receives."""

from __future__ import annotations

import socket
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, TextIO

from qdash_cli.runner import CommandRunner, SubprocessRunner

if TYPE_CHECKING:
    from collections.abc import Callable


class CliError(Exception):
    """A failure reported to the user as ``error: <message>`` with exit status 1."""


def http_ok(url: str, timeout: float = 3.0) -> bool:
    """Return whether ``url`` answers HTTP 200, bypassing any proxy from the environment."""
    if not url.startswith(("http://", "https://")):
        return False
    # An HTTP(S)_PROXY meant for image pulls would route localhost away.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=timeout) as response:
            return bool(response.status == 200)
    except (urllib.error.URLError, OSError, ValueError):
        return False


def port_in_use(port: int, host: str = "127.0.0.1") -> bool:
    """Return whether something already listens on ``host:port``."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.5)
        return probe.connect_ex((host, port)) == 0


def _local_now() -> datetime:
    return datetime.now(UTC).astimezone()


@dataclass
class CliContext:
    """Streams and side-effecting helpers, replaced by fakes in tests."""

    stdin: TextIO = field(default_factory=lambda: sys.stdin)
    stdout: TextIO = field(default_factory=lambda: sys.stdout)
    stderr: TextIO = field(default_factory=lambda: sys.stderr)
    runner: CommandRunner = field(default_factory=SubprocessRunner)
    is_tty: bool = False
    http_ok: Callable[[str], bool] = http_ok
    port_in_use: Callable[[int], bool] = port_in_use
    sleep: Callable[[float], None] = time.sleep
    monotonic: Callable[[], float] = time.monotonic
    now: Callable[[], datetime] = _local_now

    @classmethod
    def from_process(cls) -> CliContext:
        """Return a context bound to this process's terminal."""
        return cls(is_tty=sys.stdin.isatty() and sys.stdout.isatty())

    def out(self, message: str = "") -> None:
        """Write one line to standard output."""
        self.stdout.write(f"{message}\n")

    def err(self, message: str) -> None:
        """Write one line to standard error."""
        self.stderr.write(f"{message}\n")

    def prompt(self, question: str, default: str) -> str:
        """Ask ``question`` on the terminal and return the answer or ``default``."""
        suffix = f" [{default}]" if default else ""
        self.stdout.write(f"{question}{suffix}: ")
        self.stdout.flush()
        answer = self.stdin.readline().strip()
        return answer or default
