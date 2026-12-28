"""What tools read about a local instance: the ready report and ``server status --json``.

Both are built from ``server.json``, which stores no credential, and name the admin login only by
the path of its file.
"""

from __future__ import annotations

import errno
import json
import os
import stat
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, TextIO, TypedDict

from qdash.runtime.binaries.vite import VITE_SERVICE
from qdash.runtime.instance import (
    InstanceLayout,
    InstanceState,
    StateReadError,
    SupervisorError,
    lock_is_held,
    read_state,
)
from qdash.runtime.local.caddy import CADDY_SERVICE
from qdash.runtime.local.env import LOOPBACK, PREFECT_SERVE_BASE
from qdash.runtime.local.mcp import MCP_PATH, MCP_SERVICE
from qdash.runtime.local.ports import url_host
from qdash.runtime.supervisor import service_states

if TYPE_CHECKING:
    from collections.abc import Mapping

RUNNING = 0
UNREADABLE = 1
NOT_RUNNING = 3
"""The exit statuses of ``qdash server status``."""


class InstanceUrls(TypedDict):
    """Where an instance answers; None for what it does not serve."""

    url: str | None
    """The public address. ``api_url`` is always ``/api`` below it."""
    api_url: str | None
    ui_url: str | None
    prefect_url: str | None
    mcp_url: str | None


class ReadyReport(InstanceUrls):
    """What ``--json`` and ``--ready-file`` report once every service is up."""

    home: str
    ports: dict[str, int]
    pid: int
    instance_id: str
    ephemeral: bool
    credentials_file: str | None
    logs_dir: str


class ProcessStatus(TypedDict):
    """The supervisor in ``server status --json``."""

    pid: int
    status: str


class ServiceStatus(ProcessStatus):
    """One service or startup task in ``server status --json``."""

    name: str
    log_file: str | None


class StatusReport(TypedDict):
    """The output of ``qdash server status --json``."""

    running: bool
    starting: bool
    home: str
    mode: str | None
    ephemeral: bool | None
    dev: bool | None
    instance_id: str | None
    supervisor: ProcessStatus | None
    services: list[ServiceStatus]
    urls: InstanceUrls
    ports: dict[str, int]
    logs_dir: str
    error: str | None


NO_URLS: InstanceUrls = {
    "url": None,
    "api_url": None,
    "ui_url": None,
    "prefect_url": None,
    "mcp_url": None,
}


def instance_urls(state: InstanceState) -> InstanceUrls:
    """The addresses of the services ``state`` lists.

    Behind Caddy they share the public port. With ``--no-proxy`` the API has that port, Prefect
    and the Vite dev server have their own, and there is no ``/mcp``.
    """
    port = state.ports.get("api")
    if port is None:
        return NO_URLS
    url = f"http://{url_host(state.host or LOOPBACK)}:{port}"
    addresses = {record.name: record.address for record in state.services}
    vite = addresses.get(VITE_SERVICE)
    prefect = addresses.get("Prefect server")
    ui_url = url if state.ui else vite
    mcp_url = None
    if CADDY_SERVICE in addresses:
        ui_url = url if state.ui or vite is not None else None
        prefect = f"{url}{PREFECT_SERVE_BASE}" if prefect is not None else None
        if MCP_SERVICE in addresses or state.agent_mcp:
            mcp_url = f"{url}{MCP_PATH}"
    return {
        "url": url,
        "api_url": f"{url}/api",
        "ui_url": ui_url,
        "prefect_url": prefect,
        "mcp_url": mcp_url,
    }


def ready_report(state: InstanceState) -> ReadyReport:
    """The report of the running instance ``state`` describes."""
    layout = InstanceLayout(Path(state.home))
    login = layout.admin_credentials_file
    return {
        "home": state.home,
        **instance_urls(state),
        "ports": state.ports,
        "pid": state.supervisor.pid,
        "instance_id": state.instance_id,
        "ephemeral": state.ephemeral,
        "credentials_file": str(login) if login.is_file() else None,
        "logs_dir": str(layout.logs_dir),
    }


def write_json_atomically(path: Path, payload: Mapping[str, object]) -> None:
    """Write ``payload`` (0600) so that a reader sees either no file or the whole one."""
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", delete=False
    ) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(json.dumps(payload, indent=2) + "\n")
            handle.flush()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def open_regular_file(path: str | Path, *, directory: int | None = None) -> TextIO:
    """Open ``path`` for reading, in the open ``directory`` if given, without following a link.

    Raises:
        OSError: ``path`` is a symbolic link, is no regular file, or cannot be read.
    """
    # O_NONBLOCK: a FIFO must not make this wait for a writer.
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    if not stat.S_ISREG(os.fstat(descriptor).st_mode):
        os.close(descriptor)
        raise OSError(errno.EINVAL, "not a regular file", str(path))
    return os.fdopen(descriptor, encoding="utf-8", errors="replace")


_INSTANCE_NAMES = frozenset({".env", "config", "config.d", "data", "logs", "run", "venv"})


def _check_ready_file(path: Path, layout: InstanceLayout) -> str | None:
    """The content of ``path``, None without one; refuse a target that is not ours to replace."""
    parent = path.parent.resolve()
    if layout.home.exists():
        # samefile, not a comparison of names: a file system may ignore case.
        inside = any(d.samefile(layout.home) for d in (parent, *parent.parents))
        top = inside and parent.samefile(layout.home)
        if inside and (not top or path.name.casefold() in _INSTANCE_NAMES):
            msg = f"--ready-file {path} would replace a file of the instance"
            raise SupervisorError(msg)
    try:
        with open_regular_file(path) as handle:
            if os.fstat(handle.fileno()).st_size > MAX_READY_FILE_BYTES:
                msg = f"--ready-file {path} exists and is too large for a ready report"
                raise SupervisorError(msg)
            return handle.read()
    except FileNotFoundError:
        return None
    except OSError as exc:
        msg = f"--ready-file {path} is a symbolic link, not a regular file, or unreadable"
        raise SupervisorError(msg) from exc


MAX_READY_FILE_BYTES = 1 << 20


def _is_ready_report(text: str) -> bool:
    try:
        value = json.loads(text)
    except ValueError:
        return False
    return isinstance(value, dict) and value.keys() == ReadyReport.__annotations__.keys()


def prepare_ready_file(path: Path, layout: InstanceLayout) -> None:
    """Remove the report an earlier run left at ``path``, which would look ready too soon.

    An empty file, such as one ``mktemp`` made, is kept until the report replaces it.

    Raises:
        SupervisorError: ``path`` is a link, no regular file, a file of the instance, or holds
            anything but a ready report.
    """
    text = _check_ready_file(path, layout)
    if text is None or not text.strip():
        return
    if not _is_ready_report(text):
        msg = f"--ready-file {path} exists and is not a ready report; delete it or name another"
        raise SupervisorError(msg)
    try:
        path.unlink()
    except OSError as exc:
        msg = f"--ready-file {path} cannot be replaced: {exc.strerror or exc}"
        raise SupervisorError(msg) from exc


def write_ready_file(path: Path, layout: InstanceLayout, report: ReadyReport) -> None:
    """Write ``report`` to ``path``, checked again: it may have changed during the start."""
    text = _check_ready_file(path, layout)
    if text is not None and text.strip():
        msg = f"--ready-file {path} was created by another program during the start"
        raise SupervisorError(msg)
    write_json_atomically(path, report)


def status_report(home: Path) -> tuple[StatusReport, int]:
    """The status of the instance in ``home``, and the exit status that goes with it."""
    layout = InstanceLayout(home)
    held = lock_is_held(layout)
    report: StatusReport = {
        "running": False,
        "starting": False,
        "home": str(home),
        "mode": None,
        "ephemeral": None,
        "dev": None,
        "instance_id": None,
        "supervisor": None,
        "services": [],
        "urls": NO_URLS,
        "ports": {},
        "logs_dir": str(layout.logs_dir),
        "error": None,
    }
    try:
        state = read_state(layout.state_file)
    except StateReadError as exc:
        report["error"] = str(exc)
        return report, UNREADABLE
    if state is None:
        report["starting"] = held
        return report, RUNNING if held else NOT_RUNNING
    states = service_states(state)
    supervisor = state.supervisor
    alive = held or states[supervisor.name] == "running"
    report.update(
        running=alive and state.ready,
        starting=alive and not state.ready,
        mode="ephemeral" if state.ephemeral else "persistent",
        ephemeral=state.ephemeral,
        dev=state.dev,
        instance_id=state.instance_id,
        supervisor={"pid": supervisor.pid, "status": states[supervisor.name]},
        services=[
            {
                "name": record.name,
                "pid": record.pid,
                "status": states[record.name],
                "log_file": record.log or None,
            }
            for record in state.services
        ],
        urls=instance_urls(state) if alive else NO_URLS,
        ports=state.ports,
    )
    return report, RUNNING if alive else NOT_RUNNING
