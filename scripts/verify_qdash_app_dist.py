"""Verify a built ``qdash-app`` release and smoke-test it in a clean virtual environment.

``qdash-app`` is the PyPI distribution of the QDash server until the ``qdash`` name is
available; the import package and the primary command stay ``qdash``. The publish workflow
(``.github/workflows/publish-qdash-app.yml``) runs both subcommands, and they run the same way
on a developer machine after a local build::

    bun install --frozen-lockfile && bun run --cwd ui build
    QDASH_REQUIRE_UI_BUILD=1 SETUPTOOLS_SCM_PRETEND_VERSION=1.2.3 uv build --out-dir dist
    SETUPTOOLS_SCM_PRETEND_VERSION=1.2.3 uv build --wheel --package qdash-sdk --out-dir local-deps
    SETUPTOOLS_SCM_PRETEND_VERSION=1.2.3 uv build --wheel --package qdash-plugin-sdk \\
        --out-dir local-deps
    python scripts/verify_qdash_app_dist.py artifacts --dist dist --version 1.2.3
    python scripts/verify_qdash_app_dist.py smoke --dist dist --local-deps local-deps \\
        --version 1.2.3

``artifacts`` checks the wheel and the sdist: the bundled web UI and default configuration;
no ``qdash/__init__.py``, backend plugin packages, source maps, ``.env`` files,
``node_modules``, or deployment-only configuration; publishable ``METADATA``; and a wheel
rebuilt from the sdist with ``QDASH_REQUIRE_UI_BUILD=1`` that carries the same files.

``smoke`` installs the wheel with same-commit ``qdash-sdk`` and ``qdash-plugin-sdk`` wheels in
a fresh virtual environment outside the checkout, without any backend plugin, and checks the
commands. It runs ``qdash server start --ephemeral`` and a persistent ``--home`` instance:
each serves the API, the bundled UI, and Prefect behind Caddy, signs in with the generated
admin, reports ``qdash server status``, and stops with ``qdash server stop``. It then checks that
``qdash server start --ephemeral --demo`` refuses to start without the ``qubex_emulator``
plugin, and uninstalls the distribution. It uses only the standard library and ``uv``.
"""

from __future__ import annotations

import argparse
import contextlib
import email.parser
import http.client
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.parse
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Mapping, Sequence

DISTRIBUTION = "qdash-app"
FILE_PREFIX = "qdash_app"
SDK_WHEELS = ("qdash_sdk", "qdash_plugin_sdk")
COMMANDS = ("qdash", "qdash-app")
ENTRY_POINTS = (
    "qdash = qdash.cli.main:entrypoint",
    "qdash-app = qdash.cli.main:entrypoint",
)

WEB_PREFIX = "qdash/web/"
CONFIG_PREFIX = "qdash/_resources/config/"
REQUIRED_WHEEL_FILES = (
    "qdash/web/index.html",
    "qdash/_resources/config/agent/chat.yaml",
    "qdash/_resources/config/app/settings.yaml",
    "qdash/_resources/config/app/plugins.yaml",
    "qdash/_resources/caddy/Caddyfile",
    "qdash/_resources/caddy/Caddyfile.common",
    "qdash/cli/main.py",
    "qdash/runtime/binaries/caddy.py",
    "qdash/runtime/local/runner.py",
    "qdash/runtime/server.py",
)
REQUIRED_WHEEL_PREFIXES = ("qdash/web/assets/", CONFIG_PREFIX)
PLUGIN_PACKAGES = re.compile(r"qdash_(?:demo_emulator|qubex|qubex_emulator|slack)/")
"""Backend and event plugins, which ship in their own distributions, never in this wheel."""
DEPLOYMENT_CONFIG = ("qubex-config/", "caddy/", "agent/profiles/", "qubex/")
"""Configuration directories that belong to a deployment, never to the wheel."""
FORBIDDEN_REQUIREMENT = re.compile(r"\s@\s|file:|git\+|hg\+|svn\+|bzr\+|https?://", re.IGNORECASE)
"""A direct, VCS, or local reference, which PyPI refuses and a user cannot resolve."""

STATUS_ROWS = (
    ("Web UI", re.compile(r"^\s*Web UI\s+https?://\S+\s+\d+\s+running\s*$", re.MULTILINE)),
    ("API", re.compile(r"^\s*API\s+https?://\S+/api\s+\d+\s+running\s*$", re.MULTILINE)),
)
DEMO_REFUSAL = "--demo requires the qubex_emulator plugin (install qdash-app[emulator]"
"""What ``qdash server start --demo`` prints without the emulator plugin."""
ISOLATED_ENV_PREFIXES = ("QDASH_", "MONGO_", "PREFECT_", "UV_PROJECT", "CALIB_DATA")
ISOLATED_ENV_NAMES = frozenset(
    {"API_PORT", "DEFAULT_BACKEND", "VIRTUAL_ENV", "PYTHONPATH", "PYTHONHOME", "CONDA_PREFIX"}
)


class VerificationError(RuntimeError):
    """A built artifact or the installed distribution failed a check."""


def say(message: str) -> None:
    """Report one progress line."""
    sys.stdout.write(f"[verify-qdash-app] {message}\n")
    sys.stdout.flush()


def require(condition: object, message: str) -> None:
    """Raise :class:`VerificationError` with ``message`` unless ``condition`` holds."""
    if not condition:
        raise VerificationError(message)


def wheel_name(version: str) -> str:
    return f"{FILE_PREFIX}-{version}-py3-none-any.whl"


def sdist_name(version: str) -> str:
    return f"{FILE_PREFIX}-{version}.tar.gz"


def wheel_problems(entries: Sequence[str]) -> list[str]:
    """What is missing from, or must not be in, the files of a ``qdash-app`` wheel."""
    names = set(entries)
    problems = [f"missing {name}" for name in REQUIRED_WHEEL_FILES if name not in names]
    problems += [
        f"nothing under {prefix}"
        for prefix in REQUIRED_WHEEL_PREFIXES
        if not any(entry.startswith(prefix) for entry in entries)
    ]
    if "qdash/__init__.py" in names:
        problems.append("ships qdash/__init__.py; qdash is a namespace package")
    for entry in entries:
        parts = entry.split("/")
        base = parts[-1]
        if base.endswith(".map"):
            problems.append(f"ships a source map: {entry}")
        if base == ".env" or base.startswith(".env."):
            problems.append(f"ships an environment file: {entry}")
        if "node_modules" in parts:
            problems.append(f"ships node_modules: {entry}")
        if PLUGIN_PACKAGES.match(entry):
            problems.append(f"ships a plugin package: {entry}")
        if entry.startswith(CONFIG_PREFIX):
            if entry.removeprefix(CONFIG_PREFIX).startswith(DEPLOYMENT_CONFIG):
                problems.append(f"ships deployment configuration: {entry}")
    return problems


def metadata_problems(text: str, version: str) -> list[str]:
    """What is wrong with the ``METADATA`` or ``PKG-INFO`` of a ``qdash-app`` release."""
    message = email.parser.Parser().parsestr(text)
    problems = []
    if message.get("Name") != DISTRIBUTION:
        problems.append(f"Name is {message.get('Name')!r}, not {DISTRIBUTION!r}")
    if message.get("Version") != version:
        problems.append(f"Version is {message.get('Version')!r}, not {version!r}")
    requirements = message.get_all("Requires-Dist") or []
    if not requirements:
        problems.append("declares no Requires-Dist")
    problems += [
        f"Requires-Dist is not publishable: {requirement}"
        for requirement in requirements
        if FORBIDDEN_REQUIREMENT.search(requirement)
    ]
    return problems


def entry_point_problems(text: str) -> list[str]:
    lines = {line.strip() for line in text.splitlines()}
    return [f"entry point missing: {entry}" for entry in ENTRY_POINTS if entry not in lines]


def sdist_problems(entries: Sequence[str]) -> list[str]:
    """Problems with sdist member names given without their ``<name>-<version>/`` root."""
    names = set(entries)
    required = ("pyproject.toml", "hatch_build.py", "PKG-INFO", "ui/dist/index.html")
    problems = [f"missing {name}" for name in required if name not in names]
    if not any(entry.startswith("config/app/") for entry in entries):
        problems.append("nothing under config/app/")
    if "src/qdash/__init__.py" in names:
        problems.append("ships src/qdash/__init__.py")
    for entry in entries:
        parts = entry.split("/")
        if "node_modules" in parts or parts[-1].endswith(".map") or parts[-1] == ".env":
            problems.append(f"ships a file that must stay out: {entry}")
        if parts[0] == "ui" and parts[1:2] != ["dist"] and len(parts) > 1:
            problems.append(f"ships UI sources: {entry}")
    return problems


def _wheel_text(wheel: zipfile.ZipFile, version: str, name: str) -> str:
    return wheel.read(f"{FILE_PREFIX}-{version}.dist-info/{name}").decode("utf-8")


def check_wheel(path: Path, version: str) -> list[str]:
    """Check one wheel; return its non-metadata entries for comparison."""
    require(path.is_file(), f"{path} does not exist")
    with zipfile.ZipFile(path) as wheel:
        entries = wheel.namelist()
        problems = wheel_problems(entries)
        problems += metadata_problems(_wheel_text(wheel, version, "METADATA"), version)
        problems += entry_point_problems(_wheel_text(wheel, version, "entry_points.txt"))
    require(not problems, f"{path.name}:\n  " + "\n  ".join(problems))
    return sorted(entry for entry in entries if ".dist-info/" not in entry)


def check_sdist(path: Path, version: str) -> None:
    require(path.is_file(), f"{path} does not exist")
    root = f"{FILE_PREFIX}-{version}/"
    with tarfile.open(path) as sdist:
        names = sdist.getnames()
        outside = [name for name in names if not (name + "/").startswith(root)]
        require(not outside, f"{path.name} has members outside {root}: {outside[:5]}")
        entries = [name.removeprefix(root) for name in names if name.startswith(root)]
        member = sdist.extractfile(root + "PKG-INFO")
        if member is None:
            raise VerificationError(f"{path.name} has no PKG-INFO")
        pkg_info = member.read().decode("utf-8")
    problems = sdist_problems(entries) + metadata_problems(pkg_info, version)
    require(not problems, f"{path.name}:\n  " + "\n  ".join(problems))


def uv_executable() -> str:
    uv = shutil.which("uv")
    require(uv is not None, "uv is required on PATH")
    return str(uv)


def run(
    args: Sequence[str],
    *,
    cwd: Path,
    env: Mapping[str, str] | None = None,
    check: bool = True,
    timeout: float = 900,
) -> subprocess.CompletedProcess[str]:
    """Run a command, capturing its output; raise with that output when it fails."""
    result = subprocess.run(
        list(args),
        cwd=cwd,
        env=dict(env) if env is not None else None,
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout,
    )
    if check and result.returncode != 0:
        raise VerificationError(
            f"{' '.join(args)} exited with {result.returncode}\n"
            f"--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}"
        )
    return result


def rebuild_from_sdist(sdist: Path, version: str, work: Path) -> Path:
    """Build a wheel from the sdist alone, as pip does, with the UI build required."""
    out_dir = work / "rebuilt"
    env = {
        **os.environ,
        "QDASH_REQUIRE_UI_BUILD": "1",
        "SETUPTOOLS_SCM_PRETEND_VERSION": version,
    }
    run(
        [uv_executable(), "build", "--wheel", "--out-dir", str(out_dir), str(sdist)],
        cwd=work,
        env=env,
    )
    return out_dir / wheel_name(version)


def verify_artifacts(dist: Path, version: str) -> None:
    """Check the wheel and the sdist in ``dist``, then a wheel rebuilt from the sdist."""
    dist = dist.resolve()
    published = sorted(path.name for path in dist.glob(f"{FILE_PREFIX}-*"))
    expected = sorted([wheel_name(version), sdist_name(version)])
    require(published == expected, f"{dist} must hold exactly {expected}, found {published}")
    wheel_files = check_wheel(dist / wheel_name(version), version)
    say(f"wheel {wheel_name(version)}: {len(wheel_files)} files")
    check_sdist(dist / sdist_name(version), version)
    say(f"sdist {sdist_name(version)}: ok")
    with tempfile.TemporaryDirectory(prefix="qdash-app-rebuild-") as directory:
        rebuilt = rebuild_from_sdist(dist / sdist_name(version), version, Path(directory))
        rebuilt_files = check_wheel(rebuilt, version)
    missing = sorted(set(wheel_files) - set(rebuilt_files))
    extra = sorted(set(rebuilt_files) - set(wheel_files))
    require(
        not missing and not extra,
        f"the wheel rebuilt from the sdist differs: missing {missing[:10]}, extra {extra[:10]}",
    )
    say("wheel rebuilt from the sdist carries the same files")


@dataclass(frozen=True)
class Venv:
    """A virtual environment created for the smoke test."""

    root: Path

    @property
    def python(self) -> Path:
        return self.root / "bin" / "python"

    def command(self, name: str) -> str:
        return str(self.root / "bin" / name)


def clean_env(work: Path) -> dict[str, str]:
    """The caller's environment without QDash settings, with private XDG data and config.

    The mongod download cache (``XDG_CACHE_HOME``) is kept so repeated local runs reuse it.
    """
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in ISOLATED_ENV_NAMES and not key.startswith(ISOLATED_ENV_PREFIXES)
    }
    for name in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME"):
        path = work / name.lower()
        path.mkdir(parents=True, exist_ok=True)
        env[name] = str(path)
    env["NO_COLOR"] = "1"
    return env


def install(work: Path, dist: Path, local_deps: Path, version: str, python: str) -> Venv:
    """Install the wheel with the same-commit SDK wheels into a fresh virtual environment."""
    uv = uv_executable()
    venv = Venv(work / "venv")
    run([uv, "venv", "--python", python, str(venv.root)], cwd=work)
    sdk_wheels = [local_deps / f"{name}-{version}-py3-none-any.whl" for name in SDK_WHEELS]
    for wheel in sdk_wheels:
        require(wheel.is_file(), f"{wheel} does not exist")
    # The SDK wheels are named, not only found, so this commit's versions are installed even
    # where PyPI has a newer release than a beta.
    run(
        [
            uv,
            "pip",
            "install",
            "--python",
            str(venv.python),
            "--find-links",
            str(local_deps),
            str(dist / wheel_name(version)),
            *map(str, sdk_wheels),
        ],
        cwd=work,
    )
    run([uv, "pip", "check", "--python", str(venv.python)], cwd=work)
    listed = json.loads(
        run([uv, "pip", "list", "--python", str(venv.python), "--format", "json"], cwd=work).stdout
    )
    installed = {item["name"]: item["version"] for item in listed}
    for name in (DISTRIBUTION, "qdash-sdk", "qdash-plugin-sdk"):
        require(installed.get(name) == version, f"{name} is {installed.get(name)}, not {version}")
    say(f"installed {DISTRIBUTION}=={version} in {venv.root}; uv pip check passed")
    return venv


def check_commands(venv: Venv, version: str, work: Path, env: Mapping[str, str]) -> None:
    out = run([venv.command("qdash"), "version"], cwd=work, env=env).stdout
    first = out.splitlines()[0].split() if out else []
    require(first == ["QDash", "version:", version], f"qdash version printed {out!r}")
    for command in COMMANDS:
        help_text = run([venv.command(command), "--help"], cwd=work, env=env).stdout
        require("usage: qdash" in help_text, f"{command} --help printed {help_text!r}")
    config_help = run([venv.command("qdash"), "config", "--help"], cwd=work, env=env).stdout
    require("config" in config_help, f"qdash config --help printed {config_help!r}")
    say("qdash version, qdash --help, qdash-app --help, and qdash config --help passed")


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


@dataclass(frozen=True)
class Response:
    status: int
    headers: dict[str, str]
    body: bytes

    def json(self) -> Any:
        return json.loads(self.body)


def request(
    port: int,
    method: str,
    path: str,
    *,
    headers: Mapping[str, str] | None = None,
    body: bytes | None = None,
    timeout: float = 30,
) -> Response:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        connection.request(method, path, body=body, headers=dict(headers or {}))
        reply = connection.getresponse()
        return Response(
            reply.status, {key.lower(): value for key, value in reply.getheaders()}, reply.read()
        )
    finally:
        connection.close()


def wait_for_health(port: int, server: subprocess.Popen[bytes], timeout: float) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        require(server.poll() is None, f"qdash server start exited with {server.returncode}")
        with contextlib.suppress(OSError, http.client.HTTPException):
            if request(port, "GET", "/api/health", timeout=5).status == 200:
                return
        time.sleep(2)
    raise VerificationError(f"/api/health did not answer 200 within {timeout:.0f}s")


def check_web(port: int) -> None:
    """The API health, the bundled UI and an asset, the runtime configuration, and Prefect.

    The last request proves that Caddy serves the instance: without a sign-in, it redirects a
    Prefect page to the login page.
    """
    health = request(port, "GET", "/api/health")
    require(health.status == 200, f"/api/health returned {health.status}")
    index = request(port, "GET", "/")
    require(index.status == 200, f"/ returned {index.status}")
    require("text/html" in index.headers.get("content-type", ""), "/ is not HTML")
    html = index.body.decode("utf-8", "replace")
    asset = re.search(r'(?:src|href)="(/assets/[^"]+)"', html)
    if asset is None:
        raise VerificationError("/ does not reference a bundled asset under /assets/")
    asset_response = request(port, "GET", asset.group(1))
    require(asset_response.status == 200, f"{asset.group(1)} returned {asset_response.status}")
    runtime = request(port, "GET", "/runtime-config.js")
    require(runtime.status == 200, f"/runtime-config.js returned {runtime.status}")
    cache = runtime.headers.get("cache-control", "")
    require("no-store" in cache, f"/runtime-config.js Cache-Control is {cache!r}")
    prefect = request(port, "GET", "/prefect/dashboard", headers={"Accept": "text/html"})
    require(prefect.status == 302, f"/prefect without a sign-in returned {prefect.status}")
    require(prefect.headers.get("location") == "/login", "/prefect did not redirect to /login")
    say("/api/health, the bundled UI, /runtime-config.js, and the /prefect sign-in are served")


def login(port: int, credentials_file: Path) -> dict[str, str]:
    """Sign in as the generated admin; return the headers of an authenticated request."""
    require(credentials_file.is_file(), f"{credentials_file} was not generated")
    mode = credentials_file.stat().st_mode & 0o777
    require(mode == 0o600, f"{credentials_file} has mode {oct(mode)}, not 0o600")
    credentials = json.loads(credentials_file.read_text(encoding="utf-8"))
    form = urllib.parse.urlencode(
        {"username": credentials["username"], "password": credentials["password"]}
    ).encode()
    reply = request(
        port,
        "POST",
        "/api/auth/login",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        body=form,
    )
    require(reply.status == 200, f"login returned {reply.status}: {reply.body[:200]!r}")
    token = reply.json()
    project = token.get("default_project_id")
    require(project, "the generated admin has no default project")
    say(f"signed in as {credentials['username']}")
    return {"Authorization": f"Bearer {token['access_token']}", "X-Project-Id": str(project)}


@contextlib.contextmanager
def started_server(
    venv: Venv,
    args: Sequence[str],
    work: Path,
    env: Mapping[str, str],
    log: Path,
    homes: Callable[[], Sequence[Path]],
) -> Generator[subprocess.Popen[bytes]]:
    """``qdash server start`` in the background; stopped with every service it started.

    The supervisor starts each service in its own session, so killing the supervisor's process
    group leaves them running. On exit, the services still recorded in the ``server.json`` of
    each of ``homes()`` are stopped too, before the caller deletes the work directory.
    """
    with log.open("wb") as output:
        server = subprocess.Popen(
            [venv.command("qdash"), "server", "start", *args],
            cwd=work,
            env=dict(env),
            stdout=output,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    try:
        yield server
    except BaseException:
        say(f"--- {log.name} ---\n{log.read_text(encoding='utf-8', errors='replace')[-6000:]}")
        raise
    finally:
        if server.poll() is None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(server.pid, signal.SIGTERM)
            try:
                server.wait(timeout=90)
            except subprocess.TimeoutExpired:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(server.pid, signal.SIGKILL)
                server.wait()
        for home in homes():
            stop_leftover_services(venv.command("qdash"), home, work, env)


def dump_service_logs(home: Path) -> None:
    for path in sorted((home / "logs").glob("*.log")):
        say(f"--- {path} ---\n{path.read_text(encoding='utf-8', errors='replace')[-4000:]}")


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def recorded_pids(state_file: Path, *, services_only: bool = False) -> list[int]:
    state = json.loads(state_file.read_text(encoding="utf-8"))
    records = [*([] if services_only else [state["supervisor"]]), *state["services"]]
    return [int(record["pid"]) for record in records if record.get("pid")]


def stop_leftover_services(
    qdash: str, home: Path, work: Path, env: Mapping[str, str], grace: float = 30
) -> list[int]:
    """Stop what a failed run left in ``home``; return the service PIDs that had to be killed.

    ``qdash server stop`` stops a recorded instance whose supervisor is gone. Any recorded
    service still alive afterwards gets SIGTERM, then SIGKILL, to its own process group.
    """
    state_file = home / "run" / "server.json"
    try:
        pids = recorded_pids(state_file, services_only=True)
    except (OSError, ValueError, KeyError, TypeError):
        return []
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        subprocess.run(
            [qdash, "server", "stop", "--home", str(home), "--timeout", str(int(grace))],
            cwd=work,
            env=dict(env),
            capture_output=True,
            check=False,
            timeout=grace + 30,
        )
    survivors = [pid for pid in pids if alive(pid)]
    for sig in (signal.SIGTERM, signal.SIGKILL):
        for pid in survivors:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(pid, sig)
        deadline = time.monotonic() + grace
        while any(alive(pid) for pid in survivors) and time.monotonic() < deadline:
            time.sleep(0.2)
    if survivors:
        say(f"killed services left running in {home}: {survivors}")
    return survivors


def stop_server(
    qdash: str,
    home: Path,
    server: subprocess.Popen[bytes],
    work: Path,
    env: Mapping[str, str],
    timeout: float = 180,
) -> int:
    """Run ``qdash server stop`` and return the exit status of ``qdash server start``.

    The supervisor is this script's child, so it is reaped while ``stop`` runs: unreaped,
    its zombie would look alive to ``stop``, which waits for the supervisor to exit.
    """
    stopper = subprocess.Popen(
        [qdash, "server", "stop", "--home", str(home)],
        cwd=work,
        env=dict(env),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    deadline = time.monotonic() + timeout
    while stopper.poll() is None and time.monotonic() < deadline:
        server.poll()
        time.sleep(0.5)
    if stopper.poll() is None:
        stopper.kill()
    output = stopper.communicate()[0].decode("utf-8", "replace")
    require(stopper.returncode == 0, f"qdash server stop exited {stopper.returncode}:\n{output}")
    return server.wait(timeout=timeout)


def status_problems(text: str) -> list[str]:
    """The rows (name, address, PID, state) a running instance with the UI lacks in status."""
    problems = [] if "QDash is running" in text else ["no 'QDash is running' title"]
    return problems + [
        f"no running {name} row" for name, row in STATUS_ROWS if not row.search(text)
    ]


def check_status(qdash: str, home: Path, work: Path, env: Mapping[str, str]) -> None:
    status = run([qdash, "server", "status", "--home", str(home)], cwd=work, env=env, check=False)
    require(status.returncode == 0, f"qdash server status exited {status.returncode}")
    problems = status_problems(status.stdout)
    require(not problems, f"qdash server status: {problems}; it printed {status.stdout!r}")


def check_stopped(code: int, home: Path, pids: Sequence[int]) -> None:
    """``qdash server start`` exited 0 and every process it recorded is gone."""
    require(code == 0, f"qdash server start exited with {code} after qdash server stop")
    require(not (home / "run" / "server.json").exists(), "server.json was kept after stop")
    deadline = time.monotonic() + 30
    while any(alive(pid) for pid in pids) and time.monotonic() < deadline:
        time.sleep(1)
    survivors = [pid for pid in pids if alive(pid)]
    require(not survivors, f"processes survived qdash server stop: {survivors}")


def smoke_ephemeral(venv: Venv, work: Path, env: dict[str, str], timeout: float) -> None:
    """``qdash server start --ephemeral`` serves, signs in, stops, and deletes its home."""
    tmp = work / "ephemeral-tmp"
    tmp.mkdir()
    env = {**env, "TMPDIR": str(tmp)}
    port = free_port()
    log = work / "ephemeral.log"
    qdash = venv.command("qdash")

    def homes() -> list[Path]:
        return list(tmp.glob("qdash-ephemeral-*"))

    # The wheel is checked before its GitHub release, which holds qdash-mcp and
    # qdash-agent-runtime, is published.
    args = ["--ephemeral", "--no-mcp", "--no-agent", "--port", str(port)]
    with started_server(venv, args, work, env, log, homes) as server:
        wait_for_health(port, server, timeout)
        check_web(port)
        (home,) = homes()
        try:
            login(port, home / "config" / "admin-credentials.json")
            check_status(qdash, home, work, env)
            pids = recorded_pids(home / "run" / "server.json")
            code = stop_server(qdash, home, server, work, env)
        except BaseException:
            dump_service_logs(home)
            raise
    check_stopped(code, home, pids)
    require(not homes(), f"the ephemeral home was not deleted: {homes()}")
    say("--ephemeral started, served, reported its status, stopped, and deleted its home")


def smoke_persistent(venv: Venv, work: Path, env: dict[str, str], timeout: float) -> None:
    """A ``--home`` instance: serve, sign in, status, stop, and status after the stop."""
    home = work / "home"
    port, mongo_port, prefect_port = free_port(), free_port(), free_port()
    args = [
        "--home",
        str(home),
        "--no-mcp",
        "--no-agent",
        "--port",
        str(port),
        "--mongo-port",
        str(mongo_port),
        "--prefect-port",
        str(prefect_port),
    ]
    qdash = venv.command("qdash")
    with started_server(venv, args, work, env, work / "server.log", lambda: [home]) as server:
        try:
            wait_for_health(port, server, timeout)
            check_web(port)
            login(port, home / "config" / "admin-credentials.json")
            check_status(qdash, home, work, env)
            pids = recorded_pids(home / "run" / "server.json")
            code = stop_server(qdash, home, server, work, env)
        except BaseException:
            dump_service_logs(home)
            raise
    check_stopped(code, home, pids)
    status = run([qdash, "server", "status", "--home", str(home)], cwd=work, env=env, check=False)
    require(status.returncode == 3, f"qdash server status after stop exited {status.returncode}")
    say("--home started, served, reported its status, and stopped every service")


def smoke_demo_requires_the_emulator(
    venv: Venv, work: Path, env: dict[str, str], timeout: float = 120
) -> None:
    """Without ``qdash-qubex-emulator``, ``--demo`` fails before any service or home exists.

    Should a regression start the instance instead, the probe never leaks it: the supervisor's
    process group and every service recorded under the probe's temporary directory are stopped
    before this returns or raises, as :func:`started_server` does.
    """
    tmp = work / "demo-tmp"
    tmp.mkdir()
    qdash = venv.command("qdash")
    probe_env = {**env, "TMPDIR": str(tmp)}
    log = work / "demo-refusal.log"
    # A file, not a pipe: a service a regression starts would hold a pipe open after the
    # supervisor exits.
    with log.open("wb") as sink:
        probe = subprocess.Popen(
            [qdash, "server", "start", "--ephemeral", "--demo"],
            cwd=work,
            env=probe_env,
            stdout=sink,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    try:
        probe.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        raise VerificationError(
            f"--demo without the emulator was still running after {timeout:.0f}s"
        ) from None
    finally:
        for sig in (signal.SIGTERM, signal.SIGKILL):
            if probe.poll() is not None:
                break
            with contextlib.suppress(ProcessLookupError):
                os.killpg(probe.pid, sig)
            with contextlib.suppress(subprocess.TimeoutExpired):
                probe.wait(timeout=90)
        for home in tmp.glob("qdash-ephemeral-*"):
            stop_leftover_services(qdash, home, work, probe_env)
    output = log.read_text(encoding="utf-8", errors="replace")
    require(probe.returncode != 0, f"--demo without the emulator exited 0:\n{output}")
    require(DEMO_REFUSAL in output, f"--demo did not name the missing plugin:\n{output}")
    require(not list(tmp.iterdir()), f"--demo created {list(tmp.iterdir())} before failing")
    say(f"--demo without qubex_emulator exited {probe.returncode} with install guidance")


def uninstall(venv: Venv, work: Path) -> None:
    uv = uv_executable()
    run([uv, "pip", "uninstall", "--python", str(venv.python), DISTRIBUTION], cwd=work)
    listed = json.loads(
        run([uv, "pip", "list", "--python", str(venv.python), "--format", "json"], cwd=work).stdout
    )
    require(
        DISTRIBUTION not in {item["name"] for item in listed}, f"{DISTRIBUTION} is still installed"
    )
    for command in COMMANDS:
        require(not Path(venv.command(command)).exists(), f"{command} is still installed")
    say(f"uv pip uninstall {DISTRIBUTION} removed the distribution and its commands")


def smoke(
    dist: Path, local_deps: Path, version: str, python: str, timeout: float, keep: bool
) -> None:
    dist, local_deps = dist.resolve(), local_deps.resolve()
    work = Path(tempfile.mkdtemp(prefix="qdash-app-smoke-"))
    say(f"smoke test in {work}")
    try:
        venv = install(work, dist, local_deps, version, python)
        env = clean_env(work)
        check_commands(venv, version, work, env)
        smoke_ephemeral(venv, work, env, timeout)
        smoke_persistent(venv, work, env, timeout)
        smoke_demo_requires_the_emulator(venv, work, env)
        uninstall(venv, work)
    finally:
        if keep:
            say(f"kept {work}")
        else:
            shutil.rmtree(work, ignore_errors=True)


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    commands = parser.add_subparsers(dest="command", required=True)
    artifacts = commands.add_parser("artifacts", help="check the wheel, the sdist, and a rebuild")
    smoke_parser = commands.add_parser("smoke", help="install and run in a clean environment")
    for sub in (artifacts, smoke_parser):
        sub.add_argument("--dist", type=Path, required=True, help="the qdash-app wheel and sdist")
        sub.add_argument("--version", required=True, help="the PEP 440 version that was built")
    smoke_parser.add_argument(
        "--local-deps",
        type=Path,
        required=True,
        help="same-commit qdash-sdk and qdash-plugin-sdk wheels",
    )
    smoke_parser.add_argument("--python", default="3.11", help="the interpreter of the venv")
    smoke_parser.add_argument(
        "--timeout", type=float, default=900, help="seconds to wait for each startup"
    )
    smoke_parser.add_argument("--keep", action="store_true", help="keep the work directory")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        if args.command == "artifacts":
            verify_artifacts(args.dist, args.version)
        else:
            smoke(args.dist, args.local_deps, args.version, args.python, args.timeout, args.keep)
    except VerificationError as exc:
        sys.stderr.write(f"[verify-qdash-app] FAILED: {exc}\n")
        return 1
    say(f"{args.command}: passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
