"""Run ``qdash server start`` in the background and wait until it is ready.

``--detach`` and ``qdash server exec`` start the same command again in a session of its own, with
:data:`qdash.runtime.instance.HANDOFF_ENV` naming a private directory the two processes share:

- ``start.log``: the output of the new process until it is ready, shown when the start fails.
- ``owner.json``: the home and the instance ID, once the new process holds the instance lock, so a
  start that is killed can still be cleaned up. Without it the home belongs to someone else.
- ``ready.json``: the ready report. It appears in one step once every service is up, unlike
  ``server.json``, which lists services while they start.

Once ready, the new process moves its output to ``<home>/logs/supervisor.log``, and the starting
process deletes the directory.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from qdash.runtime.instance import (
    HANDOFF_ENV,
    InstanceLayout,
    InstanceLockedError,
    SupervisorError,
    delete_home,
    instance_lock,
    read_state,
)
from qdash.runtime.local.report import ReadyReport, write_json_atomically
from qdash.runtime.processes import group_alive, signal_group, terminate
from qdash.runtime.supervisor import InstanceOwner, stop_instance

if TYPE_CHECKING:
    from collections.abc import Generator, Mapping, Sequence

QDASH_COMMAND = (sys.executable, "-m", "qdash.cli")
START_LOG = "start.log"
OWNER_FILE = "owner.json"
READY_FILE = "ready.json"
SUPERVISOR_LOG = "supervisor.log"
STOP_TIMEOUT = 120.0
"""How long the supervisor may take to stop every service before it is killed."""
COMMAND_STOP_TIMEOUT = 10.0
"""How long a command may take to exit after a forwarded signal before it is killed."""
POLL_SECONDS = 0.1
_LOG_LINES = 40


class BackgroundStartError(RuntimeError):
    """The instance did not become ready. ``exit_code`` is that of its process, if it exited."""

    def __init__(self, message: str, *, exit_code: int | None = None) -> None:
        super().__init__(message)
        self.exit_code = exit_code


class BackgroundStartInterrupted(BackgroundStartError):
    """A signal arrived before the instance was ready."""


def record_owner(handoff: Path, home: Path, instance_id: str, *, ephemeral: bool) -> None:
    """In the new process, while it holds the instance lock: claim ``home``."""
    owner = {"home": str(home), "instance_id": instance_id, "ephemeral": ephemeral}
    write_json_atomically(handoff / OWNER_FILE, owner)


def complete_handoff(handoff: Path, layout: InstanceLayout, report: ReadyReport) -> None:
    """In the new process: move its output into the instance logs, then report it ready."""
    sys.stdout.flush()
    sys.stderr.flush()
    with (layout.logs_dir / SUPERVISOR_LOG).open("ab") as log:
        log.write((handoff / START_LOG).read_bytes())
        log.flush()
        os.dup2(log.fileno(), 1)
        os.dup2(log.fileno(), 2)
    write_json_atomically(handoff / READY_FILE, report)


@contextlib.contextmanager
def collect_signals() -> Generator[list[int]]:
    """Collect the stop signals that arrive in the block instead of acting on them."""
    received: list[int] = []
    previous = {}
    for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        # A command run under nohup keeps ignoring SIGHUP.
        if signal.getsignal(signum) != signal.SIG_IGN:
            previous[signum] = signal.signal(signum, lambda number, _frame: received.append(number))
    try:
        yield received
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)


class _Silent:
    """A supervisor reporter for a cleanup whose outcome the caller reports."""

    def step(self, message: str) -> None: ...

    def ok(self, message: str, detail: str = "") -> None: ...

    def warn(self, message: str) -> None: ...

    def fail(self, message: str) -> None: ...


def _delete_unused_home(layout: InstanceLayout) -> bool:
    """Delete an ephemeral home unless another instance uses it; False when it cannot be."""
    if not layout.home.exists():
        return True
    try:
        # Held while deleting, so no instance can start in the home meanwhile.
        with instance_lock(layout):
            return layout.state_file.exists() or delete_home(layout.home)
    except InstanceLockedError:
        return True


class BackgroundServer:
    """A ``qdash server start`` in a session of its own."""

    def __init__(self, process: subprocess.Popen[bytes], handoff: Path) -> None:
        self.process = process
        self.handoff = handoff
        self._owned: dict[str, Any] | None = None

    @classmethod
    def launch(cls, arguments: Sequence[str], environ: Mapping[str, str]) -> BackgroundServer:
        """Run ``qdash <arguments>``; its output goes to the start log."""
        handoff = Path(tempfile.mkdtemp(prefix="qdash-start-"))
        try:
            with (handoff / START_LOG).open("wb") as log:
                process = subprocess.Popen(  # noqa: S603 - this interpreter and the qdash command
                    [*QDASH_COMMAND, *arguments],
                    env={**environ, HANDOFF_ENV: str(handoff)},
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
        except BaseException:
            shutil.rmtree(handoff, ignore_errors=True)
            raise
        return cls(process, handoff)

    def wait_ready(self, timeout: float, signals: Sequence[int]) -> ReadyReport:
        """The ready report; a start that fails is cleaned up before this raises.

        Raises:
            BackgroundStartInterrupted: ``signals`` received one.
            BackgroundStartError: The process exited, or ``timeout`` seconds passed.
        """
        try:
            self._poll_ready(timeout, signals)
            text = self._ready_file.read_text(encoding="utf-8")
            report = cast("ReadyReport", json.loads(text))
        except BaseException:
            self.stop()
            raise
        self._release_handoff()
        return report

    @property
    def _ready_file(self) -> Path:
        return self.handoff / READY_FILE

    def _poll_ready(self, timeout: float, signals: Sequence[int]) -> None:
        deadline = time.monotonic() + timeout
        while not self._ready_file.exists():
            if signals:
                raise BackgroundStartInterrupted("interrupted while QDash was starting")
            exit_code = self.process.poll()
            if exit_code is not None and not self._ready_file.exists():
                msg = f"QDash did not start\n{self._start_output()}".rstrip()
                raise BackgroundStartError(msg, exit_code=exit_code)
            if time.monotonic() >= deadline:
                msg = f"QDash was not ready within {timeout:g} s\n{self._start_output()}".rstrip()
                raise BackgroundStartError(msg)
            time.sleep(POLL_SECONDS)

    def _start_output(self) -> str:
        try:
            text = (self.handoff / START_LOG).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        return "\n".join(text.splitlines()[-_LOG_LINES:])

    def _release_handoff(self) -> None:
        """Remember what the process owned, then delete the shared directory."""
        if self._owned is None:
            with contextlib.suppress(OSError, ValueError):
                self._owned = json.loads((self.handoff / OWNER_FILE).read_text(encoding="utf-8"))
        shutil.rmtree(self.handoff, ignore_errors=True)

    def stop(self, timeout: float = STOP_TIMEOUT) -> bool:
        """Stop the instance and delete an ephemeral home; False when something is left.

        The supervisor stops its own services. When it cannot, because it is stuck or was
        killed, the processes ``server.json`` lists are stopped here instead, but only while
        that file is still the one this process wrote.
        """
        if self.process.poll() is None:
            self.process.send_signal(signal.SIGTERM)
            try:
                self.process.wait(timeout)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        self._release_handoff()
        if self._owned is None:
            return True
        home = Path(self._owned["home"])
        layout = InstanceLayout(home)
        owner = InstanceOwner(self._owned["instance_id"], self.process.pid)
        try:
            state = read_state(layout.state_file)
            if state is not None:
                if not owner.owns(state):
                    return True
                stop_instance(layout, _Silent(), owner=owner)
        except SupervisorError:
            return False
        return not self._owned["ephemeral"] or _delete_unused_home(layout)


def run_command(command: Sequence[str], env: Mapping[str, str], signals: Sequence[int]) -> int:
    """Run ``command`` until it exits; return its exit status, 128 + N after signal N.

    The command leads a process group of its own. The ``signals`` that :func:`collect_signals`
    receives go to the whole group, and no process of the group outlives this call. A process
    that starts a session of its own leaves the group, and is not stopped.

    Raises:
        OSError: The command cannot be run.
    """
    process = subprocess.Popen(  # noqa: S603 - the user's own command
        list(command), env=dict(env), start_new_session=True
    )
    try:
        code = _forward_signals(process, signals)
    finally:
        if process.poll() is None or group_alive(process.pid):
            terminate(process.pid, COMMAND_STOP_TIMEOUT, popen=process)
    return code if code >= 0 else 128 - code


def _forward_signals(process: subprocess.Popen[bytes], signals: Sequence[int]) -> int:
    """The return code of ``process``, which is killed if it outlives a signal for too long."""
    seen = 0
    deadline: float | None = None
    while True:
        with contextlib.suppress(subprocess.TimeoutExpired):
            return process.wait(POLL_SECONDS)
        for signum in signals[seen:]:
            seen += 1
            signal_group(process.pid, signum)
            deadline = deadline or time.monotonic() + COMMAND_STOP_TIMEOUT
        if deadline is not None and time.monotonic() >= deadline:
            signal_group(process.pid, signal.SIGKILL)
