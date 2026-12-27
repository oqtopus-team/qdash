"""verify_qdash_app_dist.py refuses a qdash-app wheel, sdist, or METADATA that must not ship.

The publish workflow runs the script on real builds; these tests pin what each check refuses
with small synthetic inputs, so a weakened check fails here instead of passing a bad release.
"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import signal
import subprocess
import sys
import tarfile
import time
import zipfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable
    from types import ModuleType

ROOT = Path(__file__).resolve().parents[2]
VERSION = "1.2.3b4"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "verify_qdash_app_dist", ROOT / "scripts/verify_qdash_app_dist.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # dataclasses resolve the module through sys.modules while building the class.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


verify = _load()

GOOD_ENTRIES = [
    "qdash/web/index.html",
    "qdash/web/assets/index-abc.js",
    "qdash/_resources/config/agent/chat.yaml",
    "qdash/_resources/config/app/settings.yaml",
    "qdash/_resources/config/app/plugins.yaml",
    "qdash/_resources/caddy/Caddyfile",
    "qdash/_resources/caddy/Caddyfile.common",
    "qdash/_resources/config/domain/topologies/square.yaml",
    "qdash/cli/main.py",
    "qdash/runtime/binaries/caddy.py",
    "qdash/runtime/local/runner.py",
    "qdash/runtime/server.py",
    "qdash/agent/service.py",
]
GOOD_METADATA = f"""Metadata-Version: 2.4
Name: qdash-app
Version: {VERSION}
Requires-Dist: fastapi>=0.165.2
Requires-Dist: qdash-sdk
Requires-Dist: qdash-qubex; extra == 'qubex'
"""
GOOD_ENTRY_POINTS = """[console_scripts]
qdash = qdash.cli.main:entrypoint
qdash-app = qdash.cli.main:entrypoint
"""


def test_a_complete_wheel_passes() -> None:
    assert verify.wheel_problems(GOOD_ENTRIES) == []


@pytest.mark.parametrize(
    ("entry", "problem"),
    [
        ("qdash/__init__.py", "namespace package"),
        ("qdash/web/assets/index-abc.js.map", "source map"),
        ("qdash/web/.env", "environment file"),
        ("qdash/web/.env.local", "environment file"),
        ("qdash/web/node_modules/pkg/index.js", "node_modules"),
        ("qdash/_resources/config/qubex-config/chip.yaml", "deployment configuration"),
        ("qdash/_resources/config/caddy/Caddyfile", "deployment configuration"),
        ("qdash/_resources/config/agent/profiles/lab/chat.yaml", "deployment configuration"),
        ("qdash_demo_emulator/plugin.py", "plugin package"),
        ("qdash_qubex_emulator/plugin.py", "plugin package"),
        ("qdash_qubex/plugin.py", "plugin package"),
    ],
)
def test_a_wheel_with_a_forbidden_file_fails(entry: str, problem: str) -> None:
    problems = verify.wheel_problems([*GOOD_ENTRIES, entry])
    assert any(problem in message for message in problems), problems


@pytest.mark.parametrize(
    "missing",
    [
        "qdash/web/index.html",
        "qdash/web/assets/index-abc.js",
        "qdash/cli/main.py",
        "qdash/runtime/binaries/caddy.py",
        "qdash/runtime/local/runner.py",
        "qdash/runtime/server.py",
    ],
)
def test_a_wheel_without_a_bundled_resource_fails(missing: str) -> None:
    assert verify.wheel_problems([entry for entry in GOOD_ENTRIES if entry != missing])


def test_publishable_metadata_passes() -> None:
    assert verify.metadata_problems(GOOD_METADATA, VERSION) == []


@pytest.mark.parametrize(
    "requirement",
    [
        "qdash-sdk @ file:///work/sdks/python",
        "qubex @ git+https://github.com/amachino/qubex.git@v1",
        "pkg @ https://example.com/pkg-1.0.tar.gz",
        "git+https://github.com/example/pkg.git",
    ],
)
def test_metadata_with_a_direct_reference_fails(requirement: str) -> None:
    text = GOOD_METADATA + f"Requires-Dist: {requirement}\n"
    problems = verify.metadata_problems(text, VERSION)
    assert problems == [f"Requires-Dist is not publishable: {requirement}"]


def test_metadata_must_name_qdash_app_and_the_built_version() -> None:
    text = GOOD_METADATA.replace("Name: qdash-app", "Name: qdash")
    assert verify.metadata_problems(text, "9.9.9") == [
        "Name is 'qdash', not 'qdash-app'",
        f"Version is '{VERSION}', not '9.9.9'",
    ]


def test_both_commands_are_entry_points() -> None:
    assert verify.entry_point_problems(GOOD_ENTRY_POINTS) == []
    without_alias = GOOD_ENTRY_POINTS.replace("qdash-app = qdash.cli.main:entrypoint\n", "")
    assert verify.entry_point_problems(without_alias) == [
        "entry point missing: qdash-app = qdash.cli.main:entrypoint"
    ]


def test_sdist_must_carry_the_ui_build_and_no_ui_sources() -> None:
    good = ["pyproject.toml", "hatch_build.py", "PKG-INFO", "ui/dist/index.html", "config/app/x"]
    assert verify.sdist_problems(good) == []
    assert verify.sdist_problems([*good, "ui/src/main.tsx"]) == [
        "ships UI sources: ui/src/main.tsx"
    ]
    assert verify.sdist_problems([name for name in good if not name.startswith("ui/")]) == [
        "missing ui/dist/index.html"
    ]


def _wheel(path: Path, entries: list[str], metadata: str = GOOD_METADATA) -> Path:
    dist_info = f"qdash_app-{VERSION}.dist-info"
    with zipfile.ZipFile(path, "w") as wheel:
        for entry in entries:
            wheel.writestr(entry, "")
        wheel.writestr(f"{dist_info}/METADATA", metadata)
        wheel.writestr(f"{dist_info}/entry_points.txt", GOOD_ENTRY_POINTS)
    return path


def test_check_wheel_reads_the_archive(tmp_path: Path) -> None:
    wheel = _wheel(tmp_path / verify.wheel_name(VERSION), GOOD_ENTRIES)
    assert verify.check_wheel(wheel, VERSION) == sorted(GOOD_ENTRIES)
    bad = _wheel(tmp_path / "bad.whl", [*GOOD_ENTRIES, "qdash/__init__.py"])
    with pytest.raises(verify.VerificationError, match="namespace package"):
        verify.check_wheel(bad, VERSION)


def test_check_sdist_reads_the_archive(tmp_path: Path) -> None:
    root = f"qdash_app-{VERSION}"
    files = {
        "pyproject.toml": "",
        "hatch_build.py": "",
        "ui/dist/index.html": "",
        "config/app/settings.yaml": "",
        "PKG-INFO": GOOD_METADATA,
    }
    sdist = tmp_path / verify.sdist_name(VERSION)
    with tarfile.open(sdist, "w:gz") as archive:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(f"{root}/{name}")
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    verify.check_sdist(sdist, VERSION)
    with pytest.raises(verify.VerificationError, match="members outside"):
        verify.check_sdist(sdist, "0.0.1")


def test_the_smoke_environment_drops_qdash_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("QDASH_HOME", "MONGO_PORT", "PREFECT_API_URL", "VIRTUAL_ENV", "API_PORT"):
        monkeypatch.setenv(name, "leak")
    monkeypatch.setenv("XDG_CACHE_HOME", "/cache")
    env = verify.clean_env(tmp_path)
    assert not {"QDASH_HOME", "MONGO_PORT", "PREFECT_API_URL", "VIRTUAL_ENV", "API_PORT"} & set(env)
    assert env["XDG_DATA_HOME"] == str(tmp_path / "xdg_data_home")
    assert env["XDG_CACHE_HOME"] == "/cache", "the mongod download cache is reused"


FAKE_QDASH = """#!{python}
import json, os, subprocess, sys, time
from pathlib import Path

# `qdash server start` that records one service in its own session, then exits as a crashed
# supervisor would; `qdash server stop` fails, so the cleanup must kill the service itself.
if sys.argv[1:3] != ["server", "start"]:
    sys.exit(1)
home = Path(sys.argv[sys.argv.index("--home") + 1])
service = subprocess.Popen(
    [sys.executable, "-c", "import time; time.sleep(120)"], start_new_session=True
)
(home / "run").mkdir(parents=True)
state = {{"supervisor": {{"pid": os.getpid()}}, "services": [{{"pid": service.pid}}]}}
(home / "run" / "server.json").write_text(json.dumps(state))
"""


def _fake_venv(tmp_path: Path):
    script = tmp_path / "venv" / "bin" / "qdash"
    script.parent.mkdir(parents=True)
    script.write_text(FAKE_QDASH.format(python=sys.executable), encoding="utf-8")
    script.chmod(0o755)
    return verify.Venv(tmp_path / "venv")


def _wait_for(condition: Callable[[], bool], timeout: float = 20) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.05)


def _fail_after_the_supervisor_exits(tmp_path: Path, home: Path, seen: list[int]) -> None:
    """Start the fake server, record its service in ``seen``, then fail a smoke check."""
    state_file = home / "run" / "server.json"
    with verify.started_server(
        _fake_venv(tmp_path),
        ["--home", str(home)],
        tmp_path,
        {**os.environ},
        tmp_path / "log",
        lambda: [home],
    ) as server:
        _wait_for(lambda: state_file.is_file() and server.poll() is not None)
        seen.extend(verify.recorded_pids(state_file, services_only=True))
        assert verify.alive(seen[0])
        raise verify.VerificationError("smoke check failed")


def test_a_failed_run_stops_services_its_exited_supervisor_left(tmp_path: Path) -> None:
    seen: list[int] = []
    with pytest.raises(verify.VerificationError, match="smoke check failed"):
        _fail_after_the_supervisor_exits(tmp_path, tmp_path / "home", seen)
    (service_pid,) = seen
    _wait_for(lambda: not verify.alive(service_pid))


def test_leftover_cleanup_kills_a_recorded_service_of_a_killed_supervisor(tmp_path: Path) -> None:
    supervisor = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    service = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(120)"], start_new_session=True
    )
    supervisor.kill()
    supervisor.wait()
    (tmp_path / "run").mkdir()
    state = {"supervisor": {"pid": supervisor.pid}, "services": [{"pid": service.pid}]}
    (tmp_path / "run" / "server.json").write_text(json.dumps(state), encoding="utf-8")
    try:
        killed = verify.stop_leftover_services(
            "/usr/bin/false", tmp_path, tmp_path, dict(os.environ), grace=0.5
        )
        assert killed == [service.pid]
        assert service.wait(timeout=10) == -signal.SIGTERM
    finally:
        if service.poll() is None:
            service.kill()
            service.wait()


def test_leftover_cleanup_without_a_recorded_instance_does_nothing(tmp_path: Path) -> None:
    assert verify.stop_leftover_services("/usr/bin/false", tmp_path, tmp_path, {}) == []


def test_the_demo_refusal_matches_the_command(monkeypatch: pytest.MonkeyPatch) -> None:
    from qdash.runtime import bootstrap

    monkeypatch.setattr("qdash.common.plugins.iter_backend_specs", tuple)
    problem = bootstrap.demo_backend_problem()

    assert problem is not None
    assert problem.startswith(verify.DEMO_REFUSAL)


FAKE_DEMO = """#!{python}
import json, os, subprocess, sys, tempfile, time
from pathlib import Path

# `qdash server start --ephemeral --demo` as {mode}: refuse, or start a detached service in its
# own session, record it in an ephemeral home like the real supervisor, then exit or hang.
mode = "{mode}"
if mode == "refuse":
    sys.stderr.write("qdash: error: {refusal}); it is not installed\\n")
    sys.exit({returncode})
if sys.argv[1:3] != ["server", "start"]:
    sys.exit(1)
home = Path(tempfile.mkdtemp(prefix="qdash-ephemeral-"))
service = subprocess.Popen(
    [sys.executable, "-c", "import time; time.sleep(120)"], start_new_session=True
)
(home / "run").mkdir(parents=True)
state = {{"supervisor": {{"pid": os.getpid()}}, "services": [{{"pid": service.pid}}]}}
(home / "run" / "server.json").write_text(json.dumps(state))
Path(os.environ["SERVICE_PID_FILE"]).write_text(str(service.pid))
print("QDash is running", flush=True)
if mode == "hang":
    time.sleep(120)
"""


def _demo_venv(tmp_path: Path, mode: str, returncode: int = 1) -> Any:
    script = tmp_path / "venv" / "bin" / "qdash"
    script.parent.mkdir(parents=True)
    script.write_text(
        FAKE_DEMO.format(
            python=sys.executable, mode=mode, refusal=verify.DEMO_REFUSAL, returncode=returncode
        ),
        encoding="utf-8",
    )
    script.chmod(0o755)
    return verify.Venv(tmp_path / "venv")


@pytest.mark.parametrize("returncode", [1, 2])
def test_demo_without_the_emulator_must_fail_with_guidance(tmp_path: Path, returncode: int) -> None:
    venv = _demo_venv(tmp_path, "refuse", returncode)
    verify.smoke_demo_requires_the_emulator(venv, tmp_path, {**os.environ})


@pytest.mark.parametrize(
    ("mode", "message"), [("start", "exited 0"), ("hang", "still running after 1s")]
)
def test_a_demo_that_starts_is_a_failure_and_leaves_no_service(
    tmp_path: Path, mode: str, message: str
) -> None:
    pid_file = tmp_path / "service.pid"
    env = {**os.environ, "SERVICE_PID_FILE": str(pid_file)}

    with pytest.raises(verify.VerificationError, match=message):
        verify.smoke_demo_requires_the_emulator(
            _demo_venv(tmp_path, mode), tmp_path, env, timeout=1
        )

    service = int(pid_file.read_text())
    _wait_for(lambda: not verify.alive(service))


def _real_status(tmp_path: Path, *, ui: bool, supervisor_alive: bool = True) -> tuple[int, str]:
    """``qdash server status`` as the runtime prints it for a recorded instance."""
    from qdash.runtime import console as ui_console
    from qdash.runtime.instance import InstanceLayout, InstanceState, write_state
    from qdash.runtime.local.runner import server_status
    from qdash.runtime.processes import ProcessRecord, process_started

    pid = os.getpid()
    alive = ProcessRecord("QDash API/UI", pid, process_started(pid), "http://127.0.0.1:36417")
    layout = InstanceLayout(tmp_path / "home")
    layout.create()
    supervisor = (
        ProcessRecord("Supervisor", pid, process_started(pid))
        if supervisor_alive
        else ProcessRecord("Supervisor", 2**22 + 7, "gone")
    )
    write_state(
        layout.state_file,
        InstanceState(
            mode="local ephemeral",
            home=str(layout.home),
            ephemeral=True,
            started_at=time.time(),
            supervisor=supervisor,
            services=[alive],
            ui=ui,
        ),
    )
    stream = io.StringIO()
    code = server_status(layout.home, ui_console.make_console(stream, colour=False))
    return code, stream.getvalue()


def test_status_check_accepts_the_real_status_table(tmp_path: Path) -> None:
    code, text = _real_status(tmp_path, ui=True)

    assert code == 0
    assert verify.status_problems(text) == []


def test_status_check_needs_the_web_ui_row(tmp_path: Path) -> None:
    _code, text = _real_status(tmp_path, ui=False)

    assert verify.status_problems(text) == ["no running Web UI row"]


def test_status_check_refuses_a_stale_instance(tmp_path: Path) -> None:
    _code, text = _real_status(tmp_path, ui=True, supervisor_alive=False)

    assert "no 'QDash is running' title" in verify.status_problems(text)


def test_check_status_reports_the_missing_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _code, text = _real_status(tmp_path, ui=False)
    monkeypatch.setattr(
        verify, "run", lambda *_a, **_k: subprocess.CompletedProcess([], 0, text, "")
    )

    with pytest.raises(verify.VerificationError, match="no running Web UI row"):
        verify.check_status("qdash", tmp_path / "home", tmp_path, {})
