"""The process supervisor, with real child processes: order, rollback, signals, ownership."""

from __future__ import annotations

import contextlib
import os
import signal
import socket
import sys
import threading
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from qdash.runtime import processes as procs
from qdash.runtime import supervisor as sv
from qdash.runtime.supervisor import (
    ServiceSpec,
    StartupAborted,
    StartupError,
    Supervisor,
    TaskSpec,
)
from tests.qdash.runtime.conftest import IGNORE_TERM, LEADER, Recorder, wait_dead

if TYPE_CHECKING:
    from collections.abc import Sequence

    from qdash.runtime.instance import InstanceLayout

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
    assert changes[:5] == [
        ["mongo"],
        ["mongo", "prefect"],
        ["mongo", "prefect", "migrate"],
        ["mongo", "prefect"],
        ["mongo", "prefect", "api"],
    ], "the migration task is recorded while it runs and removed once it is reaped"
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


def test_ephemeral_task_failure_shows_only_recent_safe_output(layout: InstanceLayout) -> None:
    task = _task(
        "migrate",
        """
import os
print('omitted')
for n in range(20):
    print(n)
print(os.environ['QDASH_PASSWORD'])
print('error opening https://user:private@example.invalid')
print('Authorization: Bearer example')
print('migration failed')
raise SystemExit(4)
""",
    )
    task = replace(task, env={**task.env, "QDASH_PASSWORD": "hidden-value"})
    supervisor = Supervisor(layout, [task], Recorder(), threading.Event(), ephemeral=True)
    with pytest.raises(StartupError, match="migrate failed with status 4") as error:
        supervisor.start()
    message = str(error.value)
    assert "migration failed" in message
    assert message.count("<redacted>") == 3
    for omitted in ("omitted", "hidden-value", "private", "example"):
        assert omitted not in message


def test_startup_tail_handles_missing_and_oversized_logs(tmp_path: Path) -> None:
    path = tmp_path / "vite.log"
    assert sv._startup_tail(path, {}) == ""
    path.write_bytes(b"x" * 10000 + b"\n\x1b[31mUnexpected token\x1b[0m \xff\n")
    assert sv._startup_tail(path, {}) == "Unexpected token \ufffd"


@pytest.mark.parametrize("ephemeral", [False, True])
def test_readiness_timeout_rolls_back(layout: InstanceLayout, child: Path, ephemeral: bool) -> None:
    never = ServiceSpec(
        name="slow",
        argv=[sys.executable, "-c", "import time; print('waiting', flush=True); time.sleep(30)"],
        env=dict(os.environ),
        log_name="slow.log",
        ready=lambda: False,
        ready_timeout=0.5,
    )
    steps = [_service(child, layout, "mongo"), never]
    supervisor = Supervisor(layout, steps, Recorder(), threading.Event(), ephemeral=ephemeral)
    with pytest.raises(StartupError, match="slow was not ready within") as error:
        supervisor.start()
    assert ("waiting" in str(error.value)) is ephemeral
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
    assert not procs.pid_alive(pid) or procs.process_started(pid) is None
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


def test_dev_reload_replaces_only_the_worker_and_updates_state(
    layout: InstanceLayout, child: Path
) -> None:
    event = threading.Event()
    changes: list[list[int]] = []

    def record(records: list[procs.ProcessRecord]) -> None:
        changes.append([record.pid for record in records])
        if len(changes) == 4:
            event.set()

    steps = [
        _service(child, layout, "mongo"),
        _service(child, layout, "prefect"),
        _service(child, layout, "worker", reload_requested=lambda _notify: True),
    ]
    supervisor = Supervisor(layout, steps, Recorder(), event, on_change=record)
    supervisor.start()
    timeout = threading.Timer(10, event.set)
    timeout.start()
    try:
        assert supervisor.wait() is None
        assert len(changes) == 4
        before, after = changes[-2:]
        assert before[:2] == after[:2]
        assert before[2] != after[2]
        assert not procs.pid_alive(before[2])
        assert [record.pid for record in supervisor.records()] == after
        assert all(procs.pid_alive(pid) for pid in after)
    finally:
        timeout.cancel()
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
        assert procs.port_in_use(port)
        with pytest.raises(StartupError, match=f"port {port} for MongoDB is already in use"):
            sv.check_ports({"MongoDB": port})
    free = procs.free_port()
    with pytest.raises(StartupError, match="cannot both use port"):
        sv.check_ports({"API": free, "Prefect": free})
    with pytest.raises(StartupError, match="not between 1 and 65535"):
        sv.check_ports({"API": 70000})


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
            assert procs.group_alive(supervisor.records()[0].pid)
        supervisor.shutdown()
        assert wait_dead(grandchild), "the SIGTERM-ignoring grandchild must be killed"
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.kill(grandchild, signal.SIGKILL)
    reporter = supervisor.reporter
    assert isinstance(reporter, Recorder)
    assert ("warn", "api did not stop in time and was killed") in reporter.lines


class DiskFull:
    """An ``on_change`` that fails from its ``fail_from``-th call on, like a full disk."""

    def __init__(self, fail_from: int) -> None:
        self.calls = 0
        self.fail_from = fail_from

    def __call__(self, _records: list[procs.ProcessRecord]) -> None:
        self.calls += 1
        if self.calls >= self.fail_from:
            msg = f"No space left on device (call {self.calls})"
            raise OSError(28, msg)


def test_shutdown_stops_every_service_even_when_on_change_fails(
    layout: InstanceLayout, child: Path
) -> None:
    on_change = DiskFull(fail_from=4)  # the three starts succeed, every shutdown write fails
    supervisor = Supervisor(
        layout,
        [_service(child, layout, name) for name in ("mongo", "prefect", "api")],
        Recorder(),
        threading.Event(),
        on_change=on_change,
    )
    supervisor.start()
    runs = list(supervisor.running)
    with pytest.raises(OSError, match=r"call 4\)"):
        supervisor.shutdown()
    assert supervisor.running == []
    assert all(run.popen.poll() is not None for run in runs), "every service is stopped"
    assert all(run.log.closed for run in runs), "every log is closed"
    assert _events(layout)[-3:] == ["stop:api", "stop:prefect", "stop:mongo"]
    assert on_change.calls == 6


def test_rollback_completes_and_keeps_the_startup_error_when_on_change_fails(
    layout: InstanceLayout, child: Path
) -> None:
    on_change = DiskFull(fail_from=3)  # fails once the crashing service is being rolled back
    steps = [
        _service(child, layout, "mongo"),
        _service(child, layout, "api", "crash"),
    ]
    supervisor = Supervisor(layout, steps, Recorder(), threading.Event(), on_change=on_change)
    with pytest.raises(StartupError, match="api exited with status 3") as exc:
        supervisor.start()
    assert supervisor.running == []
    assert "stop:mongo" in _events(layout)
    assert any("rollback also failed" in note for note in exc.value.__notes__)


def test_children_run_in_the_run_directory_not_the_home(layout: InstanceLayout) -> None:
    """A child never starts next to <home>/.env, which dotenv-aware programs read by themselves."""
    (layout.home / ".env").write_text("QDASH_ENV_FILE_PROBE=from-home\n")
    recorded = layout.home / "cwd.txt"
    code = f"import os, pathlib; pathlib.Path({str(recorded)!r}).write_text(os.getcwd())"
    _supervisor(layout, [_task("probe", code)]).start()

    cwd = Path(recorded.read_text()).resolve()
    assert cwd == layout.run_dir.resolve()
    assert not (cwd / ".env").exists()


PREFECT_TIMEOUT_PROBE = (
    "from prefect.settings import get_current_settings\n"
    "print(get_current_settings().api.request_timeout)\n"
)


def test_prefect_children_never_read_the_home_env_file(layout: InstanceLayout) -> None:
    """With --no-env-file, a setting in <home>/.env must not reach Prefect behind QDash's back."""
    import subprocess

    (layout.home / ".env").write_text("PREFECT_API_REQUEST_TIMEOUT=invalid\n")
    env = {name: value for name, value in os.environ.items() if not name.startswith("PREFECT_")} | {
        "PREFECT_HOME": str(layout.home / "data" / "prefect")
    }
    argv = [sys.executable, "-c", PREFECT_TIMEOUT_PROBE]
    # The premise: Prefect reads .env from its working directory, so the home would break it.
    in_home = subprocess.run(  # noqa: S603 - this interpreter with fixed arguments
        argv, cwd=layout.home, env=env, capture_output=True, text=True, check=False
    )
    assert in_home.returncode != 0
    assert "request_timeout" in in_home.stderr

    _supervisor(layout, [TaskSpec("prefect", argv, env, "prefect.log")]).start()

    assert (layout.logs_dir / "prefect.log").read_text().strip().endswith("60.0")
