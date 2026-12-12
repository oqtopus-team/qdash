"""Clock, network, and process dependencies, replaced by fakes in tests."""

from __future__ import annotations

import os
import socket
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from qdash_cli.infra.http import default_cache_dir, fetch_json, fetch_text
from qdash_cli.infra.runner import CommandRunner, SubprocessRunner

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path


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


def local_now() -> datetime:
    """Return the current local time, timezone-aware."""
    return datetime.now(UTC).astimezone()


@dataclass
class RuntimeContext:
    """Side-effecting helpers every use case receives; it never writes to the terminal."""

    runner: CommandRunner = field(default_factory=SubprocessRunner)
    port_in_use: Callable[[int], bool] = port_in_use
    http_ok: Callable[[str], bool] = http_ok
    monotonic: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    now: Callable[[], datetime] = local_now
    # Compose lets the shell environment override .env, so use cases check for conflicts.
    environ: Mapping[str, str] = field(default_factory=lambda: os.environ)
    # Returns None on any failure, so a lookup never breaks a command.
    fetch_json: Callable[[str], object | None] = fetch_json
    fetch_text: Callable[[str], str | None] = fetch_text
    cache_dir: Path = field(default_factory=default_cache_dir)
