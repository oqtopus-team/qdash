"""Supervise the processes of one local QDash instance: start in order, stop in reverse.

An instance lives in its home directory::

    <home>/config/          generated local credentials (0600), never the SDK config.toml
    <home>/data/mongo/db/   the mongod dbpath, with qdash-mongod.json next to it
    <home>/data/prefect/    PREFECT_HOME and the Prefect SQLite database
    <home>/data/calib/      calibration data, unless CALIB_DATA_PATH is set
    <home>/logs/            one log file per service
    <home>/run/server.lock  held by the running supervisor; a second start fails fast
    <home>/run/server.json  PIDs, process start times, addresses, and paths; no secrets

The supervisor starts every child in its own session (``start_new_session=True``), so a
terminal Ctrl-C reaches only the supervisor, which then stops the children in reverse order:
SIGTERM to the child's process group, then SIGKILL after a bounded wait. A failed step stops
the children already started before the error is raised.

``qdash server status`` and ``qdash server stop`` act on a PID only while its recorded start
time still matches, so a PID the system has since reused is never signalled.
"""

from __future__ import annotations

import contextlib
import json
import os
import signal
import socket
import subprocess
import time
from dataclasses import asdict, dataclass, field
from typing import IO, TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    import threading
    from collections.abc import Callable, Generator, Mapping, Sequence
    from pathlib import Path

STATE_VERSION = 1
POLL_SECONDS = 0.25
DEFAULT_STOP_TIMEOUT = 15.0


class Reporter(Protocol):
    """Where the supervisor reports progress; :mod:`qdash.runtime.local` prints it."""

    def step(self, message: str) -> None:
        """A step has begun."""

    def ok(self, message: str, detail: str = "") -> None:
        """A step has completed."""

    def warn(self, message: str) -> None:
        """Something needs attention but the run goes on."""

    def fail(self, message: str) -> None:
        """A step has failed."""


class SupervisorError(RuntimeError):
    """The instance could not be started, or is already running."""


class StartupError(SupervisorError):
    """A step failed; the processes started before it have been stopped."""


class StartupAborted(SupervisorError):
    """A signal arrived during startup; the processes started so far have been stopped."""


class InstanceLockedError(SupervisorError):
    """Another supervisor holds the instance lock of this home."""


@dataclass(frozen=True)
class InstanceLayout:
    """The directories and files of the instance in ``home``."""

    home: Path

    @property
    def config_dir(self) -> Path:
        return self.home / "config"

    @property
    def credentials_file(self) -> Path:
        return self.config_dir / "mongo-credentials.json"

    @property
    def data_dir(self) -> Path:
        return self.home / "data"

    @property
    def mongo_dir(self) -> Path:
        return self.data_dir / "mongo"

    @property
    def mongo_dbpath(self) -> Path:
        return self.mongo_dir / "db"

    @property
    def prefect_dir(self) -> Path:
        return self.data_dir / "prefect"

    @property
    def calib_dir(self) -> Path:
        return self.data_dir / "calib"

    @property
    def logs_dir(self) -> Path:
        return self.home / "logs"

    @property
    def run_dir(self) -> Path:
        return self.home / "run"

    @property
    def state_file(self) -> Path:
        return self.run_dir / "server.json"

    @property
    def lock_file(self) -> Path:
        return self.run_dir / "server.lock"

    def create(self) -> None:
        """Create the directories; the config directory is private to the user."""
        for directory in (
            self.home,
            self.mongo_dbpath,
            self.prefect_dir,
            self.logs_dir,
            self.run_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)
        self.config_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.config_dir.chmod(0o700)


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
    after_ready: Callable[[], None] | None = None
    """Run once the service is ready, before the next step; a failure rolls back."""
    address: str = ""
    starting_message: str = ""
    ready_message: str = ""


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


@dataclass(frozen=True)
class ProcessRecord:
    """One process of ``server.json``: the PID with the start time that identifies it."""

    name: str
    pid: int
    started: str | None
    address: str = ""
    log: str = ""


@dataclass
class InstanceState:
    """The contents of ``run/server.json``. It never holds a credential."""

    mode: str
    home: str
    ephemeral: bool
    started_at: float
    supervisor: ProcessRecord
    services: list[ProcessRecord] = field(default_factory=list)
    ports: dict[str, int] = field(default_factory=dict)
    paths: dict[str, str] = field(default_factory=dict)
    ui: bool = False
    instance_id: str = ""
    """Unique per run, so ``stop`` never deletes the state of a replacement instance."""
    version: int = STATE_VERSION

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2) + "\n"

    @classmethod
    def from_json(cls, text: str) -> InstanceState:
        raw: dict[str, Any] = json.loads(text)
        return cls(
            mode=str(raw["mode"]),
            home=str(raw["home"]),
            ephemeral=bool(raw.get("ephemeral", False)),
            started_at=float(raw.get("started_at", 0.0)),
            supervisor=ProcessRecord(**raw["supervisor"]),
            services=[ProcessRecord(**record) for record in raw.get("services", [])],
            ports={str(key): int(value) for key, value in raw.get("ports", {}).items()},
            paths={str(key): str(value) for key, value in raw.get("paths", {}).items()},
            ui=bool(raw.get("ui", False)),
            instance_id=str(raw.get("instance_id", "")),
            version=int(raw.get("version", STATE_VERSION)),
        )


def write_state(path: Path, state: InstanceState) -> None:
    """Write ``state`` atomically."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(state.to_json(), encoding="utf-8")
    temporary.replace(path)


def read_state(path: Path) -> InstanceState | None:
    """The state at ``path``, or None when there is none or it is unreadable."""
    try:
        return InstanceState.from_json(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def process_started(pid: int) -> str | None:
    """The start time ``ps`` reports for ``pid``, or None when it is not running.

    Together with the PID it identifies a process: a reused PID has a later start time.
    """
    if pid <= 0:
        return None
    try:
        result = subprocess.run(  # noqa: S603 - fixed ps arguments
            ["ps", "-o", "lstart=", "-p", str(pid)],  # noqa: S607 - ps from PATH
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
            env={**os.environ, "LC_ALL": "C"},
        )
    except (OSError, subprocess.SubprocessError):
        return None
    started = " ".join(result.stdout.split())
    return started if result.returncode == 0 and started else None


def pid_alive(pid: int) -> bool:
    """Whether a process with ``pid`` exists (it may belong to another user)."""
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def owns(record: ProcessRecord) -> bool:
    """Whether ``record``'s PID is still the process QDash started (same start time)."""
    if record.started is None or not pid_alive(record.pid):
        return False
    return process_started(record.pid) == record.started


def signal_group(pid: int, signum: int) -> None:
    """Send ``signum`` to the process group ``pid`` leads, or to ``pid`` alone."""
    with contextlib.suppress(ProcessLookupError, PermissionError):
        try:
            os.killpg(pid, signum)
        except (ProcessLookupError, PermissionError):
            os.kill(pid, signum)


def wait_for_exit(pid: int, timeout: float, *, popen: subprocess.Popen[bytes] | None) -> bool:
    """Wait up to ``timeout`` seconds for ``pid`` to exit; True when it has."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if popen is not None:
            if popen.poll() is not None:
                return True
        elif not pid_alive(pid):
            return True
        time.sleep(0.05)
    return popen.poll() is not None if popen is not None else not pid_alive(pid)


def group_alive(pgid: int) -> bool:
    """Whether any process is left in the process group ``pgid``."""
    if pgid <= 0:
        return False
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _group_gone(pid: int, popen: subprocess.Popen[bytes] | None) -> bool:
    # poll() first: it reaps the leader, which would otherwise stay in the group as a zombie.
    leader_gone = popen.poll() is not None if popen is not None else not pid_alive(pid)
    return leader_gone and not group_alive(pid)


def _wait_group_gone(pid: int, timeout: float, popen: subprocess.Popen[bytes] | None) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _group_gone(pid, popen):
            return True
        time.sleep(0.05)
    return _group_gone(pid, popen)


STOPPED = "stopped"
KILLED = "killed"
ABANDONED = "abandoned"


def terminate(
    pid: int,
    timeout: float,
    *,
    popen: subprocess.Popen[bytes] | None = None,
    verify: Callable[[], bool] | None = None,
) -> str:
    """SIGTERM the process group ``pid`` leads, then SIGKILL whatever is left of it.

    The group is stopped only when the leader and every descendant in it have exited, so a
    descendant that ignores SIGTERM is killed after ``timeout`` even if the leader is gone.
    ``verify`` is asked again right before SIGKILL; when it answers False the group is no
    longer ours and is left alone. Returns :data:`STOPPED`, :data:`KILLED`, or
    :data:`ABANDONED`.
    """
    signal_group(pid, signal.SIGTERM)
    if _wait_group_gone(pid, timeout, popen):
        return STOPPED
    if verify is not None and not verify():
        return ABANDONED
    signal_group(pid, signal.SIGKILL)
    _wait_group_gone(pid, 5.0, popen)
    return KILLED


def port_in_use(port: int, host: str = "127.0.0.1") -> bool:
    """Whether something already listens on ``host:port``."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.5)
        return probe.connect_ex((host, port)) == 0


def free_port(host: str = "127.0.0.1") -> int:
    """A port the OS reports free on ``host`` right now."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind((host, 0))
        return int(probe.getsockname()[1])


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


@contextlib.contextmanager
def instance_lock(layout: InstanceLayout) -> Generator[None]:
    """Hold ``run/server.lock`` for the life of the supervisor; fail if another holds it."""
    from filelock import FileLock, Timeout

    layout.run_dir.mkdir(parents=True, exist_ok=True)
    lock = FileLock(str(layout.lock_file))
    try:
        lock.acquire(timeout=0)
    except Timeout as exc:
        msg = (
            f"another qdash server is already running with home {layout.home}; "
            "see `qdash server status` or stop it with `qdash server stop`"
        )
        raise InstanceLockedError(msg) from exc
    try:
        yield
    finally:
        lock.release()


def lock_is_held(layout: InstanceLayout) -> bool:
    """Whether a running supervisor holds the instance lock."""
    from filelock import FileLock, Timeout

    if not layout.lock_file.exists():
        return False
    lock = FileLock(str(layout.lock_file))
    try:
        lock.acquire(timeout=0)
    except Timeout:
        return True
    lock.release()
    return False


@dataclass
class _Running:
    spec: ServiceSpec
    popen: subprocess.Popen[bytes]
    record: ProcessRecord
    log: IO[bytes]


class Supervisor:
    """Run ``steps`` in order, then watch the services until asked to stop."""

    def __init__(
        self,
        layout: InstanceLayout,
        steps: Sequence[Step],
        reporter: Reporter,
        stop_event: threading.Event,
        on_change: Callable[[list[ProcessRecord]], None] | None = None,
    ) -> None:
        self.layout = layout
        self.on_change = on_change
        self.steps = list(steps)
        self.reporter = reporter
        self.stop_event = stop_event
        self.running: list[_Running] = []

    def _open_log(self, name: str) -> IO[bytes]:
        self.layout.logs_dir.mkdir(parents=True, exist_ok=True)
        return (self.layout.logs_dir / name).open("ab")

    def _spawn(
        self, argv: Sequence[str], env: Mapping[str, str], log: IO[bytes]
    ) -> subprocess.Popen[bytes]:
        try:
            return subprocess.Popen(  # noqa: S603 - argv built by qdash, no shell
                list(argv),
                env=dict(env),
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                cwd=self.layout.home,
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

    def _start_service(self, spec: ServiceSpec) -> None:
        self.reporter.step(spec.starting_message or f"Starting {spec.name}")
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
        log_path = self.layout.logs_dir / spec.log_name
        started = time.monotonic()
        deadline = started + spec.ready_timeout
        while True:
            self._check_abort()
            if popen.poll() is not None:
                msg = f"{spec.name} exited with status {popen.returncode}; see {log_path}"
                raise StartupError(msg)
            if spec.ready():
                break
            if time.monotonic() >= deadline:
                msg = f"{spec.name} was not ready within {spec.ready_timeout:.0f} s; see {log_path}"
                raise StartupError(msg)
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
            try:
                deadline = started + spec.timeout
                while popen.poll() is None:
                    if self.stop_event.is_set() or time.monotonic() >= deadline:
                        terminate(popen.pid, DEFAULT_STOP_TIMEOUT, popen=popen)
                        self._check_abort()
                        msg = f"{spec.name} did not finish within {spec.timeout:.0f} s"
                        raise StartupError(msg)
                    self.stop_event.wait(POLL_SECONDS)
            finally:
                if popen.poll() is None:
                    terminate(popen.pid, DEFAULT_STOP_TIMEOUT, popen=popen)
        if popen.returncode != 0:
            msg = f"{spec.name} failed with status {popen.returncode}; see {log_path}"
            raise StartupError(msg)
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
            self.shutdown(rollback=True)
            raise

    def records(self) -> list[ProcessRecord]:
        """The records of the running services, in start order."""
        return [running.record for running in self.running]

    def wait(self) -> str | None:
        """Block until a stop is requested (None) or a service exits (its name)."""
        while not self.stop_event.wait(POLL_SECONDS):
            for running in self.running:
                if running.popen.poll() is not None:
                    return running.spec.name
        return None

    def shutdown(self, *, rollback: bool = False) -> None:
        """Stop the services in reverse start order; idempotent."""
        if rollback and self.running:
            self.reporter.step("Rolling back the services already started")
        while self.running:
            running = self.running.pop()
            name = running.spec.name
            pid = running.popen.pid
            # A leader that already exited can leave descendants in its group behind.
            if running.popen.poll() is None or group_alive(pid):
                if not rollback:
                    self.reporter.step(f"Stopping {name}")
                outcome = terminate(pid, running.spec.stop_timeout, popen=running.popen)
                if outcome == KILLED:
                    self.reporter.warn(f"{name} did not stop in time and was killed")
                else:
                    self.reporter.ok(f"{name} stopped")
            running.log.close()
            self._changed()


def stop_records(
    records: Sequence[ProcessRecord], reporter: Reporter, timeout: float = DEFAULT_STOP_TIMEOUT
) -> None:
    """Stop the recorded processes in reverse order, each only while it is still ours."""
    for record in reversed(records):
        if not pid_alive(record.pid):
            # The leader is gone. While its group exists no new process can take the PID,
            # so a live group is still the one QDash started: stop what is left of it.
            if group_alive(record.pid):
                reporter.step(f"Stopping what is left of {record.name} (group {record.pid})")
                _report_outcome(
                    record,
                    reporter,
                    terminate(record.pid, timeout, verify=lambda r=record: _still_ours(r)),
                )
            continue
        if not owns(record):
            reporter.warn(
                f"PID {record.pid} ({record.name}) is no longer the process QDash started; "
                "left untouched"
            )
            continue
        reporter.step(f"Stopping {record.name} (PID {record.pid})")
        _report_outcome(
            record, reporter, terminate(record.pid, timeout, verify=lambda r=record: _still_ours(r))
        )


def _still_ours(record: ProcessRecord) -> bool:
    """Checked again before SIGKILL: the leader is gone, or it is still the recorded process."""
    return not pid_alive(record.pid) or owns(record)


def _report_outcome(record: ProcessRecord, reporter: Reporter, outcome: str) -> None:
    if outcome == KILLED:
        reporter.warn(f"{record.name} did not stop in time and was killed")
    elif outcome == ABANDONED:
        reporter.warn(
            f"PID {record.pid} ({record.name}) changed identity while stopping; not killed"
        )
    else:
        reporter.ok(f"{record.name} stopped")


def stop_instance(
    layout: InstanceLayout,
    reporter: Reporter,
    *,
    timeout: float = 60.0,
    on_supervisor_exit: Callable[[], None] | None = None,
) -> bool:
    """Stop the instance of ``layout``; False when none is running.

    A live supervisor gets SIGTERM and stops its own children. When it is gone but children
    remain (it was killed), they are stopped here, each only if its start time matches.
    """
    state = read_state(layout.state_file)
    if state is None:
        return False
    supervisor = state.supervisor
    if owns(supervisor):
        reporter.step(f"Asking the supervisor (PID {supervisor.pid}) to shut down")
        os.kill(supervisor.pid, signal.SIGTERM)
        if wait_for_exit(supervisor.pid, timeout, popen=None):
            reporter.ok("Supervisor stopped its services")
        else:
            reporter.warn("The supervisor did not exit in time; stopping its services directly")
            stop_records(state.services, reporter)
    else:
        if pid_alive(supervisor.pid):
            reporter.warn(f"PID {supervisor.pid} is no longer the qdash supervisor; left untouched")
        stop_records(state.services, reporter)
    if on_supervisor_exit is not None:
        on_supervisor_exit()
    remove_state_if_current(layout, state.instance_id)
    return True


def remove_state_if_current(layout: InstanceLayout, instance_id: str) -> bool:
    """Delete ``server.json`` only if it still describes ``instance_id``; True if deleted.

    A replacement instance that started meanwhile holds the lock and owns the file, so the
    check runs under a non-blocking lock and leaves the file alone when another holds it.
    """
    from filelock import FileLock, Timeout

    lock = FileLock(str(layout.lock_file))
    try:
        lock.acquire(timeout=0)
    except Timeout:
        return False
    try:
        current = read_state(layout.state_file)
        if current is None or current.instance_id != instance_id:
            return False
        layout.state_file.unlink(missing_ok=True)
        return True
    finally:
        lock.release()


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
