"""The process supervisor, with real child processes: order, rollback, signals, ownership."""

from __future__ import annotations

import contextlib
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from typing import TYPE_CHECKING, Any

import pytest

from qdash.runtime import supervisor as sv
from qdash.runtime.supervisor import (
    InstanceLayout,
    InstanceState,
    ProcessRecord,
    ServiceSpec,
    StartupAborted,
    StartupError,
    Supervisor,
    TaskSpec,
)

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence
    from pathlib import Path

CHILD = """
import pathlib, signal, sys, time
name, events, mode = sys.argv[1], pathlib.Path(sys.argv[2]), sys.argv[3]

def log(text):
    with events.open("a") as handle:
        handle.write(text + "\\n")

def on_term(_signum, _frame):
    log("stop:" + name)
    if mode != "stubborn":
        sys.exit(0)

signal.signal(signal.SIGTERM, on_term)
log("start:" + name)
if mode == "crash":
    sys.exit(3)
(events.parent / (name + ".ready")).touch()
while True:
    time.sleep(0.05)
"""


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


@pytest.fixture
def child(tmp_path: Path) -> Path:
    path = tmp_path / "child.py"
    path.write_text(CHILD, encoding="utf-8")
    return path


def _service(
    child: Path, layout: InstanceLayout, name: str, mode: str = "normal", **kwargs: object
) -> ServiceSpec:
    events = layout.home / "events.log"
    ready = layout.home / f"{name}.ready"
    options: dict[str, Any] = {"ready_timeout": 10.0, "stop_timeout": 5.0} | kwargs
    return ServiceSpec(
        name=name,
        argv=[sys.executable, str(child), name, str(events), mode],
        env=dict(os.environ),
        log_name=f"{name}.log",
        ready=ready.exists,
        address=f"addr-{name}",
        **options,
    )


def _task(name: str, code: str, timeout: float = 10.0) -> TaskSpec:
    return TaskSpec(
        name=name,
        argv=[sys.executable, "-c", code],
        env=dict(os.environ),
        log_name=f"{name}.log",
        timeout=timeout,
    )


def _events(layout: InstanceLayout) -> list[str]:
    path = layout.home / "events.log"
    return path.read_text().split() if path.exists() else []


def _supervisor(
    layout: InstanceLayout, steps: Sequence[sv.Step], event: threading.Event | None = None
) -> Supervisor:
    return Supervisor(layout, steps, Recorder(), event or threading.Event())


def test_layout_keeps_config_private(layout: InstanceLayout) -> None:
    assert layout.config_dir.stat().st_mode & 0o777 == 0o700
    for directory in (layout.mongo_dbpath, layout.prefect_dir, layout.logs_dir, layout.run_dir):
        assert directory.is_dir()
    assert layout.state_file == layout.home / "run" / "server.json"
    assert layout.lock_file == layout.home / "run" / "server.lock"


def test_starts_in_order_and_stops_in_reverse(layout: InstanceLayout, child: Path) -> None:
    steps = [
        _service(child, layout, "mongo"),
        _service(child, layout, "prefect"),
        _task("migrate", "print('migrated')"),
        _service(child, layout, "api"),
    ]
    changes: list[list[str]] = []
    supervisor = Supervisor(
        layout,
        steps,
        Recorder(),
        threading.Event(),
        on_change=lambda records: changes.append([r.name for r in records]),
    )
    supervisor.start()
    assert [r.name for r in supervisor.records()] == ["mongo", "prefect", "api"]
    assert all(r.started for r in supervisor.records())
    assert (layout.logs_dir / "migrate.log").read_text().strip() == "migrated"
    supervisor.shutdown()
    assert _events(layout) == [
        "start:mongo", "start:prefect", "start:api", "stop:api", "stop:prefect", "stop:mongo",
    ]  # fmt: skip
    assert changes[:3] == [["mongo"], ["mongo", "prefect"], ["mongo", "prefect", "api"]]
    assert changes[-1] == []


def test_a_crashing_service_rolls_back_the_started_ones(
    layout: InstanceLayout, child: Path
) -> None:
    steps = [
        _service(child, layout, "mongo"),
        _service(child, layout, "prefect"),
        _service(child, layout, "api", "crash"),
        _service(child, layout, "worker"),
    ]
    supervisor = _supervisor(layout, steps)
    with pytest.raises(StartupError, match="api exited with status 3"):
        supervisor.start()
    assert supervisor.running == []
    assert _events(layout) == [
        "start:mongo", "start:prefect", "start:api", "stop:prefect", "stop:mongo",
    ]  # fmt: skip


def test_a_failed_task_rolls_back(layout: InstanceLayout, child: Path) -> None:
    steps = [
        _service(child, layout, "mongo"),
        _task("migrate", "raise SystemExit(4)"),
        _service(child, layout, "api"),
    ]
    supervisor = _supervisor(layout, steps)
    with pytest.raises(StartupError, match="migrate failed with status 4"):
        supervisor.start()
    assert _events(layout) == ["start:mongo", "stop:mongo"]


def test_readiness_timeout_rolls_back(layout: InstanceLayout, child: Path) -> None:
    never = ServiceSpec(
        name="slow",
        argv=[sys.executable, "-c", "import time; time.sleep(30)"],
        env=dict(os.environ),
        log_name="slow.log",
        ready=lambda: False,
        ready_timeout=0.5,
    )
    supervisor = _supervisor(layout, [_service(child, layout, "mongo"), never])
    with pytest.raises(StartupError, match="slow was not ready within"):
        supervisor.start()
    assert supervisor.running == []
    assert _events(layout)[-1] == "stop:mongo"


def test_a_failing_after_ready_hook_rolls_back(layout: InstanceLayout, child: Path) -> None:
    def boom() -> None:
        msg = "auth bootstrap failed"
        raise RuntimeError(msg)

    supervisor = _supervisor(layout, [_service(child, layout, "mongo", after_ready=boom)])
    with pytest.raises(RuntimeError, match="auth bootstrap failed"):
        supervisor.start()
    assert _events(layout) == ["start:mongo", "stop:mongo"]


def test_a_missing_executable_is_a_startup_error(layout: InstanceLayout) -> None:
    spec = ServiceSpec(
        name="ghost",
        argv=[str(layout.home / "missing-binary")],
        env=dict(os.environ),
        log_name="ghost.log",
        ready=lambda: True,
    )
    with pytest.raises(StartupError, match="could not run"):
        _supervisor(layout, [spec]).start()


def test_a_stop_request_during_startup_aborts_and_rolls_back(
    layout: InstanceLayout, child: Path
) -> None:
    event = threading.Event()
    slow = ServiceSpec(
        name="slow",
        argv=[sys.executable, "-c", "import time; time.sleep(30)"],
        env=dict(os.environ),
        log_name="slow.log",
        ready=lambda: False,
        ready_timeout=30.0,
    )
    supervisor = _supervisor(layout, [_service(child, layout, "mongo"), slow], event)
    threading.Timer(0.5, event.set).start()
    with pytest.raises(StartupAborted):
        supervisor.start()
    assert supervisor.running == []
    assert "stop:mongo" in _events(layout)


def test_a_stubborn_child_is_killed_after_the_timeout(layout: InstanceLayout, child: Path) -> None:
    spec = _service(child, layout, "stubborn", "stubborn", stop_timeout=0.5)
    supervisor = _supervisor(layout, [spec])
    supervisor.start()
    pid = supervisor.records()[0].pid
    supervisor.shutdown()
    assert not sv.pid_alive(pid) or sv.process_started(pid) is None
    reporter = supervisor.reporter
    assert isinstance(reporter, Recorder)
    assert ("warn", "stubborn did not stop in time and was killed") in reporter.lines


def test_wait_reports_an_exited_service_and_a_stop_request(
    layout: InstanceLayout, child: Path
) -> None:
    event = threading.Event()
    supervisor = _supervisor(layout, [_service(child, layout, "api")], event)
    supervisor.start()
    os.kill(supervisor.records()[0].pid, signal.SIGKILL)
    assert supervisor.wait() == "api"
    supervisor.shutdown()

    supervisor = _supervisor(layout, [_service(child, layout, "api2")], event)
    supervisor.start()
    event.set()
    assert supervisor.wait() is None
    supervisor.shutdown()


def test_children_run_in_their_own_session(layout: InstanceLayout, child: Path) -> None:
    supervisor = _supervisor(layout, [_service(child, layout, "api")])
    supervisor.start()
    try:
        pid = supervisor.records()[0].pid
        assert os.getpgid(pid) == pid
        assert os.getpgid(pid) != os.getpgid(0)
    finally:
        supervisor.shutdown()


def _listening_socket() -> tuple[socket.socket, int]:
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    return listener, int(listener.getsockname()[1])


def test_port_conflicts_are_detected() -> None:
    listener, port = _listening_socket()
    with listener:
        assert sv.port_in_use(port)
        with pytest.raises(StartupError, match=f"port {port} for MongoDB is already in use"):
            sv.check_ports({"MongoDB": port})
    free = sv.free_port()
    with pytest.raises(StartupError, match="cannot both use port"):
        sv.check_ports({"API": free, "Prefect": free})
    with pytest.raises(StartupError, match="not between 1 and 65535"):
        sv.check_ports({"API": 70000})


def test_concurrent_startups_on_one_home_are_rejected(layout: InstanceLayout) -> None:
    assert not sv.lock_is_held(layout)
    with sv.instance_lock(layout):
        with (
            pytest.raises(sv.InstanceLockedError, match="already running"),
            sv.instance_lock(layout),
        ):
            pass
        holder = subprocess.run(  # noqa: S603 - this interpreter, fixed code
            [
                sys.executable,
                "-c",
                "import sys; from qdash.runtime import supervisor as s;"
                "print(s.lock_is_held(s.InstanceLayout(__import__('pathlib').Path(sys.argv[1]))))",
                str(layout.home),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        assert holder.stdout.strip() == "True"
    assert not sv.lock_is_held(layout)


def test_state_round_trip_and_unreadable_state(layout: InstanceLayout) -> None:
    state = InstanceState(
        mode="local persistent",
        home=str(layout.home),
        ephemeral=False,
        started_at=1.0,
        supervisor=ProcessRecord("Supervisor", 10, "Mon Jan  1 00:00:00 2026"),
        services=[ProcessRecord("MongoDB", 11, "x", "127.0.0.1:27018", "/logs/mongod.log")],
        ports={"mongo": 27018},
        paths={"Home": str(layout.home)},
        ui=True,
    )
    sv.write_state(layout.state_file, state)
    assert sv.read_state(layout.state_file) == state
    layout.state_file.write_text("{broken")
    assert sv.read_state(layout.state_file) is None
    assert sv.read_state(layout.home / "missing.json") is None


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


def _wait_started(pid: int) -> str:
    for _ in range(50):
        started = sv.process_started(pid)
        if started is not None:
            return started
        time.sleep(0.05)
    pytest.fail("ps did not report the process")


def test_ownership_requires_the_recorded_start_time(sleeper: subprocess.Popen[bytes]) -> None:
    started = _wait_started(sleeper.pid)
    assert sv.owns(ProcessRecord("x", sleeper.pid, started))
    assert not sv.owns(ProcessRecord("x", sleeper.pid, "Thu Jan  1 00:00:00 1970"))
    assert not sv.owns(ProcessRecord("x", sleeper.pid, None))
    assert not sv.owns(ProcessRecord("x", 0, started))


def test_stop_never_signals_a_reused_pid(
    layout: InstanceLayout, sleeper: subprocess.Popen[bytes]
) -> None:
    """A PID whose start time no longer matches belongs to someone else."""
    _wait_started(sleeper.pid)
    state = InstanceState(
        mode="local persistent",
        home=str(layout.home),
        ephemeral=False,
        started_at=1.0,
        supervisor=ProcessRecord("Supervisor", 999_999_9, "gone"),
        services=[ProcessRecord("API", sleeper.pid, "Thu Jan  1 00:00:00 1970")],
    )
    sv.write_state(layout.state_file, state)
    reporter = Recorder()
    assert sv.stop_instance(layout, reporter, timeout=2.0)
    time.sleep(0.2)
    assert sleeper.poll() is None, "an unrelated process must survive"
    assert any("left untouched" in message for kind, message in reporter.lines if kind == "warn")
    assert not layout.state_file.exists()


def test_stop_cleans_up_children_of_a_dead_supervisor(
    layout: InstanceLayout, sleeper: subprocess.Popen[bytes]
) -> None:
    started = _wait_started(sleeper.pid)
    state = InstanceState(
        mode="local persistent",
        home=str(layout.home),
        ephemeral=False,
        started_at=1.0,
        supervisor=ProcessRecord("Supervisor", 999_999_9, "gone"),
        services=[ProcessRecord("API", sleeper.pid, started)],
    )
    sv.write_state(layout.state_file, state)
    assert sv.stop_instance(layout, Recorder(), timeout=2.0)
    assert sleeper.wait(timeout=10) is not None


def test_stop_asks_a_live_supervisor_to_shut_down(
    layout: InstanceLayout, sleeper: subprocess.Popen[bytes]
) -> None:
    started = _wait_started(sleeper.pid)
    state = InstanceState(
        mode="local persistent",
        home=str(layout.home),
        ephemeral=False,
        started_at=1.0,
        supervisor=ProcessRecord("Supervisor", sleeper.pid, started),
    )
    sv.write_state(layout.state_file, state)
    assert sv.stop_instance(layout, Recorder(), timeout=10.0)
    assert sleeper.wait(timeout=10) == -signal.SIGTERM


def test_stop_without_state_reports_nothing_running(layout: InstanceLayout) -> None:
    assert sv.stop_instance(layout, Recorder()) is False


def test_service_states(layout: InstanceLayout, sleeper: subprocess.Popen[bytes]) -> None:
    started = _wait_started(sleeper.pid)
    state = InstanceState(
        mode="m",
        home=str(layout.home),
        ephemeral=False,
        started_at=1.0,
        supervisor=ProcessRecord("Supervisor", sleeper.pid, started),
        services=[
            ProcessRecord("reused", sleeper.pid, "other"),
            ProcessRecord("gone", 999_999_9, "x"),
        ],
    )
    assert sv.service_states(state) == {
        "Supervisor": "running",
        "reused": "unknown",
        "gone": "stopped",
    }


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


def _wait_dead(pid: int, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not sv.pid_alive(pid):
            return True
        time.sleep(0.05)
    return False


@pytest.mark.parametrize("leader_exits_first", [False, True])
def test_shutdown_kills_descendants_that_survive_sigterm(
    layout: InstanceLayout, tmp_path: Path, leader_exits_first: bool
) -> None:
    leader = tmp_path / "leader.py"
    leader.write_text(LEADER, encoding="utf-8")
    pid_file, trigger = tmp_path / "grandchild.pid", tmp_path / "trigger"
    spec = ServiceSpec(
        name="api",
        argv=[sys.executable, str(leader), str(pid_file), str(trigger), IGNORE_TERM],
        env=dict(os.environ),
        log_name="api.log",
        ready=pid_file.exists,
        ready_timeout=10.0,
        stop_timeout=0.5,
    )
    supervisor = _supervisor(layout, [spec])
    supervisor.start()
    grandchild = int(pid_file.read_text())
    try:
        if leader_exits_first:
            trigger.touch()
            assert supervisor.running[0].popen.wait(timeout=10) == 0
            assert sv.group_alive(supervisor.records()[0].pid)
        supervisor.shutdown()
        assert _wait_dead(grandchild), "the SIGTERM-ignoring grandchild must be killed"
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.kill(grandchild, signal.SIGKILL)
    reporter = supervisor.reporter
    assert isinstance(reporter, Recorder)
    assert ("warn", "api did not stop in time and was killed") in reporter.lines


def test_stop_cleans_up_a_group_whose_leader_is_gone(
    layout: InstanceLayout, tmp_path: Path
) -> None:
    leader = tmp_path / "leader.py"
    leader.write_text(LEADER, encoding="utf-8")
    pid_file, trigger = tmp_path / "grandchild.pid", tmp_path / "trigger"
    process = subprocess.Popen(  # noqa: S603 - this interpreter, fixed code
        [sys.executable, str(leader), str(pid_file), str(trigger), IGNORE_TERM],
        start_new_session=True,
    )
    for _ in range(200):
        if pid_file.exists():
            break
        time.sleep(0.05)
    grandchild = int(pid_file.read_text())
    try:
        trigger.touch()
        process.wait(timeout=10)
        record = ProcessRecord("API", process.pid, "long gone")
        sv.stop_records([record], Recorder(), timeout=0.5)
        assert _wait_dead(grandchild)
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.kill(grandchild, signal.SIGKILL)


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


def test_identity_is_checked_again_before_sigkill(
    term_ignorer: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A PID recycled during the graceful wait is never killed."""
    real = _wait_started(term_ignorer)
    answers = iter([real])
    calls: list[int] = []

    def started(pid: int) -> str | None:
        calls.append(pid)
        return next(answers, "Thu Jan  1 00:00:00 1970")

    monkeypatch.setattr(sv, "process_started", started)
    reporter = Recorder()
    sv.stop_records([ProcessRecord("API", term_ignorer, real)], reporter, timeout=0.5)
    assert len(calls) >= 2, "the start time is read before SIGTERM and again before SIGKILL"
    time.sleep(0.2)
    assert sv.pid_alive(term_ignorer), "a mismatched start time aborts the escalation"
    assert any("changed identity" in message for kind, message in reporter.lines if kind == "warn")


def test_sigkill_follows_when_the_identity_still_matches(term_ignorer: int) -> None:
    real = _wait_started(term_ignorer)
    reporter = Recorder()
    sv.stop_records([ProcessRecord("API", term_ignorer, real)], reporter, timeout=0.5)
    assert _wait_dead(term_ignorer)
    assert ("warn", "API did not stop in time and was killed") in reporter.lines


def _dead_instance(layout: InstanceLayout, instance_id: str) -> InstanceState:
    return InstanceState(
        mode="local persistent",
        home=str(layout.home),
        ephemeral=False,
        started_at=1.0,
        supervisor=ProcessRecord("Supervisor", 999_999_9, "gone"),
        instance_id=instance_id,
    )


def test_stop_preserves_the_state_of_a_replacement_instance(layout: InstanceLayout) -> None:
    sv.write_state(layout.state_file, _dead_instance(layout, "old"))
    replacement = _dead_instance(layout, "new")

    def replacement_starts() -> None:
        sv.write_state(layout.state_file, replacement)

    assert sv.stop_instance(layout, Recorder(), on_supervisor_exit=replacement_starts)
    assert sv.read_state(layout.state_file) == replacement


def test_stop_leaves_the_state_alone_while_another_supervisor_holds_the_lock(
    layout: InstanceLayout,
) -> None:
    sv.write_state(layout.state_file, _dead_instance(layout, "old"))
    with sv.instance_lock(layout):
        assert sv.stop_instance(layout, Recorder())
        assert layout.state_file.exists()
    assert sv.remove_state_if_current(layout, "old")
    assert not layout.state_file.exists()
