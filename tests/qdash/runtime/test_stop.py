"""Stopping a recorded instance: identity checks, survivors, the state file, and the lock."""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys
import time
from typing import TYPE_CHECKING, Any

import pytest

from qdash.runtime import instance as inst
from qdash.runtime import processes as procs
from qdash.runtime import supervisor as sv
from qdash.runtime.instance import InstanceLayout, InstanceState
from qdash.runtime.processes import ProcessRecord
from tests.qdash.runtime.conftest import IGNORE_TERM, LEADER, Recorder, wait_dead, wait_started

if TYPE_CHECKING:
    from pathlib import Path


def test_concurrent_startups_on_one_home_are_rejected(layout: InstanceLayout) -> None:
    assert not inst.lock_is_held(layout)
    with inst.instance_lock(layout):
        with (
            pytest.raises(inst.InstanceLockedError, match="already running"),
            inst.instance_lock(layout),
        ):
            pass
        holder = subprocess.run(  # noqa: S603 - this interpreter, fixed code
            [
                sys.executable,
                "-c",
                (
                    "import sys; from qdash.runtime import instance as s;"
                    "print(s.lock_is_held("
                    "s.InstanceLayout(__import__('pathlib').Path(sys.argv[1]))))"
                ),
                str(layout.home),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        assert holder.stdout.strip() == "True"
    assert not inst.lock_is_held(layout)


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
    inst.write_state(layout.state_file, state)
    assert inst.read_state(layout.state_file) == state
    layout.state_file.write_text("{broken")
    with pytest.raises(inst.StateReadError, match="is corrupt"):
        inst.read_state(layout.state_file)
    layout.state_file.write_text("[]")
    with pytest.raises(inst.StateReadError, match="is corrupt"):
        inst.read_state(layout.state_file)
    assert inst.read_state(layout.home / "missing.json") is None


def test_ownership_requires_the_recorded_start_time(sleeper: subprocess.Popen[bytes]) -> None:
    started = wait_started(sleeper.pid)
    assert procs.owns(ProcessRecord("x", sleeper.pid, started))
    assert not procs.owns(ProcessRecord("x", sleeper.pid, "Thu Jan  1 00:00:00 1970"))
    assert not procs.owns(ProcessRecord("x", sleeper.pid, None))
    assert not procs.owns(ProcessRecord("x", 0, started))


def test_stop_never_signals_a_reused_pid(
    layout: InstanceLayout, sleeper: subprocess.Popen[bytes]
) -> None:
    """A PID whose start time no longer matches belongs to someone else."""
    wait_started(sleeper.pid)
    state = InstanceState(
        mode="local persistent",
        home=str(layout.home),
        ephemeral=False,
        started_at=1.0,
        supervisor=ProcessRecord("Supervisor", 999_999_9, "gone"),
        services=[ProcessRecord("API", sleeper.pid, "Thu Jan  1 00:00:00 1970")],
    )
    inst.write_state(layout.state_file, state)
    reporter = Recorder()
    assert sv.stop_instance(layout, reporter, timeout=2.0)
    time.sleep(0.2)
    assert sleeper.poll() is None, "an unrelated process must survive"
    assert any("left untouched" in message for kind, message in reporter.lines if kind == "warn")
    assert not layout.state_file.exists()


def test_stop_cleans_up_children_of_a_dead_supervisor(
    layout: InstanceLayout, sleeper: subprocess.Popen[bytes]
) -> None:
    started = wait_started(sleeper.pid)
    state = InstanceState(
        mode="local persistent",
        home=str(layout.home),
        ephemeral=False,
        started_at=1.0,
        supervisor=ProcessRecord("Supervisor", 999_999_9, "gone"),
        services=[ProcessRecord("API", sleeper.pid, started)],
    )
    inst.write_state(layout.state_file, state)
    assert sv.stop_instance(layout, Recorder(), timeout=2.0)
    assert sleeper.wait(timeout=10) is not None


def test_stop_asks_a_live_supervisor_to_shut_down(
    layout: InstanceLayout, sleeper: subprocess.Popen[bytes]
) -> None:
    started = wait_started(sleeper.pid)
    state = InstanceState(
        mode="local persistent",
        home=str(layout.home),
        ephemeral=False,
        started_at=1.0,
        supervisor=ProcessRecord("Supervisor", sleeper.pid, started),
    )
    inst.write_state(layout.state_file, state)
    assert sv.stop_instance(layout, Recorder(), timeout=10.0)
    assert sleeper.wait(timeout=10) == -signal.SIGTERM


def test_stop_without_state_reports_nothing_running(layout: InstanceLayout) -> None:
    assert sv.stop_instance(layout, Recorder()) is False


def test_service_states(layout: InstanceLayout, sleeper: subprocess.Popen[bytes]) -> None:
    started = wait_started(sleeper.pid)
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
        assert wait_dead(grandchild)
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.kill(grandchild, signal.SIGKILL)


def test_identity_is_checked_again_before_sigkill(
    term_ignorer: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A PID recycled during the graceful wait is never killed."""
    real = wait_started(term_ignorer)
    answers = iter([real])
    calls: list[int] = []

    def started(pid: int) -> str | None:
        calls.append(pid)
        return next(answers, "Thu Jan  1 00:00:00 1970")

    monkeypatch.setattr(procs, "process_started", started)
    reporter = Recorder()
    sv.stop_records([ProcessRecord("API", term_ignorer, real)], reporter, timeout=0.5)
    assert len(calls) >= 2, "the start time is read before SIGTERM and again before SIGKILL"
    time.sleep(0.2)
    assert procs.pid_alive(term_ignorer), "a mismatched start time aborts the escalation"
    assert any("changed identity" in message for kind, message in reporter.lines if kind == "warn")


def test_sigkill_follows_when_the_identity_still_matches(term_ignorer: int) -> None:
    real = wait_started(term_ignorer)
    reporter = Recorder()
    sv.stop_records([ProcessRecord("API", term_ignorer, real)], reporter, timeout=0.5)
    assert wait_dead(term_ignorer)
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
    inst.write_state(layout.state_file, _dead_instance(layout, "old"))
    replacement = _dead_instance(layout, "new")

    def replacement_starts() -> None:
        inst.write_state(layout.state_file, replacement)

    assert sv.stop_instance(layout, Recorder(), on_supervisor_exit=replacement_starts)
    assert inst.read_state(layout.state_file) == replacement


def test_stop_leaves_the_state_alone_while_another_supervisor_holds_the_lock(
    layout: InstanceLayout,
) -> None:
    inst.write_state(layout.state_file, _dead_instance(layout, "old"))
    with inst.instance_lock(layout):
        with pytest.raises(inst.SupervisorError, match="still shutting down"):
            sv.stop_instance(layout, Recorder())
        assert layout.state_file.exists()
    assert inst.remove_state_if_current(layout, "old")
    assert not layout.state_file.exists()


def test_stop_does_not_bring_back_an_ephemeral_home_its_supervisor_deleted(
    layout: InstanceLayout,
) -> None:
    """The supervisor deletes an ephemeral home on exit, before `server stop` finishes."""
    inst.write_state(layout.state_file, _dead_instance(layout, "ephemeral"))

    def supervisor_deletes_the_home() -> None:
        assert inst.delete_home(layout.home)

    assert sv.stop_instance(layout, Recorder(), on_supervisor_exit=supervisor_deletes_the_home)
    assert not layout.home.exists(), "the stop recreated run/server.lock"
    assert not inst.remove_state_if_current(layout, "ephemeral")
    assert not inst.lock_is_held(layout)
    assert not layout.home.exists()


def test_deleting_a_home_retries_an_entry_recreated_meanwhile(
    layout: InstanceLayout, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[Path] = []
    real_rmtree = inst.shutil.rmtree

    def rmtree(path: Path, **kwargs: Any) -> None:
        calls.append(path)
        real_rmtree(path, **kwargs)
        if len(calls) == 1:
            layout.run_dir.mkdir(parents=True)
            layout.lock_file.touch()

    monkeypatch.setattr(inst.shutil, "rmtree", rmtree)
    assert inst.delete_home(layout.home, delay=0)
    assert len(calls) == 2
    assert not layout.home.exists()


def test_deleting_a_home_reports_one_that_keeps_coming_back(
    layout: InstanceLayout, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(inst.shutil, "rmtree", lambda _path, **_kwargs: None)
    assert not inst.delete_home(layout.home, attempts=3, delay=0)
    assert layout.home.exists()


def _instance(
    layout: InstanceLayout, supervisor: ProcessRecord, services: list[ProcessRecord]
) -> InstanceState:
    return InstanceState(
        mode="local persistent",
        home=str(layout.home),
        ephemeral=False,
        started_at=1.0,
        supervisor=supervisor,
        services=services,
        instance_id="this-run",
    )


GONE_SUPERVISOR = ProcessRecord("Supervisor", 999_999_9, "gone")


def _ignore_sigkill(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make SIGKILL ineffective, as for a process stuck in uninterruptible I/O."""
    real = procs.signal_group

    def signal_group(pid: int, signum: int) -> None:
        if signum != signal.SIGKILL:
            real(pid, signum)

    monkeypatch.setattr(procs, "signal_group", signal_group)
    monkeypatch.setattr(procs, "KILL_WAIT_SECONDS", 0.3)


def test_terminate_reports_a_group_that_outlives_sigkill(
    term_ignorer: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ignore_sigkill(monkeypatch)
    assert procs.terminate(term_ignorer, 0.3) == procs.STILL_ALIVE


def test_stop_keeps_the_state_of_a_survivor_and_fails(
    layout: InstanceLayout, term_ignorer: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ignore_sigkill(monkeypatch)
    record = ProcessRecord("API", term_ignorer, wait_started(term_ignorer))
    inst.write_state(layout.state_file, _instance(layout, GONE_SUPERVISOR, [record]))
    reporter = Recorder()
    with pytest.raises(inst.SupervisorError, match="could not be stopped or verified"):
        sv.stop_instance(layout, reporter, timeout=0.3, service_timeout=0.3)
    assert layout.state_file.exists(), "server.json is kept for another try"
    assert any("survived SIGKILL" in message for kind, message in reporter.lines if kind == "fail")


def test_supervisor_shutdown_keeps_a_survivor_recorded(
    layout: InstanceLayout, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    ready = tmp_path / "survivor.pid"
    spec = sv.ServiceSpec(
        name="api",
        argv=[sys.executable, "-c", IGNORE_TERM, str(ready)],
        env=dict(os.environ),
        log_name="api.log",
        ready=ready.exists,
        stop_timeout=0.3,
    )
    supervisor = sv.Supervisor(layout, [spec], Recorder(), threading.Event())
    supervisor.start()
    pid = supervisor.records()[0].pid
    _ignore_sigkill(monkeypatch)
    try:
        supervisor.shutdown()
        assert [record.pid for record in supervisor.survivors] == [pid]
        assert [record.pid for record in supervisor.records()] == [pid]
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(pid, signal.SIGKILL)


def test_an_unverifiable_process_is_left_alone_and_the_stop_fails(
    layout: InstanceLayout, sleeper: subprocess.Popen[bytes], monkeypatch: pytest.MonkeyPatch
) -> None:
    started = wait_started(sleeper.pid)
    inst.write_state(
        layout.state_file,
        _instance(layout, GONE_SUPERVISOR, [ProcessRecord("API", sleeper.pid, started)]),
    )
    monkeypatch.setattr(procs, "process_started", lambda _pid: None)
    reporter = Recorder()
    with pytest.raises(inst.SupervisorError, match="could not be stopped or verified"):
        sv.stop_instance(layout, reporter, timeout=1.0)
    time.sleep(0.2)
    assert sleeper.poll() is None, "an unverifiable process is never signalled"
    assert layout.state_file.exists()
    assert any("cannot be verified" in message for _kind, message in reporter.lines)


def test_children_are_reconciled_after_the_supervisor_exits(
    layout: InstanceLayout, sleeper: subprocess.Popen[bytes]
) -> None:
    """A supervisor killed mid-shutdown leaves its children; stop reconciles them."""
    import threading

    service = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True
    )
    threading.Thread(target=service.wait, daemon=True).start()
    try:
        supervisor = ProcessRecord("Supervisor", sleeper.pid, wait_started(sleeper.pid))
        api = ProcessRecord("API", service.pid, wait_started(service.pid))
        inst.write_state(layout.state_file, _instance(layout, supervisor, [api]))
        assert sv.stop_instance(layout, Recorder(), timeout=10.0)
        assert sleeper.wait(timeout=10) == -signal.SIGTERM
        assert service.wait(timeout=10) is not None, "the orphaned service is stopped too"
        assert not layout.state_file.exists()
    finally:
        if service.poll() is None:
            service.kill()


def test_a_supervisor_that_keeps_the_lock_fails_the_stop(
    layout: InstanceLayout, term_ignorer: int
) -> None:
    supervisor = ProcessRecord("Supervisor", term_ignorer, wait_started(term_ignorer))
    inst.write_state(layout.state_file, _instance(layout, supervisor, []))
    with (
        inst.instance_lock(layout),
        pytest.raises(inst.SupervisorError, match="still shutting down"),
    ):
        sv.stop_instance(layout, Recorder(), timeout=0.5)
    assert layout.state_file.exists()


def test_a_replaced_or_vanished_state_is_still_a_successful_stop(layout: InstanceLayout) -> None:
    inst.write_state(layout.state_file, _instance(layout, GONE_SUPERVISOR, []))

    def vanish() -> None:
        layout.state_file.unlink()

    with inst.instance_lock(layout):
        assert sv.stop_instance(layout, Recorder(), on_supervisor_exit=vanish)


@pytest.mark.parametrize("held", [False, True])
def test_a_corrupt_state_file_is_reported_not_ignored(layout: InstanceLayout, held: bool) -> None:
    layout.state_file.write_text("{broken")
    with contextlib.ExitStack() as stack:
        if held:
            stack.enter_context(inst.instance_lock(layout))
        with pytest.raises(inst.SupervisorError, match="is corrupt") as exc:
            sv.stop_instance(layout, Recorder())
    assert ("holds" in str(exc.value)) is held
    assert layout.state_file.exists()


def test_a_starting_instance_is_not_reported_as_absent(layout: InstanceLayout) -> None:
    with inst.instance_lock(layout), pytest.raises(inst.SupervisorError, match="is starting"):
        sv.stop_instance(layout, Recorder())


def test_a_wedged_migration_is_recorded_and_stopped_after_the_supervisor_dies(
    layout: InstanceLayout,
) -> None:
    """The active task is in server.json, so stop can clean it up without its supervisor."""
    import threading

    states: list[list[ProcessRecord]] = []
    task = sv.TaskSpec(
        name="Database migrations",
        argv=[sys.executable, "-c", "import time; time.sleep(60)"],
        env=dict(os.environ),
        log_name="migrations.log",
        timeout=60.0,
    )
    supervisor = sv.Supervisor(
        layout, [task], Recorder(), threading.Event(), on_change=states.append
    )
    errors: list[Exception] = []

    def run() -> None:
        try:
            supervisor.start()
        except Exception as exc:
            errors.append(exc)

    runner = threading.Thread(target=run)
    runner.start()
    for _ in range(200):
        if states and states[-1]:
            break
        time.sleep(0.05)
    (record,) = states[-1]
    assert record.name == "Database migrations"
    assert record.started is not None
    inst.write_state(layout.state_file, _instance(layout, GONE_SUPERVISOR, [record]))
    assert sv.stop_instance(layout, Recorder(), timeout=5.0)
    runner.join(timeout=30)
    assert not procs.pid_alive(record.pid)
    assert isinstance(errors[0], sv.StartupError)
    assert states[-1] == [], "the reaped task is removed from the records"


def test_identity_lost_before_sigkill_is_not_a_successful_stop(
    layout: InstanceLayout, term_ignorer: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``ps`` can no longer read the start time during escalation: never kill, never forget."""
    import functools
    import io

    from qdash.runtime.console import make_console
    from qdash.runtime.local import runner as local

    real = wait_started(term_ignorer)
    record = ProcessRecord("API", term_ignorer, real)
    # The first read (before SIGTERM) still works; the one before SIGKILL fails.
    answers = iter([real])
    monkeypatch.setattr(procs, "process_started", lambda _pid: next(answers, None))
    inst.write_state(layout.state_file, _instance(layout, GONE_SUPERVISOR, [record]))
    monkeypatch.setattr(
        local, "stop_instance", functools.partial(sv.stop_instance, service_timeout=0.3)
    )
    stream = io.StringIO()
    assert local.server_stop(layout.home, make_console(stream, colour=False)) == 1
    out = stream.getvalue()
    assert "can no longer be verified" in out
    assert "QDash stopped" not in out
    assert layout.state_file.exists(), "server.json is kept for another try"
    assert procs.pid_alive(term_ignorer), "an unverifiable process is never killed"


def test_terminate_returns_unverifiable_without_sigkill(
    term_ignorer: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = ProcessRecord("API", term_ignorer, wait_started(term_ignorer))
    monkeypatch.setattr(procs, "process_started", lambda _pid: None)
    outcome = procs.terminate(term_ignorer, 0.3, verify=lambda: procs.identity(record))
    assert outcome == procs.UNVERIFIABLE
    assert procs.pid_alive(term_ignorer)
