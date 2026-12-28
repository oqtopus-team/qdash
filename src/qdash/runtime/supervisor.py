"""Supervise the processes of one local QDash instance: start in order, stop in reverse.

The supervisor starts every child in its own session (``start_new_session=True``), so a
terminal Ctrl-C reaches only the supervisor, which then stops the children in reverse order:
SIGTERM to the child's process group, then SIGKILL after a bounded wait. A failed step stops
the children already started before the error is raised. The instance layout, state file,
and lock are in :mod:`qdash.runtime.instance`; process identity is in
:mod:`qdash.runtime.processes`.

``qdash server status`` and ``qdash server stop`` act on a PID only while its recorded start
time still matches, so a PID the system has since reused is never signalled.
"""

from __future__ import annotations

import os
import re
import signal
import subprocess
import time
from dataclasses import dataclass, replace
from functools import partial
from typing import IO, TYPE_CHECKING, Protocol

from qdash.common.env_registry import is_secret_env
from qdash.runtime.instance import (
    InstanceLayout,
    InstanceState,
    StateReadError,
    SupervisorError,
    lock_is_held,
    read_state,
    remove_state_if_current,
)
from qdash.runtime.processes import (
    ABANDONED,
    GONE,
    KILLED,
    OTHER,
    STILL_ALIVE,
    STOPPED,
    UNKNOWN,
    UNVERIFIABLE,
    ProcessRecord,
    group_alive,
    identity,
    owns,
    pid_alive,
    port_in_use,
    process_started,
    terminate,
    wait_for_exit,
)

if TYPE_CHECKING:
    import threading
    from collections.abc import Callable, Collection, Mapping, Sequence
    from pathlib import Path

POLL_SECONDS = 0.25
DEFAULT_STOP_TIMEOUT = 15.0


class Reporter(Protocol):
    """Where the supervisor reports progress; :mod:`qdash.runtime.local.runner` prints it."""

    def step(self, message: str) -> None:
        """A step has begun."""

    def ok(self, message: str, detail: str = "") -> None:
        """A step has completed."""

    def warn(self, message: str) -> None:
        """Something needs attention but the run goes on."""

    def fail(self, message: str) -> None:
        """A step has failed."""


class StartupError(SupervisorError):
    """A step failed; the processes started before it have been stopped."""


class StartupAborted(SupervisorError):
    """A signal arrived during startup; the processes started so far have been stopped."""


@dataclass(frozen=True)
class ServiceSpec:
    """A long-running child: its command, readiness check, and how long to wait for it."""

    name: str
    argv: Sequence[str]
    env: Mapping[str, str]
    log_name: str
    ready: Callable[[], bool]
    ready_timeout: float = 60.0
    stop_timeout: float = DEFAULT_STOP_TIMEOUT
    before_start: Callable[[], None] | None = None
    """Run right before the process starts; a failure rolls back without starting it."""
    after_ready: Callable[[], None] | None = None
    """Run once the service is ready, before the next step; a failure rolls back."""
    address: str = ""
    starting_message: str = ""
    ready_message: str = ""
    reload_requested: Callable[[Callable[[str], None]], bool] | None = None
    """For the dev worker only: ask to replace the process when it is idle."""


@dataclass(frozen=True)
class TaskSpec:
    """A one-shot child, such as the migrations, that must exit with status 0."""

    name: str
    argv: Sequence[str]
    env: Mapping[str, str]
    log_name: str
    timeout: float = 600.0
    starting_message: str = ""
    done_message: str = ""


Step = ServiceSpec | TaskSpec

_TAIL_BYTES = 8192
_TAIL_LINES = 20
_ANSI_CSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_SENSITIVE = re.compile(
    r"password|passwd|secret|(?<!unexpected )token|api[_-]?key|authorization|bearer |cookie|private[_ ]key"
    r"|://[^\s/]*@|://\S*\?",
    re.IGNORECASE,
)


def secret_values(env: Mapping[str, str]) -> list[str]:
    """The values in ``env`` that no log output may show."""
    return [value for key, value in env.items() if value and is_secret_env(key)]


def clean_log_line(line: str, secrets: Collection[str]) -> str:
    """``line`` without terminal control sequences, or a placeholder when it may hold a secret."""
    clean = "".join(c for c in _ANSI_CSI.sub("", line) if c.isprintable())
    if _SENSITIVE.search(clean) or any(value in clean for value in secrets):
        return "<redacted>"
    return clean


def _startup_tail(path: Path, env: Mapping[str, str]) -> str:
    """Read only complete log lines from a bounded suffix before ephemeral cleanup."""
    try:
        with path.open("rb") as log:
            size = log.seek(0, os.SEEK_END)
            log.seek(max(0, size - _TAIL_BYTES))
            data = log.read(_TAIL_BYTES)
    except OSError:
        return ""
    if size > _TAIL_BYTES:
        # The missing prefix could contain a credential label.
        data = data.partition(b"\n")[2]
    secrets = secret_values(env)
    lines = data.decode(errors="replace").splitlines()[-_TAIL_LINES:]
    return "\n".join(clean_log_line(line, secrets) for line in lines).strip()


def check_ports(ports: Mapping[str, int], host: str = "127.0.0.1") -> None:
    """Raise :class:`StartupError` when two services share a port or one is already taken."""
    seen: dict[int, str] = {}
    for name, port in ports.items():
        if not 0 < port < 65536:
            msg = f"the {name} port {port} is not between 1 and 65535"
            raise StartupError(msg)
        if port in seen:
            msg = f"{seen[port]} and {name} cannot both use port {port}"
            raise StartupError(msg)
        seen[port] = name
        if port_in_use(port, host):
            msg = (
                f"port {port} for {name} is already in use on {host}; stop what is "
                "listening there or choose another port"
            )
            raise StartupError(msg)


@dataclass
class _Running:
    spec: ServiceSpec
    popen: subprocess.Popen[bytes]
    record: ProcessRecord
    log: IO[bytes]
    draining: bool = False
    exit_reported: bool = False


class Supervisor:
    """Run ``steps`` in order, then watch the services until asked to stop."""

    def __init__(
        self,
        layout: InstanceLayout,
        steps: Sequence[Step],
        reporter: Reporter,
        stop_event: threading.Event,
        on_change: Callable[[list[ProcessRecord]], object] | None = None,
        *,
        ephemeral: bool = False,
    ) -> None:
        self.layout = layout
        self.ephemeral = ephemeral
        self.on_change = on_change
        self.steps = list(steps)
        self.reporter = reporter
        self.stop_event = stop_event
        self.running: list[_Running] = []
        self.task: ProcessRecord | None = None
        """The one-shot task running now, kept in ``server.json`` until it is reaped."""
        self.survivors: list[ProcessRecord] = []
        """Services whose process group outlived SIGKILL; kept in ``server.json``."""

    def _open_log(self, name: str) -> IO[bytes]:
        self.layout.logs_dir.mkdir(parents=True, exist_ok=True)
        return (self.layout.logs_dir / name).open("ab")

    def _spawn(
        self, argv: Sequence[str], env: Mapping[str, str], log: IO[bytes]
    ) -> subprocess.Popen[bytes]:
        # Not the home: Prefect and other pydantic-settings readers load a .env (and Prefect a
        # prefect.toml) from their working directory, which would bring <home>/.env back
        # behind --no-env-file, --env-file, or --demo. Every path a child gets is absolute.
        self.layout.run_dir.mkdir(parents=True, exist_ok=True)
        try:
            return subprocess.Popen(  # noqa: S603 - argv built by qdash, no shell
                list(argv),
                env=dict(env),
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                cwd=self.layout.run_dir,
            )
        except OSError as exc:
            msg = f"could not run {argv[0]}: {exc}"
            raise StartupError(msg) from exc

    def _changed(self) -> None:
        if self.on_change is not None:
            self.on_change(self.records())

    def _check_abort(self) -> None:
        if self.stop_event.is_set():
            msg = "interrupted during startup"
            raise StartupAborted(msg)

    def _startup_error(self, spec: Step, message: str) -> StartupError:
        path = self.layout.logs_dir / spec.log_name
        if not self.ephemeral:
            return StartupError(f"{message}; see {path}")
        tail = _startup_tail(path, spec.env)
        if tail:
            return StartupError(f"{message}\nLast lines of {spec.log_name}:\n{tail}")
        return StartupError(message)

    def _start_service(self, spec: ServiceSpec) -> None:
        self.reporter.step(spec.starting_message or f"Starting {spec.name}")
        if spec.before_start is not None:
            spec.before_start()
        log = self._open_log(spec.log_name)
        try:
            popen = self._spawn(spec.argv, spec.env, log)
        except BaseException:
            log.close()
            raise
        record = ProcessRecord(
            name=spec.name,
            pid=popen.pid,
            started=process_started(popen.pid),
            address=spec.address,
            log=str(self.layout.logs_dir / spec.log_name),
        )
        self.running.append(_Running(spec, popen, record, log))
        self._changed()
        started = time.monotonic()
        deadline = started + spec.ready_timeout
        while True:
            self._check_abort()
            if popen.poll() is not None:
                msg = f"{spec.name} exited with status {popen.returncode}"
                raise self._startup_error(spec, msg)
            if spec.ready():
                break
            if time.monotonic() >= deadline:
                msg = f"{spec.name} was not ready within {spec.ready_timeout:.0f} s"
                raise self._startup_error(spec, msg)
            self.stop_event.wait(POLL_SECONDS)
        if spec.after_ready is not None:
            spec.after_ready()
        elapsed = time.monotonic() - started
        self.reporter.ok(
            spec.ready_message or f"{spec.name} ready",
            f"{spec.address}  {elapsed:.1f}s".strip(),
        )

    def _run_task(self, spec: TaskSpec) -> None:
        self.reporter.step(spec.starting_message or f"Running {spec.name}")
        log_path = self.layout.logs_dir / spec.log_name
        started = time.monotonic()
        with self._open_log(spec.log_name) as log:
            popen = self._spawn(spec.argv, spec.env, log)
            # Recorded while it runs, so `qdash server stop` can stop a wedged migration
            # even when the supervisor itself was killed.
            self.task = ProcessRecord(
                name=spec.name,
                pid=popen.pid,
                started=process_started(popen.pid),
                log=str(log_path),
            )
            try:
                self._changed()
                deadline = started + spec.timeout
                while popen.poll() is None:
                    if self.stop_event.is_set() or time.monotonic() >= deadline:
                        terminate(popen.pid, DEFAULT_STOP_TIMEOUT, popen=popen)
                        self._check_abort()
                        msg = f"{spec.name} did not finish within {spec.timeout:.0f} s"
                        raise self._startup_error(spec, msg)
                    self.stop_event.wait(POLL_SECONDS)
            finally:
                outcome = STOPPED
                if popen.poll() is None or group_alive(popen.pid):
                    outcome = terminate(popen.pid, DEFAULT_STOP_TIMEOUT, popen=popen)
                if outcome != STILL_ALIVE:
                    self.task = None
                    self._changed()
        if popen.returncode != 0:
            msg = f"{spec.name} failed with status {popen.returncode}"
            raise self._startup_error(spec, msg)
        self.reporter.ok(
            spec.done_message or f"{spec.name} complete", f"{time.monotonic() - started:.1f}s"
        )

    def start(self) -> None:
        """Run every step; on any failure stop what was started, then re-raise."""
        try:
            for step in self.steps:
                self._check_abort()
                if isinstance(step, ServiceSpec):
                    self._start_service(step)
                else:
                    self._run_task(step)
        except BaseException as exc:
            self.reporter.fail(str(exc) or type(exc).__name__)
            try:
                self.shutdown(rollback=True)
            except Exception as cleanup:  # the startup failure is the error to report
                exc.add_note(f"rollback also failed: {type(cleanup).__name__}: {cleanup}")
            raise

    def records(self) -> list[ProcessRecord]:
        """What ``server.json`` lists, in start order: survivors, services, the active task."""
        records = [*self.survivors, *(running.record for running in self.running)]
        return records if self.task is None else [*records, self.task]

    def wait(self) -> str | None:
        """Block until a stop is requested (None) or a service exits (its name)."""
        while not self.stop_event.wait(POLL_SECONDS):
            for running in self.running:
                if running.spec.reload_requested is not None:
                    self._poll_worker(running, running.spec.reload_requested)
                elif running.popen.poll() is not None:
                    return running.spec.name
        return None

    def _poll_worker(
        self, worker: _Running, requested: Callable[[Callable[[str], None]], bool]
    ) -> None:
        """Interrupt only the Prefect leader once. Its flow processes must finish on their own."""
        exited = worker.popen.poll() is not None
        if not worker.draining:
            if exited and not worker.exit_reported:
                self.reporter.warn(
                    f"{worker.spec.name} stopped; edit a watched file to retry. See {worker.record.log}"
                )
                worker.exit_reported = True
            if not requested(self.reporter.step) or self.stop_event.is_set():
                return
            worker.draining = True
            if not exited:
                self.reporter.step(f"Reloading {worker.spec.name}")
                worker.popen.send_signal(signal.SIGINT)
                return
        if not exited or group_alive(worker.popen.pid) or self.stop_event.is_set():
            return
        worker.popen = self._spawn(worker.spec.argv, worker.spec.env, worker.log)
        pid = worker.popen.pid
        worker.record = replace(worker.record, pid=pid, started=process_started(pid))
        worker.draining = False
        worker.exit_reported = False
        self._changed()
        self.reporter.ok(f"{worker.spec.name} restarted", f"PID {pid}")

    def shutdown(self, *, rollback: bool = False) -> None:
        """Stop every service in reverse start order and close its log; idempotent.

        A failing ``on_change`` (such as a full disk while ``server.json`` is rewritten) never
        cuts the shutdown short: every service is still stopped and every log closed, and the
        first such error is raised at the end. A service that outlives SIGKILL stays in
        :attr:`survivors`, and so in ``server.json``, for ``qdash server stop`` to retry.
        """
        if rollback and self.running:
            self.reporter.step("Rolling back the services already started")
        first_error: Exception | None = None
        while self.running:
            running = self.running.pop()
            try:
                self._stop_one(running, rollback=rollback)
            finally:
                running.log.close()
            try:
                self._changed()
            except Exception as exc:  # kept for after every service is stopped
                first_error = first_error or exc
        if first_error is not None:
            raise first_error

    def _stop_one(self, running: _Running, *, rollback: bool) -> None:
        name, pid = running.spec.name, running.popen.pid
        # A leader that already exited can leave descendants in its group behind.
        if running.popen.poll() is None or group_alive(pid):
            if not rollback:
                self.reporter.step(f"Stopping {name}")
            outcome = terminate(pid, running.spec.stop_timeout, popen=running.popen)
            if outcome == STILL_ALIVE:
                self.survivors.append(running.record)
            _report_outcome(running.record, self.reporter, outcome)


def stop_records(
    records: Sequence[ProcessRecord], reporter: Reporter, timeout: float = DEFAULT_STOP_TIMEOUT
) -> bool:
    """Stop the recorded processes in reverse order, each only while it is still ours.

    Returns False when a process could not be verified or outlived SIGKILL: the caller then
    keeps ``server.json`` so a later ``qdash server stop`` can try again.
    """
    clean = True
    for record in reversed(records):
        verify = partial(_still_ours, record)
        who = identity(record)
        if who == GONE:
            # The leader is gone. While its group exists no new process can take the PID,
            # so a live group is still the one QDash started: stop what is left of it.
            if group_alive(record.pid):
                reporter.step(f"Stopping what is left of {record.name} (group {record.pid})")
                outcome = terminate(record.pid, timeout, verify=verify)
                clean = _report_outcome(record, reporter, outcome) and clean
        elif who == OTHER:
            reporter.warn(
                f"PID {record.pid} ({record.name}) is no longer the process QDash started; "
                "left untouched"
            )
        elif who == UNKNOWN:
            reporter.warn(
                f"PID {record.pid} ({record.name}) is running, but its start time cannot be "
                "verified; left untouched. Stop it yourself if it is QDash's."
            )
            clean = False
        else:
            reporter.step(f"Stopping {record.name} (PID {record.pid})")
            outcome = terminate(record.pid, timeout, verify=verify)
            clean = _report_outcome(record, reporter, outcome) and clean
    return clean


def _still_ours(record: ProcessRecord) -> str:
    """The leader's :func:`identity`, checked again right before SIGKILL.

    :data:`GONE` still allows SIGKILL: a live group whose leader is gone keeps its PGID
    reserved, so it is still the group QDash started.
    """
    return identity(record)


def _report_outcome(record: ProcessRecord, reporter: Reporter, outcome: str) -> bool:
    """Report ``outcome``; False when processes of ``record`` are still alive."""
    if outcome == KILLED:
        reporter.warn(f"{record.name} did not stop in time and was killed")
    elif outcome == ABANDONED:
        reporter.warn(
            f"PID {record.pid} ({record.name}) changed identity while stopping; not killed"
        )
    elif outcome == STILL_ALIVE:
        reporter.fail(
            f"{record.name} (process group {record.pid}) survived SIGKILL; it is kept in "
            "server.json, retry `qdash server stop` or stop it yourself"
        )
        return False
    elif outcome == UNVERIFIABLE:
        reporter.warn(
            f"PID {record.pid} ({record.name}) survived SIGTERM, and its start time can no "
            "longer be verified; not killed. Stop it yourself if it is QDash's."
        )
        return False
    else:
        reporter.ok(f"{record.name} stopped")
    return True


def _read_state_or_explain(layout: InstanceLayout) -> InstanceState | None:
    """The recorded state; raise :class:`SupervisorError` when it cannot be acted upon."""
    try:
        state = read_state(layout.state_file)
    except StateReadError as exc:
        if lock_is_held(layout):
            msg = f"{exc}, and a QDash supervisor still holds {layout.lock_file}"
        else:
            msg = f"{exc}; check that no QDash processes of {layout.home} remain, then remove it"
        raise SupervisorError(msg) from exc
    if state is None and lock_is_held(layout):
        msg = (
            f"a QDash server in {layout.home} is starting and has not recorded its processes "
            "yet; try again once `qdash server status` shows it running"
        )
        raise SupervisorError(msg)
    return state


@dataclass(frozen=True)
class InstanceOwner:
    """One run of an instance: its ID and the PID of its supervisor."""

    instance_id: str
    pid: int

    def owns(self, state: InstanceState) -> bool:
        return (state.instance_id, state.supervisor.pid) == (self.instance_id, self.pid)


def stop_instance(
    layout: InstanceLayout,
    reporter: Reporter,
    *,
    timeout: float = 60.0,
    service_timeout: float = DEFAULT_STOP_TIMEOUT,
    on_supervisor_exit: Callable[[], None] | None = None,
    owner: InstanceOwner | None = None,
) -> bool:
    """Stop the instance of ``layout``; False when none is recorded.

    With ``owner``, an instance that is not the owner's counts as none and is left alone.

    ``timeout`` bounds the wait for the supervisor; ``service_timeout`` is the grace period
    of each recorded process stopped here before SIGKILL.

    A live supervisor gets SIGTERM and stops its own children. Afterwards every recorded
    process is reconciled here, so children of a supervisor that was killed, or that ran
    out of time, are stopped too, each only if its start time matches. Raises
    :class:`SupervisorError` when the stop is incomplete: a process could not be verified
    or survived SIGKILL, the supervisor still holds the lock, the state is unreadable, or
    the instance is still starting. ``server.json`` is then kept.
    """
    state = _read_state_or_explain(layout)
    if state is None or (owner is not None and not owner.owns(state)):
        return False
    supervisor = state.supervisor
    if owns(supervisor):
        reporter.step(f"Asking the supervisor (PID {supervisor.pid}) to shut down")
        os.kill(supervisor.pid, signal.SIGTERM)
        if wait_for_exit(supervisor.pid, timeout, popen=None):
            reporter.ok("Supervisor exited")
        else:
            reporter.warn("The supervisor did not exit in time; stopping its services directly")
    elif pid_alive(supervisor.pid):
        reporter.warn(f"PID {supervisor.pid} is no longer the qdash supervisor; left untouched")
    clean = stop_records(state.services, reporter, service_timeout)
    if on_supervisor_exit is not None:
        on_supervisor_exit()
    if not clean:
        msg = "some QDash processes could not be stopped or verified; server.json was kept"
        raise SupervisorError(msg)
    if not remove_state_if_current(layout, state.instance_id) and lock_is_held(layout):
        try:
            current = read_state(layout.state_file)
        except StateReadError:
            current = None
        if current is not None and current.instance_id == state.instance_id:
            msg = "the supervisor is still shutting down; see `qdash server status`"
            raise SupervisorError(msg)
    return True


def service_states(state: InstanceState) -> dict[str, str]:
    """``running``, ``stopped``, or ``unknown`` (a reused PID) for each recorded process."""
    states: dict[str, str] = {}
    for record in [state.supervisor, *state.services]:
        if owns(record):
            states[record.name] = "running"
        elif pid_alive(record.pid):
            states[record.name] = "unknown"
        else:
            states[record.name] = "stopped"
    return states
