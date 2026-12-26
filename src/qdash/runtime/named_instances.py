"""Named homes shared by the native server and the lab launcher."""

from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING

from qdash.runtime import init_cli
from qdash.runtime.env_file import load_env_file
from qdash.runtime.instance import (
    VENV_READY,
    InstanceLayout,
    lock_is_held,
    read_venv_metadata,
)
from qdash.runtime.paths import qdash_home
from qdash.runtime.port_lock import port_reserved
from qdash.runtime.processes import port_in_use

if TYPE_CHECKING:
    from pathlib import Path


def instances_dir() -> Path:
    """Use the user's data directory even if QDASH_HOME selects a specific instance."""
    return qdash_home({"XDG_DATA_HOME": os.environ.get("XDG_DATA_HOME", "")}) / "instances"


def named_home(name: str) -> Path:
    """Resolve one name without creating files."""
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,62}", name):
        raise ValueError(
            "Use 1-63 letters, digits, hyphens or underscores, starting with a letter or digit."
        )
    path = instances_dir() / name
    if path.is_symlink():
        raise ValueError(f"Use --home to select a linked directory: {path}")
    return path


@dataclass(frozen=True)
class NamedInstance:
    """Public settings only. The browser port is the saved preference."""

    home: Path
    backend: str
    port: int | None
    state: str

    def label(self) -> str:
        """Show the same identifying details in the CLI and the interactive picker."""
        return f"{self.home.name:<18} {self.backend:<20} port {self.port or '-':<6} {self.state}"


def _instance_state(layout: InstanceLayout) -> str:
    """Whether the instance runs, is stopped, or needs its lab installation finished."""
    try:
        if lock_is_held(layout):
            return "active"
        if layout.venv_metadata_file.is_file() and not (
            layout.venv_python.is_file() and read_venv_metadata(layout).get("state") == VENV_READY
        ):
            return "incomplete"
    except OSError:
        return "unknown"
    return "stopped"


def saved_instances() -> dict[str, NamedInstance]:
    """Find named homes without importing any plugins."""
    saved = {}
    for home in sorted(instances_dir().glob("*")):
        if not home.is_dir():
            continue
        try:
            named_home(home.name)
        except ValueError:
            continue
        layout = InstanceLayout(home)
        settings = home / ".env"
        if not (
            settings.is_file() or layout.data_dir.is_dir() or layout.venv_metadata_file.is_file()
        ):
            continue
        env: dict[str, str] = {}
        port: int | None
        try:
            if settings.is_file():
                load_env_file(str(settings), env, strict=True)
            if not settings.is_file() and layout.venv_metadata_file.is_file():
                raw_backend = read_venv_metadata(layout).get("backend", "default")
                port = None
            else:
                raw_backend = env.get("DEFAULT_BACKEND", "default")
                port = init_cli.parse_port(env.get("QDASH_PORT", str(init_cli.DEFAULT_PORT)))
            backend = init_cli.parse_name("backend", raw_backend)
        except ValueError:
            backend, port = "check settings", None
        saved[home.name] = NamedInstance(home, backend, port, _instance_state(layout))
    return saved


def list_instances() -> int:
    """List persistent named instances without starting services."""
    saved = saved_instances()
    if not saved:
        sys.stdout.write("No named instances. Use qdash server init --name NAME or mise run lab.\n")
    for instance in saved.values():
        sys.stdout.write(f"{instance.label()}   {instance.home}\n")
    return 0


def suggest_port() -> int:
    """Keep inactive instances' saved ports available for the next start."""
    saved = {item.port for item in saved_instances().values()}
    for port in range(init_cli.DEFAULT_PORT, 65536):
        if port not in saved and not port_in_use(port) and not port_reserved(port):
            return port
    raise ValueError("No available browser port. Specify --port.")
