"""Named homes shared by the native server and the lab launcher."""

from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

from qdash.runtime import init_cli
from qdash.runtime.env_file import load_env_file
from qdash.runtime.instance import InstanceLayout, lock_is_held
from qdash.runtime.paths import qdash_home
from qdash.runtime.port_lock import port_reserved
from qdash.runtime.processes import port_in_use


def instances_dir() -> Path:
    """Use the user's data directory even if QDASH_HOME selects a specific instance."""
    return qdash_home({"XDG_DATA_HOME": os.environ.get("XDG_DATA_HOME", "")}) / "instances"


def named_home(name: str) -> Path:
    """Resolve one name without creating files or moving an existing lab."""
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,62}", name):
        raise ValueError(
            "Use 1-63 letters, digits, hyphens or underscores, starting with a letter or digit."
        )
    path = instances_dir() / name
    legacy = Path.home() / ".qdash/lab"
    if name == "lab" and not path.exists() and (legacy / ".env").is_file():
        path = legacy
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


def saved_instances() -> dict[str, NamedInstance]:
    """Find named homes, including the original lab, without importing any plugins."""
    root = instances_dir()
    homes = [root / "lab", Path.home() / ".qdash/lab", *sorted(root.glob("*"))]
    saved = {}
    for home in homes:
        if home.name in saved or not home.is_dir() or home.is_symlink():
            continue
        try:
            if home != named_home(home.name):
                continue
        except ValueError:
            continue
        layout = InstanceLayout(home)
        settings = home / ".env"
        if not settings.is_file() and not layout.data_dir.is_dir():
            continue
        env: dict[str, str] = {}
        try:
            if settings.is_file():
                load_env_file(str(settings), env, strict=True)
            backend = init_cli.parse_name("backend", env.get("DEFAULT_BACKEND", "default"))
            port = init_cli.parse_port(env.get("QDASH_PORT", str(init_cli.DEFAULT_PORT)))
        except ValueError:
            backend, port = "check settings", None
        try:
            state = "active" if lock_is_held(layout) else "stopped"
        except OSError:
            state = "unknown"
        saved[home.name] = NamedInstance(home, backend, port, state)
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
