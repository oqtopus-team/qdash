"""Shared fixtures and helpers of the runtime tests: a reporter, real child processes."""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys
import threading
import time
from typing import TYPE_CHECKING

import pytest

from qdash.runtime import port_lock, processes
from qdash.runtime.instance import InstanceLayout
from qdash.runtime.local.agent_runtime import has_llm_provider_config

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path


@pytest.fixture(autouse=True)
def _private_host_state(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """Keep the user's downloads, port reservations, and instance out of the tests, and theirs
    out of it: the default home would hold a ``.env`` that ``qdash server start`` reads."""
    monkeypatch.setattr(port_lock, "LOCKS_PARENT", tmp_path_factory.mktemp("locks"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path_factory.mktemp("cache")))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path_factory.mktemp("data")))
    monkeypatch.delenv("QDASH_HOME", raising=False)


@pytest.fixture(autouse=True)
def _no_inherited_agent_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """A model credential of the shell running the tests would start an Agent Runtime."""
    settings = ("AGENT_", "QDASH_AGENT_", "PI_AGENT_RUNTIME_URL", "QDASH_MANAGED_")
    for name, value in list(os.environ.items()):
        if has_llm_provider_config({name: value}) or name.startswith(settings):
            monkeypatch.delenv(name)


class Recorder:
    def __init__(self) -> None:
        self.lines: list[tuple[str, str]] = []

    def step(self, message: str) -> None:
        self.lines.append(("step", message))

    def ok(self, message: str, detail: str = "") -> None:
        self.lines.append(("ok", message))

    def warn(self, message: str) -> None:
        self.lines.append(("warn", message))

    def fail(self, message: str) -> None:
        self.lines.append(("fail", message))


@pytest.fixture
def layout(tmp_path: Path) -> InstanceLayout:
    result = InstanceLayout(tmp_path / "home")
    result.create()
    return result


IGNORE_TERM = (
    "import os, pathlib, signal, sys, time\n"
    "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
    "ready = pathlib.Path(sys.argv[1])\n"
    "ready.with_suffix('.tmp').write_text(str(os.getpid()))\n"
    "ready.with_suffix('.tmp').rename(ready)\n"
    "time.sleep(120)\n"
)
LEADER = """
import pathlib, signal, subprocess, sys, time
pid_file, trigger, code = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2]), sys.argv[3]
subprocess.Popen([sys.executable, "-c", code, str(pid_file)])
signal.signal(signal.SIGTERM, lambda _signum, _frame: sys.exit(0))
while not trigger.exists():
    time.sleep(0.05)
"""


def wait_dead(pid: int, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not processes.pid_alive(pid):
            return True
        time.sleep(0.05)
    return False


@pytest.fixture
def sleeper() -> Iterator[subprocess.Popen[bytes]]:
    process = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True
    )
    # Reap it as soon as it exits, as its real parent would, so no zombie looks alive.
    threading.Thread(target=process.wait, daemon=True).start()
    yield process
    if process.poll() is None:
        process.kill()
    process.wait()


def wait_started(pid: int) -> str:
    for _ in range(50):
        started = processes.process_started(pid)
        if started is not None:
            return started
        time.sleep(0.05)
    raise AssertionError("ps did not report the process")


@pytest.fixture
def term_ignorer(tmp_path: Path) -> Iterator[int]:
    ready = tmp_path / "ignorer.pid"
    process = subprocess.Popen(  # noqa: S603 - this interpreter, fixed code
        [sys.executable, "-c", IGNORE_TERM, str(ready)], start_new_session=True
    )
    threading.Thread(target=process.wait, daemon=True).start()
    for _ in range(200):
        if ready.exists():
            break
        time.sleep(0.05)
    yield process.pid
    with contextlib.suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGKILL)
