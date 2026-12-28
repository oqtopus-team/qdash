"""ResourceLease claims resources exclusively across threads and processes."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any

import pytest

from qdash.plugin_sdk import ResourceBusyError, ResourceLease
from qdash.plugin_sdk import lease as lease_module
from qdash.plugin_sdk.stability import get_api_stability

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

posix_only = pytest.mark.skipif(os.name != "posix", reason="file locks need fcntl")


@pytest.fixture
def key() -> str:
    """A key no other test shares, since process locks are global to the process."""
    return f"res-{uuid.uuid4().hex}"


class FakeClock:
    """A clock that advances only when the lease sleeps."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def test_lease_names_are_experimental() -> None:
    assert get_api_stability("ResourceLease") == "experimental"
    assert get_api_stability("ResourceBusyError") == "experimental"
    assert issubclass(ResourceBusyError, TimeoutError)


def test_keys_are_deduplicated_and_sorted(key: str) -> None:
    lease = ResourceLease([f"{key}-b", f"{key}-a", f"{key}-b"])

    assert lease.keys == (f"{key}-a", f"{key}-b")
    assert ResourceLease(key).keys == (key,)


@pytest.mark.parametrize(
    ("keys", "options", "match"),
    [
        ([], {}, "at least one key"),
        (["a", ""], {}, "must not be empty"),
        ("a", {"namespace": ""}, "namespace"),
        ("a", {"timeout_s": -1}, "timeout_s"),
        ("a", {"timeout_s": float("nan")}, "timeout_s"),
        ("a", {"poll_interval_s": 0}, "poll_interval_s"),
    ],
)
def test_invalid_configuration_is_refused(
    keys: object, options: dict[str, Any], match: str
) -> None:
    with pytest.raises(ValueError, match=match):
        ResourceLease(keys, **options)  # ty: ignore[invalid-argument-type]


def test_context_manager_acquires_and_releases(key: str) -> None:
    lease = ResourceLease(key, timeout_s=0)

    with lease as held:
        assert held is lease
        assert lease.held
    assert not lease.held

    lease.acquire()
    lease.release()
    lease.release()  # releasing twice does nothing


def test_a_lease_is_not_reentrant(key: str) -> None:
    lease = ResourceLease(key, timeout_s=0)
    with lease, pytest.raises(RuntimeError, match="already held"):
        lease.acquire()


def test_another_thread_waits_then_times_out(key: str) -> None:
    holder = ResourceLease(key, timeout_s=0)
    holder.acquire()
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            error = pool.submit(ResourceLease(key, timeout_s=0.05).acquire).exception(5)
    finally:
        holder.release()

    assert isinstance(error, ResourceBusyError)
    assert error.key == key
    assert error.holder == "another lease in this process"


def test_a_waiting_thread_gets_the_lease_once_it_is_released(key: str) -> None:
    holder = ResourceLease(key, timeout_s=0)
    holder.acquire()
    acquired = threading.Event()

    def wait_for_it() -> None:
        with ResourceLease(key, timeout_s=5):
            acquired.set()

    thread = threading.Thread(target=wait_for_it)
    thread.start()
    assert not acquired.wait(0.05)
    holder.release()
    thread.join(5)

    assert acquired.is_set()


def test_namespaces_do_not_share_process_locks(key: str) -> None:
    with (
        ResourceLease(key, namespace="lab-a", timeout_s=0),
        ResourceLease(key, namespace="lab-b", timeout_s=0) as other,
    ):
        assert other.held


def test_a_partial_claim_releases_the_keys_it_took(key: str) -> None:
    blocker = ResourceLease(f"{key}-b", timeout_s=0)
    blocker.acquire()
    lease = ResourceLease([f"{key}-a", f"{key}-b"], timeout_s=0)

    with pytest.raises(ResourceBusyError):
        lease.acquire()
    blocker.release()

    assert not lease.held
    with ResourceLease(f"{key}-a", timeout_s=0) as again:
        assert again.held


def test_shared_keys_never_deadlock(key: str) -> None:
    keys = [f"{key}-a", f"{key}-b"]

    def worker(order: list[str]) -> int:
        for _ in range(50):
            with ResourceLease(order, timeout_s=5):
                pass
        return len(order)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(worker, keys), pool.submit(worker, list(reversed(keys)))]
        assert [future.result(10) for future in futures] == [2, 2]


@posix_only
class TestLockFiles:
    def test_lock_files_are_created_and_record_the_holder(self, tmp_path: Path, key: str) -> None:
        lease = ResourceLease([key], lock_dir=tmp_path / "locks", namespace="my lab")

        with lease:
            (path,) = lease.lock_paths
            assert path.parent == tmp_path / "locks"
            assert path.name.startswith("my_lab-")
            holder = json.loads(path.read_text())
            assert holder["key"] == key
            assert holder["pid"] == os.getpid()
        assert path.read_text() == ""

    def test_no_lock_dir_means_no_lock_files(self, key: str) -> None:
        lease = ResourceLease(key)

        assert lease.lock_paths == ()
        with pytest.raises(ValueError, match="no lock_dir"):
            lease.lock_file_path(key)

    def test_a_symbolic_link_is_refused(self, tmp_path: Path, key: str) -> None:
        lease = ResourceLease(key, lock_dir=tmp_path, timeout_s=0)
        target = tmp_path / "victim"
        target.write_text("keep me")
        lease.lock_file_path(key).symlink_to(target)

        with pytest.raises(OSError, match="symbolic link"):
            lease.acquire()

        assert target.read_text() == "keep me"
        assert not lease.held
        with ResourceLease(key, timeout_s=0):
            pass  # the process lock was released

    def test_a_hard_link_is_refused_and_its_target_left_untouched(
        self, tmp_path: Path, key: str
    ) -> None:
        lease = ResourceLease(key, lock_dir=tmp_path / "locks", timeout_s=0)
        target = tmp_path / "victim"
        target.write_text("keep me")
        lease.lock_file_path(key).parent.mkdir()
        os.link(target, lease.lock_file_path(key))

        with pytest.raises(OSError, match="hard links"):
            lease.acquire()

        assert target.read_text() == "keep me"
        assert not lease.held
        with ResourceLease(key, timeout_s=0):
            pass  # the process lock was released

    def test_keys_that_sanitize_alike_get_distinct_lock_files(
        self, tmp_path: Path, key: str
    ) -> None:
        keys = [f"{key}/a", f"{key}_a"]
        lease = ResourceLease(keys, lock_dir=tmp_path, timeout_s=0)

        assert len(set(lease.lock_paths)) == 2
        with lease:
            assert lease.held
        assert not lease.held
        with ResourceLease(keys, lock_dir=tmp_path, timeout_s=0) as again:
            assert again.held

    def test_namespace_and_key_pairs_never_share_a_lock_file(self, tmp_path: Path) -> None:
        first = ResourceLease("c", namespace="a_b", lock_dir=tmp_path)
        second = ResourceLease("b_c", namespace="a", lock_dir=tmp_path)

        assert first.lock_file_path("c") != second.lock_file_path("b_c")

    def test_a_long_key_keeps_the_file_name_short(self, tmp_path: Path) -> None:
        long_key = "k" * 1000
        lease = ResourceLease(long_key, namespace="n" * 1000, lock_dir=tmp_path, timeout_s=0)

        assert len(lease.lock_file_path(long_key).name) < 255
        with lease:
            assert lease.held

    def test_a_fifo_is_refused_without_blocking(self, tmp_path: Path, key: str) -> None:
        lease = ResourceLease(key, lock_dir=tmp_path, timeout_s=0)
        os.mkfifo(lease.lock_file_path(key))

        with pytest.raises(OSError, match="not a regular file"):
            lease.acquire()
        assert not lease.held

    def test_waiting_never_truncates_the_holders_record(
        self, tmp_path: Path, key: str, held_elsewhere: HeldElsewhere
    ) -> None:
        held_elsewhere.hold(tmp_path, key)
        path = ResourceLease(key, lock_dir=tmp_path).lock_file_path(key)
        recorded = path.read_text()
        clock = FakeClock()
        lease = ResourceLease(
            key,
            lock_dir=tmp_path,
            timeout_s=1.0,
            poll_interval_s=0.25,
            clock=clock,
            sleep=clock.sleep,
        )

        with pytest.raises(ResourceBusyError) as excinfo:
            lease.acquire()

        assert path.read_text() == recorded
        assert clock.sleeps == [0.25, 0.25, 0.25, 0.25]
        assert excinfo.value.holder is not None
        assert f"pid {held_elsewhere.pid}" in excinfo.value.holder
        assert excinfo.value.waited_s == pytest.approx(1.0)
        assert not lease.held

    def test_an_interrupt_while_the_lock_file_is_wrapped_leaks_nothing(
        self, tmp_path: Path, key: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        descriptors: list[int] = []

        def interrupted(fd: int) -> None:
            descriptors.append(fd)
            raise KeyboardInterrupt

        lease = ResourceLease(key, timeout_s=0, lock_dir=tmp_path)
        with monkeypatch.context() as patch:
            patch.setattr(lease_module, "_LockFile", interrupted)
            with pytest.raises(KeyboardInterrupt):
                lease.acquire()

        assert not lease.held
        (descriptor,) = descriptors
        with pytest.raises(OSError, match="Bad file descriptor"):
            os.fstat(descriptor)
        with ResourceLease(key, timeout_s=0, lock_dir=tmp_path) as other:
            assert other.held

    @pytest.mark.parametrize("interrupts", [1, 3])
    def test_an_interrupted_release_still_releases_every_key(
        self, tmp_path: Path, key: str, monkeypatch: pytest.MonkeyPatch, interrupts: int
    ) -> None:
        keys = [f"{key}-a", f"{key}-b", f"{key}-c"]
        lease = ResourceLease(keys, timeout_s=0, lock_dir=tmp_path)
        lease.acquire()
        truncate = os.ftruncate
        descriptors: list[int] = []

        def interrupted(fd: int, length: int) -> None:
            descriptors.append(fd)
            if len(descriptors) <= interrupts:
                raise KeyboardInterrupt(f"interrupt {len(descriptors)}")
            truncate(fd, length)

        with monkeypatch.context() as patch:
            patch.setattr(os, "ftruncate", interrupted)
            with pytest.raises(KeyboardInterrupt, match="interrupt 1"):
                lease.release()

        assert not lease.held
        assert len(descriptors) == len(keys)
        for descriptor in descriptors:
            with pytest.raises(OSError, match="Bad file descriptor"):
                os.fstat(descriptor)
        for name in keys:
            with ResourceLease(name, timeout_s=0, lock_dir=tmp_path) as other:
                assert other.held

    def test_another_process_gets_the_lease_once_it_is_released(
        self, tmp_path: Path, key: str, held_elsewhere: HeldElsewhere
    ) -> None:
        held_elsewhere.hold(tmp_path, key)
        with pytest.raises(ResourceBusyError):
            ResourceLease(key, lock_dir=tmp_path, timeout_s=0.1, poll_interval_s=0.02).acquire()

        held_elsewhere.release()

        with ResourceLease(key, lock_dir=tmp_path, timeout_s=5, poll_interval_s=0.02) as lease:
            assert lease.held


_HOLD_SCRIPT = textwrap.dedent(
    """
    import sys
    from qdash.plugin_sdk import ResourceLease

    lease = ResourceLease(sys.argv[2], lock_dir=sys.argv[1], timeout_s=5)
    lease.acquire()
    print("held", flush=True)
    sys.stdin.readline()
    lease.release()
    print("released", flush=True)
    """
)


class HeldElsewhere:
    """Holds a lease in a child process until :meth:`release`."""

    def __init__(self) -> None:
        self._process: subprocess.Popen[str] | None = None

    @property
    def pid(self) -> int:
        assert self._process is not None
        return self._process.pid

    def hold(self, lock_dir: Path, key: str) -> None:
        self._process = subprocess.Popen(  # noqa: S603 - fixed argv, this interpreter
            [sys.executable, "-c", _HOLD_SCRIPT, str(lock_dir), key],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        assert self._process.stdout is not None
        assert self._process.stdout.readline().strip() == "held"

    def release(self) -> None:
        if self._process is None:
            return
        process, self._process = self._process, None
        assert process.stdin is not None
        assert process.stdout is not None
        process.stdin.write("\n")
        process.stdin.flush()
        assert process.stdout.readline().strip() == "released"
        process.wait(5)
        process.stdin.close()
        process.stdout.close()


@pytest.fixture
def held_elsewhere() -> Iterator[HeldElsewhere]:
    holder = HeldElsewhere()
    yield holder
    holder.release()
