"""Tests for best-effort worker memory logging."""

from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import pytest

from qdash.workflow.service._internal import memory_logging
from qdash.workflow.service._internal.memory_logging import (
    log_memory_usage,
    take_memory_snapshot,
)

if TYPE_CHECKING:
    from pathlib import Path

_MIB = 1024 * 1024


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _proc(root: Path, *, rss_kib: int, hwm_kib: int, total_kib: int, avail_kib: int) -> Path:
    proc = root / "proc"
    _write(
        proc / "self" / "status",
        f"Name:\tpython\nVmPeak:\t 999999 kB\nVmHWM:\t {hwm_kib} kB\nVmRSS:\t {rss_kib} kB\n",
    )
    _write(
        proc / "meminfo",
        f"MemTotal:  {total_kib} kB\nMemFree:  1 kB\nMemAvailable:  {avail_kib} kB\n",
    )
    return proc


def _fake_rusage(monkeypatch: pytest.MonkeyPatch, maxrss: int) -> None:
    import resource

    monkeypatch.setattr(
        resource, "getrusage", lambda _who: SimpleNamespace(ru_maxrss=maxrss), raising=True
    )


def test_linux_snapshot_reads_proc_status_and_cgroup_v2_limit(tmp_path: Path) -> None:
    proc = _proc(tmp_path, rss_kib=512 * 1024, hwm_kib=768 * 1024, total_kib=0, avail_kib=0)
    cgroup = tmp_path / "cgroup"
    _write(cgroup / "memory.current", f"{3 * 1024 * _MIB}\n")
    _write(cgroup / "memory.max", f"{4 * 1024 * _MIB}\n")

    snapshot = take_memory_snapshot(proc_root=proc, cgroup_root=cgroup, platform="linux")

    assert snapshot.rss_mib == pytest.approx(512)
    assert snapshot.peak_rss_mib == pytest.approx(768)
    assert snapshot.cgroup_used_mib == pytest.approx(3072)
    assert snapshot.cgroup_limit_mib == pytest.approx(4096)
    assert snapshot.utilization_pct == pytest.approx(75.0)


def test_unlimited_cgroup_reports_host_memory_separately(tmp_path: Path) -> None:
    proc = _proc(
        tmp_path, rss_kib=1024, hwm_kib=2048, total_kib=8 * 1024 * 1024, avail_kib=6 * 1024 * 1024
    )
    cgroup = tmp_path / "cgroup"
    _write(cgroup / "memory.current", f"{1024 * _MIB}\n")
    _write(cgroup / "memory.max", "max\n")

    snapshot = take_memory_snapshot(proc_root=proc, cgroup_root=cgroup, platform="linux")

    assert snapshot.cgroup_used_mib == pytest.approx(1024)
    assert snapshot.cgroup_limit_mib is None
    assert snapshot.host_used_mib == pytest.approx(2048)
    assert snapshot.host_total_mib == pytest.approx(8192)
    # The host's own use, never the container's use against the host's total.
    assert snapshot.utilization_pct == pytest.approx(25.0)
    line = memory_logging.format_memory_snapshot(snapshot, {})
    assert "cgroup=1024.0MiB/unlimited" in line
    assert "host=2048.0/8192.0MiB" in line


def test_missing_cgroup_falls_back_to_host_meminfo(tmp_path: Path) -> None:
    proc = _proc(
        tmp_path, rss_kib=1024, hwm_kib=2048, total_kib=8 * 1024 * 1024, avail_kib=2 * 1024 * 1024
    )

    snapshot = take_memory_snapshot(
        proc_root=proc, cgroup_root=tmp_path / "no-cgroup", platform="linux"
    )

    assert snapshot.cgroup_used_mib is None
    assert snapshot.host_used_mib == pytest.approx(6144)
    assert snapshot.host_total_mib == pytest.approx(8192)
    assert snapshot.utilization_pct == pytest.approx(75.0)


def test_linux_without_vmhwm_takes_the_peak_from_rusage_in_kib(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proc = tmp_path / "proc"
    _write(proc / "self" / "status", "VmRSS:\t 1024 kB\n")
    _fake_rusage(monkeypatch, 2048)

    snapshot = take_memory_snapshot(proc_root=proc, cgroup_root=tmp_path / "none", platform="linux")

    assert snapshot.rss_mib == pytest.approx(1)
    assert snapshot.peak_rss_mib == pytest.approx(2)


def test_macos_reads_ru_maxrss_as_bytes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_rusage(monkeypatch, 300 * _MIB)

    snapshot = take_memory_snapshot(
        proc_root=tmp_path / "no-proc", cgroup_root=tmp_path / "no-cgroup", platform="darwin"
    )

    assert snapshot.peak_rss_mib == pytest.approx(300)
    # getrusage gives only the peak; a post-GC line must not claim it as current RSS.
    assert snapshot.rss_mib is None
    assert snapshot.cgroup_used_mib is None
    assert snapshot.host_used_mib is None
    assert snapshot.host_total_mib is None
    assert snapshot.utilization_pct is None


def test_unreadable_sources_yield_none_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import resource

    def broken(_who: int) -> Any:
        raise OSError("no rusage")

    monkeypatch.setattr(resource, "getrusage", broken)
    cgroup = tmp_path / "cgroup"
    _write(cgroup / "memory.current", "garbage\n")

    snapshot = take_memory_snapshot(
        proc_root=tmp_path / "none", cgroup_root=cgroup, platform="linux"
    )

    assert snapshot.rss_mib is None
    assert snapshot.peak_rss_mib is None
    assert snapshot.cgroup_used_mib is None
    assert snapshot.utilization_pct is None


def test_log_memory_usage_logs_phase_and_context(caplog: pytest.LogCaptureFixture) -> None:
    logger = logging.getLogger("test.memory")

    with caplog.at_level(logging.INFO, logger="test.memory"):
        snapshot = log_memory_usage(logger, "stage_start", mode="parallel_batch", chunks=3)

    assert snapshot is not None
    assert "memory[stage_start]" in caplog.text
    assert "mode=parallel_batch chunks=3" in caplog.text
    assert f"pid={snapshot.pid}" in caplog.text


def test_log_memory_usage_never_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    class BrokenLogger:
        def info(self, msg: object, *args: object) -> None:
            raise RuntimeError("log sink down")

    assert log_memory_usage(BrokenLogger(), "phase") is None

    def broken_snapshot(**_kwargs: Any) -> Any:
        raise RuntimeError("proc vanished")

    monkeypatch.setattr(memory_logging, "take_memory_snapshot", broken_snapshot)
    assert log_memory_usage(logging.getLogger("test.memory"), "phase") is None


def test_borrowed_session_logs_memory_around_the_round(monkeypatch: pytest.MonkeyPatch) -> None:
    from qdash.workflow.service._internal.runtime import worker

    events: list[str] = []

    class FakeRuntime:
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def _initialize(self, qids: list[str]) -> None:
            events.append("initialize")

        def release_borrowed(self) -> None:
            events.append("release")

    def fake_log(logger: Any, phase: str, **context: Any) -> None:
        events.append(f"log:{phase}:{context['qids']}")

    monkeypatch.setattr(worker, "ExecutionRuntime", FakeRuntime)
    monkeypatch.setattr(worker, "log_memory_usage", fake_log)
    monkeypatch.setattr(worker.gc, "collect", lambda: events.append("gc"))
    spec = SimpleNamespace(
        settings=None, lease=None, mux_mapping=SimpleNamespace(to_mapping=lambda: None)
    )

    with worker.borrowed_session(cast("Any", spec), ["0", "1"]):
        events.append("body")

    assert events == [
        "initialize",
        "log:worker_session_initialized:2",
        "body",
        "log:worker_session_before_release:2",
        "release",
        "gc",
        "log:worker_session_after_gc:2",
    ]


def test_optional_run_logger_is_none_outside_a_prefect_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys
    import types

    class MissingContextError(RuntimeError):
        pass

    def no_context() -> Any:
        raise MissingContextError("no run")

    # tests/conftest.py replaces prefect with a MagicMock; install real-shaped stand-ins.
    monkeypatch.setitem(sys.modules, "prefect", types.SimpleNamespace(get_run_logger=no_context))
    monkeypatch.setitem(
        sys.modules,
        "prefect.exceptions",
        types.SimpleNamespace(MissingContextError=MissingContextError),
    )

    assert memory_logging.optional_run_logger() is None
