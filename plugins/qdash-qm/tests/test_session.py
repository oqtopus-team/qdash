"""Cluster leases and the session lifecycle: contention, timeouts, scopes, and threads."""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
import threading
import time
import uuid

import numpy as np
import pytest
from fake_runner import FakeCluster, FakeQMRunner, t1_request

from qdash.plugin_sdk import ResourceBusyError
from qdash_qm.backend.config import QMBackendOptions, QuamState
from qdash_qm.backend.session import (
    BuiltProgram,
    ClusterBusyError,
    ClusterLease,
    ClusterSession,
    ClusterSessionClosedError,
    QuaBatchRequest,
    lock_file_path,
)

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="flock is POSIX-only")

EXPERIMENT, _ = t1_request()
STATE = QuamState(document={"qubits": {"q0": {"xy": {}, "resonator": {}}}}, source="<test>")


def unique_key() -> str:
    return f"test-{uuid.uuid4().hex}/default"


def lease(key: str, timeout_s: float = 0.2, **kwargs) -> ClusterLease:
    return ClusterLease(key, timeout_s=timeout_s, poll_interval_s=0.01, **kwargs)


def test_a_lease_is_exclusive_and_reusable():
    key = unique_key()
    first = lease(key)
    with first:
        assert first.held
        with pytest.raises(ClusterBusyError, match="another QDash task in this process"):
            lease(key).acquire()
    assert not first.held
    with lease(key) as second:
        assert second.held


def test_a_lease_is_not_reentrant_and_release_is_idempotent():
    claim = lease(unique_key())
    claim.acquire()
    with pytest.raises(RuntimeError, match="already held"):
        claim.acquire()
    claim.release()
    claim.release()


def test_different_clusters_do_not_contend():
    with lease(unique_key()), lease(unique_key()) as other:
        assert other.held


def test_a_waiting_lease_is_granted_once_the_holder_releases():
    key = unique_key()
    holder = lease(key)
    holder.acquire()
    timer = threading.Timer(0.1, holder.release)
    timer.start()
    started = time.monotonic()
    with lease(key, timeout_s=5.0) as waiter:
        assert waiter.held
    assert time.monotonic() - started >= 0.09
    timer.join()


def test_a_lease_may_be_released_from_another_thread():
    key = unique_key()
    claim = lease(key)
    claim.acquire()
    worker = threading.Thread(target=claim.release)
    worker.start()
    worker.join()
    with lease(key) as again:
        assert again.held


def test_the_lock_file_records_the_holder_and_is_cleared_on_release(tmp_path):
    key = unique_key()
    with lease(key, lock_dir=tmp_path) as claim:
        assert claim.lock_path == lock_file_path(tmp_path, key)
        assert claim.lock_path is not None
        assert '"pid"' in claim.lock_path.read_text()
    assert claim.lock_path.read_text() == ""


def test_a_lock_file_that_is_a_symbolic_link_is_refused(tmp_path):
    key = unique_key()
    victim = tmp_path / "victim.txt"
    victim.write_text("precious")
    claim = lease(key, lock_dir=tmp_path)
    assert claim.lock_path is not None
    claim.lock_path.symlink_to(victim)
    with pytest.raises(OSError, match="symbolic link"):
        claim.acquire()
    assert not claim.held
    assert victim.read_text() == "precious"
    # The process lock taken before the file was refused is released again.
    with lease(key) as again:
        assert again.held


def test_a_lock_file_that_is_not_a_regular_file_is_refused(tmp_path):
    claim = lease(unique_key(), lock_dir=tmp_path)
    assert claim.lock_path is not None
    os.mkfifo(claim.lock_path)
    with pytest.raises(OSError, match="not a regular file"):
        claim.acquire()
    assert not claim.held


def test_lock_file_names_are_filesystem_safe(tmp_path):
    path = lock_file_path(tmp_path, "qm.lab:9510/c 1")
    assert path.parent == tmp_path
    assert path.name.startswith("qdash-qm-qm.lab_9510_c_1-")
    assert path.suffix == ".lock"
    # Keys that sanitize alike still get their own lock file.
    assert lock_file_path(tmp_path, "qm.lab:9510/c_1") != path


def _hold_lock_in_subprocess(lock_dir, key: str, ready, seconds: float) -> subprocess.Popen[bytes]:
    script = textwrap.dedent(
        f"""
        import sys, time
        from qdash_qm.backend.session import ClusterLease
        lease = ClusterLease({key!r}, timeout_s=5, poll_interval_s=0.01, lock_dir={str(lock_dir)!r})
        lease.acquire()
        open({str(ready)!r}, "w").close()
        time.sleep({seconds})
        lease.release()
        """
    )
    return subprocess.Popen([sys.executable, "-c", script], env={"PYTHONPATH": ":".join(sys.path)})


def _wait_for(path, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while not path.exists():
        if time.monotonic() > deadline:
            raise AssertionError(f"{path} never appeared")
        time.sleep(0.01)


def test_another_process_holding_the_lock_file_times_out_with_its_holder(tmp_path):
    key = unique_key()
    ready = tmp_path / "ready"
    holder = _hold_lock_in_subprocess(tmp_path / "locks", key, ready, seconds=3)
    try:
        _wait_for(ready)
        with pytest.raises(ClusterBusyError) as caught:
            lease(key, timeout_s=0.2, lock_dir=tmp_path / "locks").acquire()
        assert caught.value.holder is not None
        assert f"pid {holder.pid}" in caught.value.holder
        assert caught.value.waited_s >= 0.2
        assert isinstance(caught.value, ResourceBusyError)
        assert "the lock file" in str(caught.value)
    finally:
        holder.kill()
        holder.wait()


def test_the_lock_file_is_released_when_its_process_dies(tmp_path):
    key = unique_key()
    ready = tmp_path / "ready"
    holder = _hold_lock_in_subprocess(tmp_path, key, ready, seconds=60)
    _wait_for(ready)
    holder.kill()
    holder.wait()
    with lease(key, timeout_s=5.0, lock_dir=tmp_path) as claim:
        assert claim.held


def test_a_failed_lock_file_claim_releases_the_in_process_lock(tmp_path):
    key = unique_key()
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("")
    with pytest.raises(FileExistsError):
        lease(key, lock_dir=blocker).acquire()
    with lease(key) as claim:
        assert claim.held


def make_session(cluster: FakeCluster, key: str, scope: str = "execution", timeout_s: float = 0.2):
    options = QMBackendOptions(lock_scope="session" if scope == "session" else "execution")
    return ClusterSession(
        cluster_key=key,
        runner_factory=lambda: FakeQMRunner(cluster, options, STATE),
        lease_factory=lambda: lease(key, timeout_s=timeout_s),
        lock_scope=options.lock_scope,
    )


def test_session_lifecycle_and_context_manager():
    cluster = FakeCluster()
    session = make_session(cluster, unique_key())
    assert not session.is_open
    with pytest.raises(ClusterSessionClosedError):
        session.run(EXPERIMENT)
    with session:
        assert session.is_open
        session.open()  # idempotent
        assert cluster.opened == 1
        assert session.version() == "fake-qm 0.0"
        assert session.run(EXPERIMENT).request is EXPERIMENT
    assert not session.is_open
    assert cluster.closed == 1
    session.close()
    assert cluster.closed == 1


def test_execution_scope_claims_the_cluster_only_while_a_program_runs():
    key = unique_key()
    cluster = FakeCluster()
    with make_session(cluster, key, "execution") as session:
        # Open but idle: another user may claim the cluster.
        with lease(key) as other:
            assert other.held
        session.run(EXPERIMENT)


def test_a_batch_claims_the_cluster_once_for_its_one_program():
    key = unique_key()
    cluster = FakeCluster()
    first, _ = t1_request("q0")
    second, _ = t1_request("q1")
    batch = QuaBatchRequest((first, second), build=lambda qubits: BuiltProgram("prog"))
    with make_session(cluster, key, "execution") as session:
        results = session.run_batch(batch)
        with lease(key) as other:
            assert other.held
        with lease(key), pytest.raises(ClusterBusyError):
            session.run_batch(batch)

    assert [result.request for result in results] == [first, second]
    assert all(result.metadata["batch_qubits"] == ["q0", "q1"] for result in results)
    assert cluster.batches == [batch]
    assert cluster.runs == []


def test_a_batch_splits_the_program_s_streams_per_request():
    first, _ = t1_request("q0")
    second, _ = t1_request("q1")
    batch = QuaBatchRequest((first, second), build=lambda qubits: BuiltProgram("prog"))
    points = first.points
    streams = {name: np.full(points, float(i)) for i, name in enumerate(batch.streams)}

    own, other = batch.split(streams, {"q0": {"x": 1}, "q1": {"x": 2}, "job_id": "7"})

    assert batch.streams == ("I_0", "Q_0", "I_1", "Q_1")
    assert own.streams["Q"][0] == 1.0 and other.streams["I"][0] == 2.0
    assert dict(own.metadata) == {"x": 1, "job_id": "7", "batch_qubits": ["q0", "q1"]}
    assert other.metadata["x"] == 2


def test_execution_scope_times_out_while_another_user_holds_the_cluster():
    key = unique_key()
    with (
        make_session(FakeCluster(), key, "execution") as session,
        lease(key),
        pytest.raises(ClusterBusyError),
    ):
        session.run(EXPERIMENT)


def test_session_scope_holds_the_cluster_from_open_to_close():
    key = unique_key()
    with make_session(FakeCluster(), key, "session") as session:
        with pytest.raises(ClusterBusyError):
            lease(key).acquire()
        session.run(EXPERIMENT)
    with lease(key) as after:
        assert after.held


def test_session_scope_open_times_out_when_the_cluster_is_taken():
    key = unique_key()
    cluster = FakeCluster()
    session = make_session(cluster, key, "session")
    with lease(key), pytest.raises(ClusterBusyError):
        session.open()
    assert not session.is_open
    assert cluster.opened == 0


def test_a_failing_runner_factory_releases_the_session_claim():
    key = unique_key()

    def broken():
        raise ConnectionError("manager unreachable")

    session = ClusterSession(
        cluster_key=key,
        runner_factory=broken,
        lease_factory=lambda: lease(key),
        lock_scope="session",
    )
    with pytest.raises(ConnectionError):
        session.open()
    with lease(key) as claim:
        assert claim.held


def test_a_failing_program_releases_the_execution_claim():
    key = unique_key()
    cluster = FakeCluster(behavior="error")
    with make_session(cluster, key) as session:
        with pytest.raises(RuntimeError, match="controller fault"):
            session.run(EXPERIMENT)
        with lease(key) as claim:
            assert claim.held


@pytest.mark.parametrize("scope", ["execution", "session"])
def test_concurrent_runs_on_one_session_never_overlap(scope):
    cluster = FakeCluster(run_seconds=0.02)
    with make_session(cluster, unique_key(), scope, timeout_s=10.0) as session:
        threads = [threading.Thread(target=session.run, args=(EXPERIMENT,)) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    assert len(cluster.runs) == 8
    assert cluster.max_active == 1


def test_sessions_on_one_cluster_never_overlap_across_backends():
    key = unique_key()
    cluster = FakeCluster(run_seconds=0.02)
    sessions = [make_session(cluster, key, timeout_s=10.0) for _ in range(4)]
    for session in sessions:
        session.open()
    threads = [
        threading.Thread(target=session.run, args=(EXPERIMENT,))
        for session in sessions
        for _ in range(3)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    for session in sessions:
        session.close()
    assert len(cluster.runs) == 12
    assert cluster.max_active == 1


def test_close_waits_for_a_running_program():
    cluster = FakeCluster(run_seconds=0.2)
    session = make_session(cluster, unique_key(), timeout_s=5.0)
    session.open()
    results = []
    worker = threading.Thread(target=lambda: results.append(session.run(EXPERIMENT)))
    worker.start()
    while cluster.active == 0:
        time.sleep(0.005)
    session.close()
    worker.join()
    assert len(results) == 1
    assert cluster.closed == 1


def test_a_busy_error_keeps_a_lock_path_and_key_that_look_like_its_message(tmp_path):
    import fcntl
    import json

    lock_dir = tmp_path / "locks; held by laboratory"
    key = f"{unique_key()} while waiting for lab"
    claim = lease(key, timeout_s=0.05, lock_dir=lock_dir)
    [path] = claim.lock_paths
    path.parent.mkdir()
    # Another process's flock, with the holder record it wrote.
    with path.open("w") as other:
        other.write(json.dumps({"pid": 4242, "host": "elsewhere", "since": "noon"}))
        other.flush()
        fcntl.flock(other, fcntl.LOCK_EX)
        with pytest.raises(ClusterBusyError) as busy:
            claim.acquire()
    assert busy.value.cluster_key == key
    assert busy.value.holder == "pid 4242 on elsewhere since noon"
    assert str(busy.value).endswith(
        f"while waiting for the lock file {path}; held by pid 4242 on elsewhere since noon"
    )
