"""Resource budget that sizes the parallelism of ci.sh check to the host."""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from typing import cast

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "check_resources", ROOT / "scripts/check_resources.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # dataclasses resolve the module through sys.modules while building the class.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


cr = _load()


def _budget(cpus: int, memory_gib: float, **env: str) -> tuple[str, int, int, int]:
    b = cr.compute(cpus, memory_gib, env)
    return cast(
        "tuple[str, int, int, int]",
        (b.profile, b.lane_concurrency, b.pytest_workers, b.vitest_workers),
    )


@pytest.mark.parametrize(
    ("cpus", "memory_gib", "expected"),
    [
        (4, 8.0, ("low", 1, 2, 2)),
        (8, 16.0, ("low", 1, 4, 2)),
        (2, 64.0, ("low", 1, 2, 1)),
        (1, 4.0, ("low", 1, 1, 1)),
        (8, 32.0, ("standard", 2, 4, 4)),
        (16, 32.0, ("standard", 2, 6, 4)),
        (32, 40.0, ("standard", 2, 6, 4)),
        (12, 128.0, ("standard", 2, 6, 4)),
        (16, 64.0, ("high", 0, 7, 8)),
        (32, 512.0, ("high", 0, 14, 16)),
        (64, 512.0, ("high", 0, 14, 16)),
    ],
)
def test_auto_profile_follows_cpus_and_memory(
    cpus: int, memory_gib: float, expected: tuple[str, int, int, int]
) -> None:
    assert _budget(cpus, memory_gib) == expected


@pytest.mark.parametrize(
    ("cpus", "memory_gib", "standalone", "in_lanes"),
    [(16, 64.0, 8, 5), (32, 512.0, 16, 10), (64, 512.0, 16, 10), (16, 32.0, 4, 4)],
)
def test_vitest_shares_the_cpus_with_pytest_only_in_task_check_lanes(
    cpus: int, memory_gib: float, standalone: int, in_lanes: int
) -> None:
    assert cr.compute(cpus, memory_gib, {}).vitest_workers == standalone
    assert cr.compute(cpus, memory_gib, {}, lanes=True).vitest_workers == in_lanes


def test_profile_override_replaces_detection() -> None:
    assert _budget(32, 512.0, QDASH_CHECK_PROFILE="low") == ("low", 1, 4, 2)
    assert _budget(4, 8.0, QDASH_CHECK_PROFILE="High") == ("high", 0, 2, 2)


def test_individual_overrides_win_over_the_profile() -> None:
    assert _budget(
        8,
        16.0,
        QDASH_CHECK_CONCURRENCY="0",
        QDASH_PYTEST_WORKERS="3",
        QDASH_VITEST_WORKERS="5",
    ) == ("low", 0, 3, 5)


@pytest.mark.parametrize(
    ("cpus", "memory_gib", "env", "expected"),
    [
        (4, 8.0, {}, 1),
        (16, 32.0, {}, 2),
        (16, 64.0, {}, 4),
        (32, 512.0, {}, 6),
        (64, 512.0, {}, 6),
        (32, 512.0, {"QDASH_AGENT_RUNTIME_WORKERS": "3"}, 3),
    ],
)
def test_agent_runtime_workers_follow_the_profile(
    cpus: int, memory_gib: float, env: dict[str, str], expected: int
) -> None:
    assert cr.compute(cpus, memory_gib, env).agent_runtime_workers == expected


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("QDASH_CHECK_PROFILE", "turbo"),
        ("QDASH_CHECK_CONCURRENCY", "-1"),
        ("QDASH_PYTEST_WORKERS", "0"),
        ("QDASH_VITEST_WORKERS", "four"),
        ("QDASH_AGENT_RUNTIME_WORKERS", "0"),
    ],
)
def test_invalid_override_names_the_variable(name: str, value: str) -> None:
    with pytest.raises(cr.ResourceError, match=name):
        cr.compute(8, 32.0, {name: value})


def test_main_reports_invalid_override_without_traceback(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("QDASH_PYTEST_WORKERS", "many")

    assert cr.main(["--summary"]) == 2
    assert "QDASH_PYTEST_WORKERS must be an integer >= 1, got 'many'" in capsys.readouterr().err


def test_one_pytest_worker_disables_xdist() -> None:
    assert cr.pytest_xdist_args(cr.compute(1, 4.0, {})) == "-p no:xdist"
    assert cr.pytest_xdist_args(cr.compute(16, 32.0, {})) == "-n 6 --dist loadgroup"


def test_shell_exports_round_trip_through_overrides() -> None:
    overrides = {
        "QDASH_CHECK_PROFILE": "standard",
        "QDASH_CHECK_CONCURRENCY": "3",
        "QDASH_PYTEST_WORKERS": "5",
        "QDASH_VITEST_WORKERS": "7",
        "QDASH_AGENT_RUNTIME_WORKERS": "9",
    }
    exported = dict(
        line.removeprefix("export ").split("=", 1)
        for line in cr.shell_exports(cr.compute(32, 512.0, overrides)).splitlines()
    )

    assert exported == overrides
    # A child task re-reads the exports on a host that would otherwise pick another profile.
    rebuilt = cr.compute(4, 8.0, exported)
    assert (rebuilt.profile, rebuilt.lane_concurrency) == ("standard", 3)
    assert (rebuilt.pytest_workers, rebuilt.vitest_workers, rebuilt.agent_runtime_workers) == (
        5,
        7,
        9,
    )


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _meminfo(tmp_path: Path, gib: int) -> Path:
    path = tmp_path / "meminfo"
    _write(path, f"MemTotal:       {gib * 1024 * 1024} kB\nMemFree: 1 kB\n")
    return path


def _detect(tmp_path: Path, cgroup: Path, host_gib: int = 64, cpus: int = 32) -> tuple[int, float]:
    # Without /proc/self files the probe falls back to the usual /sys/fs/cgroup layout.
    return cast(
        "tuple[int, float]",
        cr.detect(cgroup, _meminfo(tmp_path, host_gib), cpus, proc_self=tmp_path / "noproc"),
    )


def _proc_self(tmp_path: Path, cgroup: str, mountinfo: str) -> Path:
    proc = tmp_path / "proc"
    _write(proc / "cgroup", cgroup)
    _write(proc / "mountinfo", mountinfo)
    return proc


@pytest.fixture(autouse=True)
def linux(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cr.sys, "platform", "linux")


def test_cgroup_v2_limits_cap_host_resources(tmp_path: Path) -> None:
    cgroup = tmp_path / "cgroup"
    _write(cgroup / "cpu.max", "400000 100000")
    _write(cgroup / "memory.max", str(12 * cr.GIB))

    assert _detect(tmp_path, cgroup) == (4, 12.0)


def test_unlimited_cgroup_v2_keeps_host_resources(tmp_path: Path) -> None:
    cgroup = tmp_path / "cgroup"
    _write(cgroup / "cpu.max", "max 100000")
    _write(cgroup / "memory.max", "max")

    assert _detect(tmp_path, cgroup) == (32, 64.0)


def test_cgroup_v1_limits_cap_host_resources(tmp_path: Path) -> None:
    cgroup = tmp_path / "cgroup"
    _write(cgroup / "cpu" / "cpu.cfs_quota_us", "250000")
    _write(cgroup / "cpu" / "cpu.cfs_period_us", "100000")
    _write(cgroup / "memory" / "memory.limit_in_bytes", str(24 * cr.GIB))

    assert _detect(tmp_path, cgroup) == (2, 24.0)


def test_cgroup_v1_combined_cpu_cpuacct_mount(tmp_path: Path) -> None:
    cgroup = tmp_path / "cgroup"
    _write(cgroup / "cpu,cpuacct" / "cpu.cfs_quota_us", "300000")
    _write(cgroup / "cpu,cpuacct" / "cpu.cfs_period_us", "100000")

    assert _detect(tmp_path, cgroup) == (3, 64.0)


def test_unlimited_cgroup_v1_keeps_host_resources(tmp_path: Path) -> None:
    cgroup = tmp_path / "cgroup"
    _write(cgroup / "cpu" / "cpu.cfs_quota_us", "-1")
    _write(cgroup / "cpu" / "cpu.cfs_period_us", "100000")
    _write(cgroup / "memory" / "memory.limit_in_bytes", "9223372036854771712")

    assert _detect(tmp_path, cgroup) == (32, 64.0)


def test_fractional_cpu_quota_keeps_one_cpu(tmp_path: Path) -> None:
    cgroup = tmp_path / "cgroup"
    _write(cgroup / "cpu.max", "50000 100000")

    assert _detect(tmp_path, cgroup, host_gib=8, cpus=8) == (1, 8.0)


@pytest.mark.parametrize(
    ("parent_cpu", "leaf_cpu", "parent_gib", "leaf_gib", "expected"),
    [
        ("200000 100000", "600000 100000", 8, 32, (2, 8.0)),
        ("600000 100000", "300000 100000", 32, 6, (3, 6.0)),
        ("max 100000", "500000 100000", None, 20, (5, 20.0)),
    ],
    ids=["ancestor-tighter", "leaf-tighter", "only-leaf-limited"],
)
def test_nested_v2_cgroup_takes_tightest_ancestor_limit(
    tmp_path: Path,
    parent_cpu: str,
    leaf_cpu: str,
    parent_gib: int | None,
    leaf_gib: int,
    expected: tuple[int, float],
) -> None:
    mount = tmp_path / "sys" / "fs" / "cgroup"
    parent = mount / "user.slice"
    leaf = parent / "session-1.scope"
    _write(mount / "cpu.max", "max 100000")
    _write(parent / "cpu.max", parent_cpu)
    _write(parent / "memory.max", "max" if parent_gib is None else str(parent_gib * cr.GIB))
    _write(leaf / "cpu.max", leaf_cpu)
    _write(leaf / "memory.max", str(leaf_gib * cr.GIB))
    proc = _proc_self(
        tmp_path,
        "0::/user.slice/session-1.scope\n",
        f"35 25 0:30 / {mount} rw,nosuid - cgroup2 cgroup2 rw,nsdelegate\n",
    )

    assert cr.detect(tmp_path / "unused", _meminfo(tmp_path, 64), 32, proc) == expected


@pytest.mark.parametrize(
    ("parent_quota", "leaf_quota", "parent_gib", "leaf_gib", "expected"),
    [
        ("200000", "800000", 10, 30, (2, 10.0)),
        ("800000", "300000", 30, 10, (3, 10.0)),
    ],
    ids=["ancestor-tighter", "leaf-tighter"],
)
def test_nested_v1_cgroup_takes_tightest_ancestor_limit(
    tmp_path: Path,
    parent_quota: str,
    leaf_quota: str,
    parent_gib: int,
    leaf_gib: int,
    expected: tuple[int, float],
) -> None:
    cpu_mount = tmp_path / "sys" / "fs" / "cgroup" / "cpu,cpuacct"
    memory_mount = tmp_path / "sys" / "fs" / "cgroup" / "memory"
    for directory, quota in (
        (cpu_mount / "docker", parent_quota),
        (cpu_mount / "docker" / "abc", leaf_quota),
    ):
        _write(directory / "cpu.cfs_quota_us", quota)
        _write(directory / "cpu.cfs_period_us", "100000")
    _write(memory_mount / "docker" / "memory.limit_in_bytes", str(parent_gib * cr.GIB))
    _write(memory_mount / "docker" / "abc" / "memory.limit_in_bytes", str(leaf_gib * cr.GIB))
    proc = _proc_self(
        tmp_path,
        "12:memory:/docker/abc\n4:cpu,cpuacct:/docker/abc\n1:name=systemd:/docker/abc\n",
        f"30 25 0:26 / {cpu_mount} rw,nosuid - cgroup cgroup rw,cpu,cpuacct\n"
        f"31 25 0:27 / {memory_mount} rw,nosuid - cgroup cgroup rw,memory\n",
    )

    assert cr.detect(tmp_path / "unused", _meminfo(tmp_path, 64), 32, proc) == expected


def test_mount_of_a_cgroup_subtree_maps_the_process_path(tmp_path: Path) -> None:
    # Docker without a private cgroup namespace bind-mounts the container's own cgroup.
    mount = tmp_path / "sys" / "fs" / "cgroup"
    _write(mount / "cpu.max", "200000 100000")
    _write(mount / "memory.max", str(4 * cr.GIB))
    proc = _proc_self(
        tmp_path,
        "0::/system.slice/docker-abc.scope\n",
        f"40 30 0:30 /system.slice/docker-abc.scope {mount} ro - cgroup2 cgroup2 rw\n",
    )

    assert cr.detect(tmp_path / "unused", _meminfo(tmp_path, 64), 32, proc) == (2, 4.0)


def test_mount_point_with_escaped_space(tmp_path: Path) -> None:
    mount = tmp_path / "cg root"
    _write(mount / "cpu.max", "100000 100000")
    escaped = str(mount).replace(" ", "\\040")
    proc = _proc_self(tmp_path, "0::/\n", f"35 25 0:30 / {escaped} rw - cgroup2 cgroup2 rw\n")

    assert cr.detect(tmp_path / "unused", _meminfo(tmp_path, 64), 32, proc) == (1, 64.0)


def test_unknown_memory_falls_back_to_low_profile(tmp_path: Path) -> None:
    cpus, memory_gib = cr.detect(
        tmp_path / "none", tmp_path / "missing", cpu_count=32, proc_self=tmp_path / "noproc"
    )

    assert cr.classify(cpus, memory_gib) == "low"
