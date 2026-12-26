"""Select a checkout backend and install its worker in a dedicated lab environment."""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING

from qdash.common.plugins.catalog import PluginRecord, load_catalog
from qdash.runtime import console as ui

if TYPE_CHECKING:
    from prompt_toolkit.formatted_text import StyleAndTextTuples
    from prompt_toolkit.key_binding import KeyPressEvent

ROOT = Path(__file__).resolve().parents[3]


def backends() -> dict[str, PluginRecord]:
    """Only packages declaring a worker extra are runnable lab targets."""
    plugins = load_catalog(ROOT).plugins
    return {
        p.id: p
        for p in sorted(plugins, key=lambda p: (p.id != "qubex", p.id))
        if p.worker_python is not None
    }


def choose_backend(choices: dict[str, PluginRecord]) -> str:
    """Pick an installed or installable backend."""
    labels = {}
    for name, record in choices.items():
        label = "  experimental" if record.experimental else ""
        if name == "qubex":
            label = "  hardware"
        labels[name] = f"{name:<20} Python {record.worker_python}{label}"
    return choose("Choose a backend", labels)


def choose(title: str, choices: dict[str, str]) -> str:
    """Filter on every keypress, with a visible selection before Enter."""
    from prompt_toolkit.application import Application
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.layout import HSplit, Layout, Window
    from prompt_toolkit.layout.controls import FormattedTextControl
    from prompt_toolkit.widgets import TextArea

    search = TextArea(height=1, prompt="Filter > ", multiline=False)
    bindings = KeyBindings()
    index = 0

    def matches() -> list[str]:
        query = search.text.strip().lower().replace("-", "_")
        return [key for key, label in choices.items() if query in label.lower().replace("-", "_")]

    def reset_selection() -> None:
        nonlocal index
        index = 0

    search.buffer.on_text_changed += lambda _: reset_selection()

    def menu() -> StyleAndTextTuples:
        lines: StyleAndTextTuples = []
        for pos, name in enumerate(matches()):
            marker = ">" if pos == index else " "
            lines.append(
                (
                    "bold ansicyan" if pos == index else "",
                    f"{marker} {choices[name]}\n",
                )
            )
        return lines or [("", "No matches. Edit the filter.")]

    @bindings.add("up")
    @bindings.add("down")
    def move(event: KeyPressEvent) -> None:
        nonlocal index
        offset = 1 if event.key_sequence[0].key == "down" else -1
        index = (index + offset) % max(1, len(matches()))

    @bindings.add("enter", eager=True)
    def select(event: KeyPressEvent) -> None:
        if names := matches():
            event.app.exit(result=names[index])

    @bindings.add("c-c")
    @bindings.add("c-d")
    def cancel(event: KeyPressEvent) -> None:
        event.app.exit(exception=EOFError)

    sys.stdout.write(f"{title}   ↑/↓ navigate   Enter select   Ctrl-C cancel\n")
    sys.stdout.flush()
    layout = Layout(HSplit([search, Window(FormattedTextControl(menu), height=len(choices))]))
    return Application[str](layout=layout, key_bindings=bindings, erase_when_done=True).run()


def install(home: Path, record: PluginRecord) -> Path:
    """Sync locked core packages and install only the selected editable worker."""
    uv = shutil.which("uv")
    if uv is None or record.worker_python is None:
        raise ValueError("Lab needs uv and a backend with worker dependencies.")
    source = ROOT / record.source
    project = ROOT / "pyproject.toml"
    workspace = tomllib.loads(project.read_text(encoding="utf-8"))["tool"]["uv"]["workspace"]
    fingerprint = hashlib.sha256(str(ROOT).encode())
    for path in (project, ROOT / "uv.lock", source / "pyproject.toml"):
        fingerprint.update(path.read_bytes())
    env_dir = home / "venvs" / f"{record.id}-{fingerprint.hexdigest()[:12]}"
    python = env_dir / "bin/python"
    ready = env_dir / ".lab-ready"
    if python.is_file() and ready.is_file():
        return python
    console = ui.make_console()
    message = f"Installing {record.package}[worker] with Python {record.worker_python}"
    progress = ui.startup_progress(console, message)
    if progress is None:
        ui.step(console, message)
    try:
        _sync(uv, env_dir, python, record, source, record.source in workspace["members"])
    finally:
        if progress is not None:
            progress.stop()
    ready.touch()
    ui.ok(console, "Lab environment ready")
    return python


def _sync(
    uv: str, env_dir: Path, python: Path, record: PluginRecord, source: Path, member: bool
) -> None:
    env = {**os.environ, "UV_PROJECT_ENVIRONMENT": str(env_dir)}
    env.pop("VIRTUAL_ENV", None)
    sync = [
        uv,
        "sync",
        "--quiet",
        "--locked",
        "--no-dev",
        "--python",
        str(record.worker_python),
        "--package",
        "qdash-app",
    ]
    if member:
        sync.extend(["--package", record.package, "--extra", "worker"])
    subprocess.run(sync, check=True, cwd=ROOT, env=env)  # noqa: S603 - fixed uv sync arguments
    if not member:
        command = [
            uv,
            "pip",
            "install",
            "--quiet",
            "--python",
            str(python),
            "-e",
            f"{source}[worker]",
        ]
        if record.id == "laboneq":
            constraints = env_dir / "build-constraints.txt"
            constraints.write_text("setuptools<75\n", encoding="utf-8")
            command.extend(["--build-constraints", str(constraints)])
        subprocess.run(command, check=True, cwd=ROOT, env=env)  # noqa: S603 - trusted checkout paths
