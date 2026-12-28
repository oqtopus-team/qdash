"""One public port for one instance, whatever home it has.

``tests/infra/test_caddy_proxy.py`` races two real Caddys for one port.
"""

from __future__ import annotations

import io
import os
import stat
import subprocess
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from qdash.runtime import console
from qdash.runtime.instance import InstanceLayout
from qdash.runtime.local import caddy as local_caddy
from qdash.runtime.local import plan as local_plan
from qdash.runtime.local import ports as local_ports
from qdash.runtime.local import runner as local
from qdash.runtime.local.caddy import CADDY_SERVICE, ProxyPlan
from qdash.runtime.local.mongo import MongoCredentials
from qdash.runtime.local.plan import Plan
from qdash.runtime.local.ports import Ports
from qdash.runtime.local.runner import LocalOptions
from qdash.runtime.port_lock import (
    LockDirectoryError,
    PortLock,
    PortReservedError,
    locks_dir,
    port_reserved,
)
from qdash.runtime.processes import free_port
from qdash.runtime.server import ServerOptions
from qdash.runtime.supervisor import ServiceSpec, StartupError


def _plan(home: Path, port: int) -> Plan:
    layout = InstanceLayout(home)
    layout.create()
    return Plan(
        layout=layout,
        ports=Ports(api=port, prefect=free_port(), mongo=free_port(), api_internal=free_port()),
        mongod=Path("/opt/mongodb/bin/mongod"),
        mongod_version="9.0.8",
        credentials=MongoCredentials("qdash-local", "not-a-real-password"),
        ui_dir=None,
        proxy=ProxyPlan(Path("/opt/caddy"), "2.11.9", Path("/caddy/Caddyfile")),
    )


def _caddy(plan: Plan) -> ServiceSpec:
    steps = local_plan.build_steps(plan, ServerOptions(ui=False), LocalOptions())
    return next(s for s in steps if s.name == CADDY_SERVICE and isinstance(s, ServiceSpec))


@pytest.mark.parametrize("dev", [False, True])
def test_a_second_home_cannot_prepare_caddy_on_the_same_port(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dev: bool
) -> None:
    """Both would find the port free, since neither Caddy listens yet.

    No directory of the two environments is the same.
    """
    port = free_port()
    specs = []
    for name in ("a", "b"):
        for variable in ("HOME", "XDG_CACHE_HOME", "XDG_RUNTIME_DIR", "TMPDIR"):
            monkeypatch.setenv(variable, str(tmp_path / f"{variable}-{name}"))
        plan = _plan(tmp_path / name, port)
        if dev:
            vite = replace(plan.ports, ui_dev=free_port())
            plan = replace(plan, ports=vite, ui_checkout=tmp_path / "checkout")
        specs.append(_caddy(plan))
    first, second = specs
    assert ("QDASH_UI_UPSTREAM" in first.env) is dev
    assert first.before_start is not None
    assert second.before_start is not None
    first.before_start()
    with pytest.raises(PortReservedError, match=f"port {port} is already in use by another qdash"):
        second.before_start()
    assert not (tmp_path / "b" / "run" / "runtime-config.js").exists()


def test_the_reservation_is_shared_by_processes_and_ends_with_them() -> None:
    port = free_port()
    script = (
        "import sys; from qdash.runtime.port_lock import PortLock; "
        "from pathlib import Path; "
        f"lock = PortLock({port}, Path({str(locks_dir())!r})); lock.acquire(); print('held', flush=True); sys.stdin.read()"
    )
    with subprocess.Popen(  # noqa: S603 - this interpreter, fixed script
        [sys.executable, "-c", script], stdin=subprocess.PIPE, stdout=subprocess.PIPE
    ) as other:
        assert other.stdout is not None
        assert other.stdout.readline() == b"held\n"
        assert port_reserved(port)
        with pytest.raises(PortReservedError):
            PortLock(port).acquire()
        other.kill()  # SIGKILL: nothing releases the lock but the system
        other.wait(10)
    assert not port_reserved(port)
    with PortLock(port) as lock:
        lock.acquire()  # the holder may ask again, as Caddy's before_start does
        assert port_reserved(port)
    assert not port_reserved(port)


def test_the_lock_directory_depends_on_the_user_alone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.undo()  # the real parent directory, which this test only names
    before = locks_dir()
    assert before == Path(f"/tmp/qdash-port-locks-{os.geteuid()}")
    for variable in ("HOME", "XDG_CACHE_HOME", "XDG_RUNTIME_DIR", "TMPDIR", "QDASH_HOME"):
        monkeypatch.setenv(variable, str(tmp_path))
    monkeypatch.setattr(tempfile, "tempdir", None)
    assert locks_dir() == before


def test_the_lock_directory_is_created_private() -> None:
    with PortLock(free_port()):
        status = locks_dir().lstat()
    assert stat.S_ISDIR(status.st_mode)
    assert stat.S_IMODE(status.st_mode) == 0o700


def test_a_directory_another_user_could_control_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    port = free_port()

    def refused(directory: Path, reason: str) -> None:
        with pytest.raises(LockDirectoryError, match=reason):
            PortLock(port, directory).acquire()
        assert not port_reserved(port, directory)

    target = tmp_path / "target"
    target.mkdir(mode=0o700)
    link = tmp_path / "link"
    link.symlink_to(target)
    refused(link, "is not a directory")
    dangling = tmp_path / "dangling"
    dangling.symlink_to(tmp_path / "missing")
    refused(dangling, "is not a directory")
    (tmp_path / "file").touch()
    refused(tmp_path / "file", "is not a directory")
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o770)
    refused(shared, "does not have mode 0700")
    refused(tmp_path / "no" / "parent", "could not reserve port")
    assert list(target.iterdir()) == list(shared.iterdir()) == []

    owner = os.geteuid()
    monkeypatch.setattr(os, "geteuid", lambda: owner + 1)
    refused(target, "belongs to another user")


@pytest.fixture
def seen(monkeypatch: pytest.MonkeyPatch) -> list[tuple[int, bool]]:
    """Stop each start at ``prepare``; record its public port and whether it was reserved."""
    calls: list[tuple[int, bool]] = []

    def prepare(*args: Any, **_kwargs: Any) -> Plan:
        port = args[3].api
        calls.append((port, port_reserved(port)))
        raise StartupError("stopped by the test")

    monkeypatch.setattr(local, "prepare", prepare)
    for name in ("API_PORT", "UI_DEV_PORT"):
        monkeypatch.delenv(name, raising=False)
    return calls


def _run(home: Path, port: int | None, *, proxy: bool = True) -> tuple[int, str]:
    stream = io.StringIO()
    status = local.run_local_server(
        ServerOptions(ui=False, port=port),
        LocalOptions(home=home, proxy=proxy),
        console.make_console(stream, colour=False),
        stop_event=threading.Event(),
    )
    return status, " ".join(stream.getvalue().split())


def test_the_port_is_reserved_before_the_first_check_and_released_at_the_end(
    tmp_path: Path, seen: list[tuple[int, bool]]
) -> None:
    port = free_port()
    assert _run(tmp_path / "home", port)[0] == 1
    assert seen == [(port, True)]
    assert not port_reserved(port)

    assert _run(tmp_path / "home", port, proxy=False)[0] == 1
    assert seen[1:] == [(port, True)], "an instance without Caddy reserves its ports too"


def test_a_port_reserved_by_a_starting_instance_is_busy(
    tmp_path: Path, seen: list[tuple[int, bool]], monkeypatch: pytest.MonkeyPatch
) -> None:
    port = free_port()
    monkeypatch.setattr(local_ports, "DEFAULT_API_PORT", port)
    with PortLock(port):
        status, output = _run(tmp_path / "home", port)
        assert status == 1
        assert f"port {port} is already in use by another qdash server" in output
        assert seen == [], "an explicit port fails before anything is resolved"

        _run(tmp_path / "home", None)
    assert seen[0][0] != port, "a default port moves on instead"


@pytest.fixture
def _lost_race(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every port looks free until it is reserved, as when two instances check together."""
    monkeypatch.setattr(local_ports, "port_reserved", lambda _port: False)


@pytest.mark.usefixtures("_lost_race")
@pytest.mark.parametrize("name", ["api", "prefect", "mongo", "api_internal"])
def test_a_default_port_lost_after_the_check_moves_on(name: str) -> None:
    ports = Ports(*(free_port() for _ in range(3)), api_internal=free_port())
    lost = ports.by_name()[name]
    with PortLock(lost), local_ports.reserve_ports(ports, set()) as (moved, notices, api_lock):
        # The next free port may be the default of a later service, which then moves too.
        assert lost not in moved.by_name().values()
        assert len(set(moved.by_name().values())) == 4
        assert notices[0] == (
            f"Port {lost} for {local_ports.PORT_NAMES[name]} is in use; "
            f"using {moved.by_name()[name]} instead."
        )
        assert api_lock.port == moved.api
        assert all(port_reserved(port) for port in moved.by_name().values())
    assert not any(port_reserved(port) for port in moved.by_name().values())


@pytest.mark.usefixtures("_lost_race")
def test_a_port_the_last_selection_dropped_is_released(monkeypatch: pytest.MonkeyPatch) -> None:
    """35000 is busy for the first selection only; losing 36000 then runs a second one."""
    busy_once = {35000}

    def port_in_use(port: int) -> bool:
        if port in busy_once:
            busy_once.remove(port)
            return True
        return False

    monkeypatch.setattr(local_ports, "port_in_use", port_in_use)
    defaults = Ports(api=35000, prefect=36000, mongo=37000)
    with PortLock(36000), local_ports.reserve_ports(defaults, set()) as (ports, _notices, api_lock):
        assert ports == Ports(api=35000, prefect=36001, mongo=37000)
        assert api_lock.port == 35000
        assert not port_reserved(35001), "the first selection's stand-in for 35000"
        with local_ports.reserve_ports(Ports(35001, 38000, 39000), {"api"}) as (other, _, _):
            assert other.api == 35001
        assert all(port_reserved(port) for port in ports.by_name().values())


@pytest.mark.usefixtures("_lost_race")
def test_an_explicit_port_lost_after_the_check_fails_and_releases_the_others() -> None:
    ports = Ports(free_port(), free_port(), free_port())
    with (
        PortLock(ports.mongo),
        pytest.raises(PortReservedError, match=f"port {ports.mongo} "),
        local_ports.reserve_ports(ports, {"mongo"}),
    ):
        pytest.fail("the block must not run")
    assert not any(port_reserved(port) for port in ports.by_name().values())


@pytest.mark.usefixtures("_lost_race")
def test_a_start_that_loses_the_default_port_uses_the_next(
    tmp_path: Path, seen: list[tuple[int, bool]], monkeypatch: pytest.MonkeyPatch
) -> None:
    port = free_port()
    monkeypatch.setattr(local_ports, "DEFAULT_API_PORT", port)
    with PortLock(port):
        _status, output = _run(tmp_path / "home", None)
    assert seen[0][0] != port
    assert f"Port {port} for QDash API/UI is in use; using {seen[0][0]} instead." in output


def test_instances_that_choose_together_get_different_ports(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both read the defaults as free before either reserves one."""
    defaults = Ports(free_port(), free_port(), free_port())
    checked = threading.Barrier(2, timeout=10)
    original = local_ports.avoid_busy_defaults
    first_choice = threading.local()

    def together(*args: Any, **kwargs: Any) -> Any:
        result = original(*args, **kwargs)
        if not hasattr(first_choice, "made"):
            first_choice.made = True
            checked.wait()
        return result

    monkeypatch.setattr(local_ports, "avoid_busy_defaults", together)
    done = threading.Barrier(2, timeout=30)

    def start() -> set[int]:
        with local_ports.reserve_ports(defaults, set()) as (ports, _notices, _lock):
            done.wait()  # both hold their ports at the same time
            return set(ports.by_name().values())

    with ThreadPoolExecutor(2) as pool:
        first, second = (pool.submit(start) for _ in range(2))
        assert first.result(30).isdisjoint(second.result(30))


def test_build_steps_uses_the_reservation_of_the_run(tmp_path: Path) -> None:
    port = free_port()
    with PortLock(port) as lock:
        spec = _caddy(replace(_plan(tmp_path / "home", port), port_lock=lock))
        assert spec.before_start is not None
        spec.before_start()


@pytest.mark.parametrize("ours", [True, False])
def test_readiness_refuses_another_instance_on_the_port(
    monkeypatch: pytest.MonkeyPatch, ours: bool
) -> None:
    import httpx

    # Linux gives each connection to either Caddy, so one foreign answer is enough.
    answers = iter(["mine"] * 5 + ["mine" if ours else "theirs"] * 3)
    monkeypatch.setattr(httpx, "get", lambda *_a, **_k: httpx.Response(200, text=next(answers)))
    check = local_caddy.caddy_ready(lambda: True, "http://127.0.0.1:1/runtime-config.js", "mine")
    if ours:
        assert check() is True
    else:
        with pytest.raises(StartupError, match="another server answers at"):
            check()
