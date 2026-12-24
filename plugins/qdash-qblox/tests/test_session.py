"""The instrument lease and session: locking, timeouts, and the lifecycle."""

from __future__ import annotations

import os
import sys
import threading

import numpy as np
import pytest
from typing_extensions import override

from qdash.plugin_sdk import ResourceBusyError, ResourceLease
from qdash_qblox.backend import (
    InstrumentBusyError,
    InstrumentLease,
    InstrumentSession,
    InstrumentSessionClosedError,
    MeasurementResult,
    ScheduleRequest,
)
from qdash_qblox.backend.session import lock_file_path


def request():
    return ScheduleRequest(
        name="qblox.t1",
        element="q0",
        build=lambda element: None,
        axes={"delay_ns": np.asarray([16.0, 20.0])},
    )


class Runner:
    def __init__(self, holder=None) -> None:
        self.closed = False
        self.holder = holder
        self.runs = 0

    def run(self, request: ScheduleRequest) -> MeasurementResult:
        item = request
        self.runs += 1
        if self.holder is not None:
            assert self.holder.held
        return MeasurementResult(request=item, signal=np.zeros(2), origin="live")

    def version(self) -> str:
        return "runner"

    def close(self) -> None:
        self.closed = True


def lease(key="cluster0@192.0.2.10", **kwargs):
    kwargs.setdefault("timeout_s", 0.2)
    kwargs.setdefault("poll_interval_s", 0.01)
    return InstrumentLease(key, **kwargs)


def test_a_held_lease_blocks_another_in_the_process():
    first = lease("cluster-a")
    first.acquire()
    with pytest.raises(InstrumentBusyError, match="another QDash task"):
        lease("cluster-a").acquire()
    first.release()
    with lease("cluster-a"):
        pass


@pytest.mark.skipif(sys.platform == "win32", reason="lock_dir needs POSIX file locks")
def test_the_lock_file_names_its_holder(tmp_path):
    first = lease("cluster-b", lock_dir=tmp_path)
    first.acquire()
    path = lock_file_path(tmp_path, "cluster-b")
    assert '"pid"' in path.read_text(encoding="utf-8")
    first.release()
    assert path.read_text(encoding="utf-8") == ""


@pytest.mark.skipif(sys.platform == "win32", reason="lock_dir needs POSIX file locks")
def test_a_lock_file_that_is_a_symbolic_link_is_refused(tmp_path):
    victim = tmp_path / "victim.txt"
    victim.write_text("precious")
    claim = lease("cluster-link", lock_dir=tmp_path)
    [path] = claim.lock_paths
    path.symlink_to(victim)
    with pytest.raises(OSError, match="symbolic link"):
        claim.acquire()
    assert not claim.held
    assert victim.read_text() == "precious"
    # The process lock taken before the file was refused is released again.
    with lease("cluster-link") as again:
        assert again.held


@pytest.mark.skipif(sys.platform == "win32", reason="lock_dir needs POSIX file locks")
def test_a_lock_file_that_is_not_a_regular_file_is_refused(tmp_path):
    claim = lease("cluster-fifo", lock_dir=tmp_path)
    [path] = claim.lock_paths
    os.mkfifo(path)
    with pytest.raises(OSError, match="not a regular file"):
        claim.acquire()
    assert not claim.held


@pytest.mark.skipif(sys.platform == "win32", reason="lock_dir needs POSIX file locks")
def test_a_hard_linked_lock_file_is_refused(tmp_path):
    victim = tmp_path / "victim.txt"
    victim.write_text("precious")
    claim = lease("cluster-hard", lock_dir=tmp_path)
    [path] = claim.lock_paths
    os.link(victim, path)
    with pytest.raises(OSError, match="hard links"):
        claim.acquire()
    assert not claim.held
    assert victim.read_text() == "precious"


@pytest.mark.skipif(sys.platform == "win32", reason="lock_dir needs POSIX file locks")
def test_the_lease_is_an_sdk_resource_lease_in_its_own_namespace(tmp_path):
    claim = lease(["cluster-b", "cluster-a"], lock_dir=tmp_path)
    assert isinstance(claim, ResourceLease)
    assert claim.key == "cluster-a,cluster-b"
    assert claim.lock_paths == tuple(
        ResourceLease(key, lock_dir=tmp_path, namespace="qdash-qblox").lock_file_path(key)
        for key in ("cluster-a", "cluster-b")
    )
    import fcntl

    # Another process's flock: the file is locked but this process holds no in-process lock.
    with claim.lock_paths[1].open("w") as other:
        fcntl.flock(other, fcntl.LOCK_EX)
        with pytest.raises(InstrumentBusyError, match=r"cluster-b .* the lock file") as busy:
            claim.acquire()
    assert isinstance(busy.value, ResourceBusyError)
    assert busy.value.key == "cluster-b"
    assert not claim.held
    with lease("cluster-a"):
        pass


def test_execution_scope_claims_per_schedule_and_session_scope_for_the_connection():
    leases = []

    def factory():
        leases.append(lease("cluster-c"))
        return leases[-1]

    session = InstrumentSession(
        key="cluster-c", runner_factory=Runner, lease_factory=factory, lock_scope="execution"
    )
    session.open()
    session.run(request())
    session.run(request())
    # Connecting claims the instruments too, then lets them go; each schedule claims them.
    assert len(leases) == 3
    assert not any(item.held for item in leases)
    session.close()
    assert len(leases) == 4
    assert not any(item.held for item in leases)

    leases.clear()
    session = InstrumentSession(
        key="cluster-c", runner_factory=Runner, lease_factory=factory, lock_scope="session"
    )
    session.open()
    session.run(request())
    assert len(leases) == 1
    assert leases[0].held
    session.close()
    assert not leases[0].held


def test_a_closed_session_refuses_schedules_and_close_releases_the_runner():
    runners = []

    def make_runner():
        runners.append(Runner())
        return runners[-1]

    session = InstrumentSession(
        key="cluster-d",
        runner_factory=make_runner,
        lease_factory=lambda: lease("cluster-d"),
        lock_scope="execution",
    )
    with pytest.raises(InstrumentSessionClosedError):
        session.run(request())
    with session:
        assert session.version() == "runner"
    assert runners[0].closed
    session.close()


def test_a_failed_open_releases_the_session_claim():
    claimed = lease("cluster-e")

    def broken():
        raise ConnectionError("refused")

    session = InstrumentSession(
        key="cluster-e", runner_factory=broken, lease_factory=lambda: claimed, lock_scope="session"
    )
    with pytest.raises(ConnectionError):
        session.open()
    assert not claimed.held


def test_schedules_from_threads_run_one_at_a_time():
    active = []
    overlap = []

    class Slow(Runner):
        @override
        def run(self, request: ScheduleRequest) -> MeasurementResult:
            item = request
            active.append(1)
            overlap.append(len(active))
            threading.Event().wait(0.01)
            active.pop()
            return super().run(item)

    session = InstrumentSession(
        key="cluster-f",
        runner_factory=Slow,
        lease_factory=lambda: lease("cluster-f", timeout_s=5),
        lock_scope="execution",
    )
    session.open()
    threads = [threading.Thread(target=session.run, args=(request(),)) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert max(overlap) == 1
    session.close()


def test_results_validate_their_shape_and_origin():
    with pytest.raises(ValueError, match="returned 3 points"):
        MeasurementResult(request=request(), signal=np.zeros(3), origin="live")
    with pytest.raises(ValueError, match="origin"):
        MeasurementResult(request=request(), signal=np.zeros(2), origin="simulated")  # ty: ignore[invalid-argument-type]
    result = MeasurementResult(request=request(), signal=np.zeros(2), origin="replay")
    assert result.provenance["data_origin"] == "replay"
    assert result.is_replay


def test_requests_refuse_bad_sweeps():
    with pytest.raises(ValueError, match="no sweep axis"):
        ScheduleRequest(name="p", element="q0", build=lambda e: None, axes={})
    with pytest.raises(ValueError, match="not finite"):
        ScheduleRequest(
            name="p", element="q0", build=lambda e: None, axes={"x": np.asarray([1.0, np.nan])}
        )


def test_a_lease_on_overlapping_clusters_waits_for_the_shared_one():
    both = lease(["cluster-B", "cluster-A"])
    assert both.keys == ("cluster-A", "cluster-B")
    both.acquire()
    with pytest.raises(InstrumentBusyError, match="cluster-A"):
        lease("cluster-A").acquire()
    with pytest.raises(InstrumentBusyError, match="cluster-B"):
        lease(["cluster-B", "cluster-C"]).acquire()
    both.release()
    with lease("cluster-A"), lease(["cluster-B", "cluster-C"]):
        pass


def test_a_lease_that_cannot_claim_every_cluster_gives_back_the_ones_it_took(tmp_path):
    second = lease("cluster-H", lock_dir=tmp_path)
    second.acquire()
    with pytest.raises(InstrumentBusyError, match="cluster-H"):
        lease(["cluster-G", "cluster-H"], lock_dir=tmp_path).acquire()
    with lease("cluster-G", lock_dir=tmp_path) as first:
        assert first.held
    second.release()


def test_overlapping_cluster_sets_share_the_lock_file_of_each_cluster(tmp_path):
    one = lease("cluster-A", lock_dir=tmp_path)
    two = lease(["cluster-A", "cluster-B"], lock_dir=tmp_path)
    assert one.lock_paths[0] in two.lock_paths
    assert len(set(two.lock_paths)) == 2


def recording_factory(runners: list[Runner]):
    def build() -> Runner:
        runners.append(Runner())
        return runners[-1]

    return build


def test_close_waits_for_another_session_holding_the_instruments():
    holder = lease("cluster-k", timeout_s=5)
    session = InstrumentSession(
        key="cluster-k",
        runner_factory=recording_factory(runners := []),
        lease_factory=lambda: lease("cluster-k", timeout_s=5),
        lock_scope="execution",
    )
    session.open()
    [runner] = runners
    holder.acquire()
    closer = threading.Thread(target=session.close)
    closer.start()
    closer.join(0.1)
    # Another execution holds the Cluster, so the teardown must not stop it yet.
    assert closer.is_alive()
    assert runner.closed is False
    holder.release()
    closer.join(5)
    assert not closer.is_alive()
    assert runner.closed is True
    assert not session.is_open


def test_close_that_cannot_claim_the_instruments_leaves_the_session_open():
    holder = lease("cluster-m")
    session = InstrumentSession(
        key="cluster-m",
        runner_factory=recording_factory(runners := []),
        lease_factory=lambda: lease("cluster-m", timeout_s=0.05),
        lock_scope="execution",
    )
    session.open()
    [runner] = runners
    holder.acquire()
    with pytest.raises(InstrumentBusyError):
        session.close()
    assert runner.closed is False
    assert session.is_open
    holder.release()
    session.close()
    assert runner.closed is True


def test_open_connects_only_while_holding_the_instruments():
    holder = lease("cluster-n")
    holder.acquire()
    session = InstrumentSession(
        key="cluster-n",
        runner_factory=Runner,
        lease_factory=lambda: lease("cluster-n", timeout_s=0.05),
        lock_scope="execution",
    )
    with pytest.raises(InstrumentBusyError):
        session.open()
    assert not session.is_open
    holder.release()
    session.open()
    assert session.is_open
    session.close()


@pytest.mark.skipif(sys.platform == "win32", reason="lock_dir needs POSIX file locks")
def test_a_busy_error_keeps_a_lock_path_and_key_that_look_like_its_message(tmp_path):
    import fcntl
    import json

    lock_dir = tmp_path / "locks; held by laboratory"
    key = "cluster while waiting for lab"
    claim = lease(key, lock_dir=lock_dir, timeout_s=0.05)
    [path] = claim.lock_paths
    path.parent.mkdir()
    # Another process's flock, with the holder record it wrote.
    with path.open("w") as other:
        other.write(json.dumps({"pid": 4242, "host": "elsewhere", "since": "noon"}))
        other.flush()
        fcntl.flock(other, fcntl.LOCK_EX)
        with pytest.raises(InstrumentBusyError) as busy:
            claim.acquire()
    assert busy.value.key == key
    assert busy.value.holder == "pid 4242 on elsewhere since noon"
    assert str(busy.value).endswith(
        f"while waiting for the lock file {path}; held by pid 4242 on elsewhere since noon"
    )
