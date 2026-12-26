"""Select a checkout backend and install its worker in the instance's environment."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tomllib
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

from qdash.common.plugins.catalog import PluginRecord, load_catalog
from qdash.runtime import console as ui
from qdash.runtime.instance import (
    VENV_INSTALLING,
    VENV_READY,
    InstanceLayout,
    InstanceLockedError,
    instance_lock,
    read_venv_metadata,
)

if TYPE_CHECKING:
    from collections.abc import Generator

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


def _fingerprint(record: PluginRecord) -> str:
    """Identify the checkout, lock and plugin metadata an environment is installed from."""
    digest = hashlib.sha256()
    for value in (str(ROOT), record.id, str(record.worker_python)):
        digest.update(value.encode() + b"\0")
    for path in (
        ROOT / "pyproject.toml",
        ROOT / "uv.lock",
        ROOT / record.source / "pyproject.toml",
    ):
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def _write_metadata(path: Path, metadata: dict[str, str]) -> None:
    path.write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")


def check_environment_owner(home: Path) -> None:
    """Refuse a ``<home>/venv`` that the lab did not create."""
    layout = InstanceLayout(home)
    if layout.venv_dir.exists() and not layout.venv_metadata_file.exists():
        raise ValueError(
            f"{layout.venv_dir} was not created by mise run lab, so it is left as it is. "
            "Move or remove it, or use another home."
        )


@contextmanager
def environment_lock(home: Path) -> Generator[None]:
    """Keep servers and other installations out of ``home`` while its environment changes.

    A user's own environment is refused before the lock creates ``<home>/run``.
    """
    check_environment_owner(home)
    try:
        with instance_lock(InstanceLayout(home)):
            yield
    except InstanceLockedError as exc:
        raise ValueError(
            f"The instance in {home} is running, or its Python environment is being updated. "
            "Stop it with qdash server stop, or wait for the update to finish."
        ) from exc


def require_uv(record: PluginRecord) -> str:
    """The uv executable; raise ``ValueError`` when ``record`` cannot be installed."""
    uv = shutil.which("uv")
    if uv is None or record.worker_python is None:
        raise ValueError("Lab needs uv and a backend with worker dependencies.")
    return uv


def install(home: Path, record: PluginRecord) -> Path:
    """Sync locked core packages and the selected editable worker into ``<home>/venv``."""
    with environment_lock(home):
        return install_locked(home, record)


def install_locked(home: Path, record: PluginRecord) -> Path:
    """:func:`install` for a caller that already holds :func:`environment_lock`."""
    uv = require_uv(record)
    layout = InstanceLayout(home)
    metadata = {
        "state": VENV_READY,
        "backend": record.id,
        "package": record.package,
        "worker_python": str(record.worker_python),
        "fingerprint": _fingerprint(record),
        "checkout": str(ROOT),
    }
    current = read_venv_metadata(layout)
    ready = layout.venv_python.is_file() and current.get("state") == VENV_READY
    if ready and current.get("fingerprint") == metadata["fingerprint"]:
        return layout.venv_python
    reusable = ready and all(
        current.get(key) == metadata[key] for key in ("backend", "worker_python")
    )
    if not layout.venv_metadata_file.exists():
        layout.venv_dir.mkdir()
    # Until the install completes, the record marks the environment as ours and unusable, also
    # when this process is killed.
    _write_metadata(
        layout.venv_metadata_file, {**metadata, "state": VENV_INSTALLING, "fingerprint": ""}
    )
    if not reusable:
        _clear_environment(layout)
    console = ui.make_console()
    message = f"Installing {record.package}[worker] with Python {record.worker_python}"
    progress = ui.startup_progress(console, message)
    if progress is None:
        ui.step(console, message)
    try:
        _sync(uv, layout, record, create=not reusable)
    finally:
        if progress is not None:
            progress.stop()
    _write_metadata(layout.venv_metadata_file, metadata)
    ui.ok(console, "Lab environment ready")
    return layout.venv_python


def _clear_environment(layout: InstanceLayout) -> None:
    """Delete everything in the environment but the record that marks it as ours."""
    for path in layout.venv_dir.iterdir():
        if path == layout.venv_metadata_file:
            continue
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink()


def _sync(uv: str, layout: InstanceLayout, record: PluginRecord, *, create: bool) -> None:
    source = ROOT / record.source
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    member = record.source in project["tool"]["uv"]["workspace"]["members"]
    env = {**os.environ, "UV_PROJECT_ENVIRONMENT": str(layout.venv_dir)}
    env.pop("VIRTUAL_ENV", None)
    # mise.toml pins uv to the checkout's Python and forbids downloads, but a worker may need
    # another Python version.
    env.pop("UV_PYTHON", None)
    env["UV_PYTHON_DOWNLOADS"] = "automatic"
    if create:
        # uv sync refuses a directory that holds our record but no Python yet.
        venv = [uv, "venv", "--quiet", "--allow-existing", "--python", str(record.worker_python)]
        subprocess.run([*venv, str(layout.venv_dir)], check=True, cwd=ROOT, env=env)  # noqa: S603 - fixed uv venv arguments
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
            str(layout.venv_python),
            "-e",
            f"{source}[worker]",
        ]
        if record.id == "laboneq":
            constraints = layout.venv_dir / "build-constraints.txt"
            constraints.write_text("setuptools<75\n", encoding="utf-8")
            command.extend(["--build-constraints", str(constraints)])
        subprocess.run(command, check=True, cwd=ROOT, env=env)  # noqa: S603 - trusted checkout paths
