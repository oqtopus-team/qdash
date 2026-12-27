"""Named homes shared by the native server and the lab launcher."""

from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from qdash.runtime.env_file import load_env_file
from qdash.runtime.instance import (
    VENV_READY,
    InstanceLayout,
    lock_is_held,
    read_venv_metadata,
)
from qdash.runtime.instance_settings import DEFAULT_PORT, parse_name, parse_port
from qdash.runtime.paths import qdash_home
from qdash.runtime.port_lock import port_reserved
from qdash.runtime.processes import port_in_use

if TYPE_CHECKING:
    from pathlib import Path

InstanceKind = Literal["server", "lab"]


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
    kind: InstanceKind

    def label(
        self, *, show_kind: bool = False, name_width: int = 18, backend_width: int = 20
    ) -> str:
        """Show the same identifying details in the CLI and the interactive picker."""
        details = (
            f"{self.home.name:<{name_width}} {self.backend:<{backend_width}} "
            f"port {self.port or '-':<6} "
        )
        if show_kind:
            return f"{details}{self.state:<10} {self.kind:<6}"
        return f"{details}{self.state}"


def instance_kind(layout: InstanceLayout) -> InstanceKind:
    """Whether ``mise run lab`` owns the instance's environment; unreadable homes stay visible."""
    try:
        return "lab" if layout.venv_metadata_file.is_file() else "server"
    except OSError:
        return "server"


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


def _saved_instance(home: Path) -> NamedInstance | None:
    """The instance in ``home``, or ``None`` when it holds none; ``OSError`` when unreadable."""
    if not home.is_dir():
        return None
    try:
        named_home(home.name)
    except ValueError:
        return None
    layout = InstanceLayout(home)
    settings = home / ".env"
    has_settings = settings.is_file()
    if not (has_settings or layout.data_dir.is_dir() or layout.venv_metadata_file.is_file()):
        return None
    kind = instance_kind(layout)
    env: dict[str, str] = {}
    port: int | None
    try:
        if has_settings:
            load_env_file(str(settings), env, strict=True)
        if not has_settings and kind == "lab":
            raw_backend = read_venv_metadata(layout).get("backend", "default")
            port = None
        else:
            raw_backend = env.get("DEFAULT_BACKEND", "default")
            port = parse_port(env.get("QDASH_PORT", str(DEFAULT_PORT)))
        backend = parse_name("backend", raw_backend)
    except (OSError, ValueError):
        backend, port = "check settings", None
    return NamedInstance(home, backend, port, _instance_state(layout), kind)


def saved_instances(kind: InstanceKind | None = None) -> dict[str, NamedInstance]:
    """Find named homes, optionally of one kind, without importing any plugins.

    A home the user cannot read is skipped, so it does not hide the others.
    """
    try:
        homes = sorted(instances_dir().glob("*"))
    except OSError:
        return {}
    saved = {}
    for home in homes:
        try:
            instance = _saved_instance(home)
        except OSError:
            continue
        if instance is not None and kind in (None, instance.kind):
            saved[home.name] = instance
    return saved


def list_instances(*, include_all: bool = False) -> int:
    """List server instances, or every named instance, without starting services."""
    saved = saved_instances()
    if not saved:
        sys.stdout.write("No named instances. Use qdash server init --name NAME or mise run lab.\n")
        return 0
    shown = [item for item in saved.values() if include_all or item.kind == "server"]
    name_width = max([18, *(len(item.home.name) for item in shown)])
    backend_width = max([20, *(len(item.backend) for item in shown)])
    for instance in shown:
        label = instance.label(
            show_kind=include_all, name_width=name_width, backend_width=backend_width
        )
        sys.stdout.write(f"{label}   {instance.home}\n")
    if hidden := len(saved) - len(shown):
        prefix = "" if shown else "No server instances. "
        noun = "instance" if hidden == 1 else "instances"
        sys.stdout.write(
            f"{prefix}{hidden} lab {noun} hidden; run 'qdash server list --all' to show all.\n"
        )
    return 0


def suggest_port() -> int:
    """Keep inactive instances' saved ports available for the next start."""
    saved = {item.port for item in saved_instances().values()}
    for port in range(DEFAULT_PORT, 65536):
        if port not in saved and not port_in_use(port) and not port_reserved(port):
            return port
    raise ValueError("No available browser port. Specify --port.")
