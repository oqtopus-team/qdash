"""The setup lease, the session lifecycle, timeouts, and cleanup on failure or cancellation."""

from __future__ import annotations

import os
import threading
import time

import numpy as np
import pytest
from fake_laboneq import request
from typing_extensions import override

from qdash.plugin_sdk import ResourceBusyError, ResourceLease
from qdash_laboneq.backend import (
    AcquisitionResult,
    ExperimentRequest,
    ExperimentTimeoutError,
    LabOneQSession,
    SessionClosedError,
    SetupBusyError,
    SetupLease,
)
from qdash_laboneq.backend.session import call_with_timeout, lock_file_path


class RecordingRunner:
    def __init__(self, *, run_seconds: float = 0.0, error: BaseException | None = None) -> None:
        self.run_seconds = run_seconds
        self.error = error
        self.closed = 0
        self.aborted = 0
        self.runs: list[ExperimentRequest] = []

    def run(self, request: ExperimentRequest) -> AcquisitionResult:
        if self.run_seconds:
            time.sleep(self.run_seconds)
        if self.error is not None:
            raise self.error
        self.runs.append(request)
        return AcquisitionResult(request=request, data=np.zeros(request.points), origin="hardware")

    def version(self) -> str:
        return "recording"

    def abort(self) -> None:
        self.aborted += 1

    def close(self) -> None:
        self.closed += 1


def session(runner: RecordingRunner, *, scope: str = "execution", key: str = "s", **kwargs):
    return LabOneQSession(
        setup_key=key,
        runner_factory=lambda: runner,
        lease_factory=lambda: SetupLease(key, timeout_s=0.2, poll_interval_s=0.01),
        lock_scope=scope,  # ty: ignore[invalid-argument-type]
        connect_timeout_s=kwargs.get("connect_timeout_s", 5.0),
        run_timeout_s=kwargs.get("run_timeout_s", 5.0),
    )


def test_requests_and_results_are_frozen_and_checked() -> None:
    req = request("amplitude_rabi")
    assert req.name == "laboneq.amplitude_rabi"
    assert not req.sweep.flags.writeable
    with pytest.raises(ValueError, match="Unknown LabOne Q experiment"):
        request("amplitude_rabi").__class__(experiment="rabi", qubit="q0", sweep=[0, 1])
    with pytest.raises(ValueError, match="finite one-dimensional"):
        request("amplitude_rabi", sweep=[0.0, np.nan])
    with pytest.raises(ValueError, match="shape"):
        AcquisitionResult(request=req, data=np.zeros(3), origin="hardware")
    with pytest.raises(ValueError, match="calibration traces"):
        AcquisitionResult(
            request=req, data=np.zeros(req.points), origin="hardware", cal_traces={"x": 0j}
        )
    result = AcquisitionResult(request=req, data=np.zeros(req.points), origin="emulation_replay")
    assert not result.is_measured


def test_execution_scope_claims_the_setup_per_run_only() -> None:
    runner = RecordingRunner()
    with session(runner) as live:
        assert live.is_open
        live.run(request())
        # Between runs, someone else can claim the setup.
        with SetupLease("s", timeout_s=0.1, poll_interval_s=0.01):
            pass
    assert runner.closed == 1
    with pytest.raises(SessionClosedError):
        live.run(request())


def test_session_scope_holds_the_setup_from_open_to_close() -> None:
    runner = RecordingRunner()
    live = session(runner, scope="session")
    live.open()
    with (
        pytest.raises(SetupBusyError, match="another QDash task"),
        SetupLease("s", timeout_s=0.05, poll_interval_s=0.01),
    ):
        pass
    live.close()
    with SetupLease("s", timeout_s=0.05, poll_interval_s=0.01):
        pass


def wait_for(condition, timeout_s: float = 2.0) -> None:
    deadline = time.monotonic() + timeout_s
    while not condition():
        assert time.monotonic() < deadline, "the condition never held"
        time.sleep(0.005)


def claimable(key: str) -> bool:
    try:
        with SetupLease(key, timeout_s=0.001, poll_interval_s=0.001):
            return True
    except SetupBusyError:
        return False


@pytest.mark.parametrize("scope", ["execution", "session"])
def test_a_run_that_times_out_returns_at_once_and_hands_the_lease_to_the_run(scope: str) -> None:
    runner = RecordingRunner(run_seconds=0.25)
    live = session(runner, scope=scope, key=f"timeout-{scope}", run_timeout_s=0.02)
    live.open()
    start = time.monotonic()
    with pytest.raises(ExperimentTimeoutError, match="did not finish within"):
        live.run(request())
    assert time.monotonic() - start < 0.15
    assert not live.is_open
    # The vendor call is still running: nobody else may claim the setup yet.
    assert not claimable(f"timeout-{scope}")
    assert runner.closed == 0
    wait_for(lambda: claimable(f"timeout-{scope}"))
    # The lease came free only after the abandoned run returned and its runner was closed.
    assert runner.closed == 1
    assert runner.aborted == 1
    assert runner.runs and len(runner.runs) == 1


def test_a_failed_run_closes_the_session_and_releases_the_lease() -> None:
    runner = RecordingRunner(error=RuntimeError("instrument fault"))
    live = session(runner, scope="session")
    live.open()
    with pytest.raises(RuntimeError, match="instrument fault"):
        live.run(request())
    assert not live.is_open
    # The runner is closed on a helper thread, which releases the lease when it is done.
    wait_for(lambda: claimable("s"))
    assert runner.closed == 1
    with SetupLease("s", timeout_s=0.05, poll_interval_s=0.01):
        pass


def test_an_interrupted_wait_aborts_the_work(monkeypatch: pytest.MonkeyPatch) -> None:
    class Interrupt(BaseException):
        pass

    aborted = threading.Event()
    original_wait = threading.Event.wait

    def interrupted_wait(self: threading.Event, timeout: float | None = None) -> bool:
        if timeout == 30:
            raise Interrupt
        return original_wait(self, timeout)

    late = threading.Event()
    monkeypatch.setattr(threading.Event, "wait", interrupted_wait)
    with pytest.raises(Interrupt):
        call_with_timeout(
            lambda: time.sleep(0.1),
            30,
            what="run",
            on_timeout=aborted.set,
            on_late=lambda _: late.set(),
        )
    monkeypatch.undo()
    assert aborted.is_set()
    # The interrupted call was abandoned, so its cleanup runs once it returns.
    assert late.wait(2)


@pytest.mark.parametrize("scope", ["execution", "session"])
def test_a_connect_that_times_out_keeps_the_lease_until_the_late_runner_is_closed(
    scope: str,
) -> None:
    runner = RecordingRunner()
    key = f"slow-{scope}"
    connected = threading.Event()

    def slow_factory() -> RecordingRunner:
        time.sleep(0.2)
        connected.set()
        return runner

    live = LabOneQSession(
        setup_key=key,
        runner_factory=slow_factory,
        lease_factory=lambda: SetupLease(key, timeout_s=0.2, poll_interval_s=0.01),
        lock_scope=scope,  # ty: ignore[invalid-argument-type]
        connect_timeout_s=0.02,
        run_timeout_s=1.0,
    )
    with pytest.raises(ExperimentTimeoutError, match="connect"):
        live.open()
    assert not live.is_open
    # The abandoned connect still owns the setup.
    assert not claimable(key)
    wait_for(connected.is_set)
    wait_for(lambda: claimable(key))
    assert runner.closed == 1


def test_execution_scope_connects_and_disconnects_only_under_the_lease() -> None:
    runner = RecordingRunner()
    live = session(runner, key="foreign")
    with SetupLease("foreign", timeout_s=0.1, poll_interval_s=0.01):
        with pytest.raises(SetupBusyError):
            live.open()
        assert not live.is_open
    live.open()
    with SetupLease("foreign", timeout_s=0.1, poll_interval_s=0.01):
        # Another owner is using the setup: close must not disconnect under it.
        with pytest.raises(SetupBusyError):
            live.close()
        assert runner.closed == 0
        assert live.is_open
    live.close()
    assert runner.closed == 1
    assert not live.is_open


def test_a_lease_takes_every_key_or_none() -> None:
    lease = SetupLease(["k-c", "k-a", "k-b"], timeout_s=0.05, poll_interval_s=0.01)
    assert lease.keys == ("k-a", "k-b", "k-c")
    with SetupLease("k-b", timeout_s=0.1, poll_interval_s=0.01):
        with pytest.raises(SetupBusyError, match="k-b"):
            lease.acquire()
        assert not lease.held
        # The key taken before the busy one was released again.
        assert claimable("k-a")
    with lease:
        for key in ("k-a", "k-b", "k-c"):
            assert not claimable(key)
    for key in ("k-a", "k-b", "k-c"):
        assert claimable(key)
    # Two leases that share one key exclude each other.
    with (
        SetupLease(["k-x", "k-shared"], timeout_s=0.1, poll_interval_s=0.01),
        pytest.raises(SetupBusyError),
        SetupLease(["k-shared", "k-y"], timeout_s=0.05, poll_interval_s=0.01),
    ):
        pass


def test_a_lease_can_be_released_from_another_thread(tmp_path) -> None:
    lease = SetupLease(["t-a", "t-b"], timeout_s=0.1, poll_interval_s=0.01, lock_dir=tmp_path)
    lease.acquire()
    releaser = threading.Thread(target=lease.release)
    releaser.start()
    releaser.join()
    assert claimable("t-a")
    assert claimable("t-b")


def test_the_lock_file_serializes_processes_and_names_the_holder(tmp_path) -> None:
    multi = SetupLease(["a/1", "b/2"], timeout_s=1, poll_interval_s=0.01, lock_dir=tmp_path)
    assert multi.lock_paths == (lock_file_path(tmp_path, "a/1"), lock_file_path(tmp_path, "b/2"))
    assert [path.name.rsplit("-", 1)[0] for path in multi.lock_paths] == [
        "qdash-laboneq-a_1",
        "qdash-laboneq-b_2",
    ]
    holder = SetupLease("ds:8004/lab", timeout_s=1, poll_interval_s=0.01, lock_dir=tmp_path)
    holder.acquire()
    path = lock_file_path(tmp_path, "ds:8004/lab")
    assert path.name.startswith("qdash-laboneq-ds_8004_lab-")
    assert '"key": "ds:8004/lab"' in path.read_text()
    holder.release()
    assert path.read_text() == ""
    lease = SetupLease("again", timeout_s=1, poll_interval_s=0.01)
    lease.acquire()
    try:
        with pytest.raises(RuntimeError, match="already held"):
            lease.acquire()
    finally:
        lease.release()


def test_concurrent_runs_on_one_session_never_overlap() -> None:
    active = 0
    peak = 0
    lock = threading.Lock()

    class Counting(RecordingRunner):
        @override
        def run(self, request: ExperimentRequest) -> AcquisitionResult:
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            time.sleep(0.02)
            with lock:
                active -= 1
            return super().run(request)

    runner = Counting()
    live = session(runner, key="concurrent")
    live.open()
    threads = [threading.Thread(target=live.run, args=(request(),)) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    live.close()
    assert peak == 1
    assert len(runner.runs) == 4


class BlockingAbort(RecordingRunner):
    """A runner whose abort() blocks until the test lets it go, as a wedged disconnect would."""

    def __init__(self, *, run_seconds: float) -> None:
        super().__init__(run_seconds=run_seconds)
        self.abort_entered = threading.Event()
        self.abort_release = threading.Event()
        self.abort_finished = threading.Event()
        self.closed_after_abort: bool | None = None

    @override
    def abort(self) -> None:
        self.abort_entered.set()
        self.abort_release.wait(5)
        super().abort()
        self.abort_finished.set()

    @override
    def close(self) -> None:
        self.closed_after_abort = self.abort_finished.is_set()
        super().close()


@pytest.mark.parametrize("scope", ["execution", "session"])
def test_the_lease_waits_for_the_abort_of_a_timed_out_run(scope: str) -> None:
    runner = BlockingAbort(run_seconds=0.05)
    key = f"abort-{scope}"
    live = session(runner, scope=scope, key=key, run_timeout_s=0.01)
    live.open()
    start = time.monotonic()
    with pytest.raises(ExperimentTimeoutError):
        live.run(request())
    assert time.monotonic() - start < 0.15
    assert runner.abort_entered.wait(2)
    # The abandoned run returns while abort() is still blocked in its disconnect.
    wait_for(lambda: len(runner.runs) == 1)
    time.sleep(0.05)
    assert not claimable(key)
    assert runner.closed == 0
    runner.abort_release.set()
    wait_for(lambda: claimable(key))
    assert runner.aborted == 1
    assert runner.closed == 1
    assert runner.closed_after_abort is True


@pytest.mark.parametrize("step", ["open", "run"])
def test_an_interrupt_as_the_call_finishes_still_cleans_up(
    monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    class Interrupt(BaseException):
        pass

    runner = RecordingRunner()
    key = f"interrupt-{step}"
    live = LabOneQSession(
        setup_key=key,
        runner_factory=lambda: runner,
        lease_factory=lambda: SetupLease(key, timeout_s=0.2, poll_interval_s=0.01),
        lock_scope="execution",
        connect_timeout_s=30 if step == "open" else 5,
        run_timeout_s=30 if step == "run" else 5,
    )
    if step == "run":
        live.open()
    original_wait = threading.Event.wait

    def wait_then_interrupt(self: threading.Event, timeout: float | None = None) -> bool:
        if timeout == 30:
            # The call has finished, so done is set, when the interrupt arrives.
            assert original_wait(self, 5)
            raise Interrupt
        return original_wait(self, timeout)

    call = live.open if step == "open" else lambda: live.run(request())
    monkeypatch.setattr(threading.Event, "wait", wait_then_interrupt)
    with pytest.raises(Interrupt):
        call()
    monkeypatch.undo()
    assert not live.is_open
    # The cleanup runs on a helper thread and releases the lease only after the close.
    wait_for(lambda: claimable(key))
    assert runner.closed == 1
    if step == "run":
        assert len(runner.runs) == 1


def test_an_interrupt_as_the_call_finishes_hands_the_value_to_on_late(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Interrupt(BaseException):
        pass

    late: list[object] = []
    stopped: list[bool] = []
    original_wait = threading.Event.wait

    def wait_then_interrupt(self: threading.Event, timeout: float | None = None) -> bool:
        if timeout == 30:
            assert original_wait(self, 5)
            raise Interrupt
        return original_wait(self, timeout)

    monkeypatch.setattr(threading.Event, "wait", wait_then_interrupt)
    abandoned = threading.Event()
    with pytest.raises(Interrupt):
        call_with_timeout(
            lambda: "runner",
            30,
            what="connect",
            on_timeout=lambda: stopped.append(True),
            on_late=late.append,
            abandoned=abandoned,
        )
    monkeypatch.undo()
    wait_for(lambda: late == ["runner"])
    assert abandoned.is_set()
    # Nothing was left running, so there was nothing to stop.
    assert stopped == []


class BlockingClose(RecordingRunner):
    """A runner whose close() blocks until the test lets it go, as a wedged disconnect would."""

    def __init__(self, *, error: BaseException) -> None:
        super().__init__(error=error)
        self.close_entered = threading.Event()
        self.close_release = threading.Event()

    @override
    def close(self) -> None:
        self.close_entered.set()
        self.close_release.wait(5)
        super().close()


@pytest.mark.parametrize("scope", ["execution", "session"])
def test_a_failed_run_returns_at_once_while_a_helper_closes_the_runner(scope: str) -> None:
    runner = BlockingClose(error=RuntimeError("instrument fault"))
    key = f"failed-{scope}"
    live = session(runner, scope=scope, key=key)
    live.open()
    start = time.monotonic()
    with pytest.raises(RuntimeError, match="instrument fault"):
        live.run(request())
    assert time.monotonic() - start < 0.15
    assert not live.is_open
    assert runner.close_entered.wait(2)
    # The disconnect is still blocked: the helper thread keeps the setup until it is done.
    assert not claimable(key)
    runner.close_release.set()
    wait_for(lambda: claimable(key))
    assert runner.closed == 1


def test_a_lock_file_that_is_a_symbolic_link_is_refused(tmp_path) -> None:
    victim = tmp_path / "victim.txt"
    victim.write_text("precious")
    lease = SetupLease("linked", timeout_s=0.05, poll_interval_s=0.01, lock_dir=tmp_path)
    [path] = lease.lock_paths
    path.symlink_to(victim)
    with pytest.raises(OSError, match="symbolic link"):
        lease.acquire()
    assert not lease.held
    assert victim.read_text() == "precious"
    # The process lock taken before the file was refused is released again.
    assert claimable("linked")


def test_a_lock_file_that_is_not_a_regular_file_is_refused(tmp_path) -> None:
    lease = SetupLease("fifo", timeout_s=0.05, poll_interval_s=0.01, lock_dir=tmp_path)
    [path] = lease.lock_paths
    os.mkfifo(path)
    with pytest.raises(OSError, match="not a regular file"):
        lease.acquire()
    assert not lease.held


def test_a_hard_linked_lock_file_is_refused(tmp_path) -> None:
    victim = tmp_path / "victim.txt"
    victim.write_text("precious")
    lease = SetupLease("hard", timeout_s=0.05, poll_interval_s=0.01, lock_dir=tmp_path)
    [path] = lease.lock_paths
    os.link(victim, path)
    with pytest.raises(OSError, match="hard links"):
        lease.acquire()
    assert not lease.held
    assert victim.read_text() == "precious"
    assert claimable("hard")


def test_a_lock_file_held_elsewhere_is_a_setup_busy_error(tmp_path) -> None:
    import fcntl

    lease = SetupLease("ds/lab", timeout_s=0.05, poll_interval_s=0.01, lock_dir=tmp_path)
    assert isinstance(lease, ResourceLease)
    [path] = lease.lock_paths
    assert path == ResourceLease(
        "ds/lab", lock_dir=tmp_path, namespace="qdash-laboneq"
    ).lock_file_path("ds/lab")
    # Another process's flock: the file is locked but this process holds no in-process lock.
    with path.open("w") as other:
        fcntl.flock(other, fcntl.LOCK_EX)
        with pytest.raises(SetupBusyError, match=r"Setup ds/lab .* the lock file") as busy:
            lease.acquire()
    assert isinstance(busy.value, ResourceBusyError)
    assert busy.value.setup_key == "ds/lab"
    assert not lease.held
    assert claimable("ds/lab")


def test_a_busy_error_keeps_a_lock_path_and_key_that_look_like_its_message(tmp_path) -> None:
    import fcntl
    import json

    lock_dir = tmp_path / "locks; held by laboratory"
    key = "ds while waiting for lab"
    claim = SetupLease(key, timeout_s=0.05, poll_interval_s=0.01, lock_dir=lock_dir)
    [path] = claim.lock_paths
    path.parent.mkdir()
    # Another process's flock, with the holder record it wrote.
    with path.open("w") as other:
        other.write(json.dumps({"pid": 4242, "host": "elsewhere", "since": "noon"}))
        other.flush()
        fcntl.flock(other, fcntl.LOCK_EX)
        with pytest.raises(SetupBusyError) as busy:
            claim.acquire()
    assert busy.value.setup_key == key
    assert busy.value.holder == "pid 4242 on elsewhere since noon"
    assert str(busy.value).endswith(
        f"while waiting for the lock file {path}; held by pid 4242 on elsewhere since noon"
    )
