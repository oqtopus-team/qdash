"""Hatchling build hook of the ``qdash`` distribution: bundle default config and the web UI.

The wheel carries three resource trees next to the server modules, so an installed ``qdash``
needs neither the repository checkout nor Bun or Node.js:

- ``qdash/_resources/config``: the versioned defaults of ``config/app``, ``config/domain``,
  and ``config/agent`` that ``qdash.common.config.paths.BUNDLED_CONFIG_DIR`` reads as the last fallback. Only the
  files in ``CONFIG_FILES`` and ``CONFIG_GLOBS`` are bundled: never ``config/qubex-config``,
  the profiles of ``config/agent``, secrets, calibration data, or user overrides.
- ``qdash/_resources/caddy``: the ``config/caddy`` files of ``CADDY_FILES``, which the Caddy
  of ``qdash server start`` runs, the same files the Docker image runs.
- ``qdash/web``: the built UI from ``ui/dist`` (``bun run --cwd ui build``), which
  ``qdash server start`` serves when it exists. Source maps and precompressed copies stay
  out.

The sdist carries the same configuration and Caddy files and, when it has been built, ``ui/dist``, so a
wheel built from the sdist bundles the same resources. ``QDASH_REQUIRE_UI_BUILD=1`` makes a
missing ``ui/dist`` a build error, for release builds; without it, a build without the UI
skips it, so Python-only builds and tests never need the UI toolchain. Editable installs
bundle nothing: a source checkout reads ``config/`` directly and serves ``ui/dist`` with
``--ui-dir``.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from hatchling.builders.hooks.plugin.interface import BuildHookInterface

REQUIRE_UI_ENV = "QDASH_REQUIRE_UI_BUILD"

CONFIG_SOURCE = "config"
CONFIG_TARGET = "qdash/_resources/config"
CONFIG_FILES = (
    "agent/chat.yaml",
    "agent/classifier.yaml",
    "agent/config.yaml",
    "agent/evaluation.yaml",
    "app/logging/api.yaml",
    "app/logging/prefect.yaml",
    "app/logging/workflow.yaml",
    "app/plugins.yaml",
    "app/settings.yaml",
    "app/workflow.yaml",
    "domain/metrics.yaml",
)
"""Configuration files relative to ``config/``; each one must exist."""
CONFIG_GLOBS = ("domain/topologies/*.yaml",)
"""Configuration file patterns relative to ``config/``; each one must match a file."""

CADDY_SOURCE = "config/caddy"
CADDY_TARGET = "qdash/_resources/caddy"
CADDY_FILES = ("Caddyfile", "Caddyfile.common")
"""``Caddyfile.dev`` serves the Vite dev server, which only a source checkout has."""

UI_SOURCE = "ui/dist"
UI_TARGET = "qdash/web"
UI_EXCLUDED_SUFFIXES = (".map", ".gz", ".zst", ".br")
"""Source maps, and precompressed copies the native server does not negotiate."""
UI_EXCLUDED_DIRS = frozenset({"node_modules", "__pycache__"})


class UIBuildMissingError(RuntimeError):
    """``QDASH_REQUIRE_UI_BUILD`` is set but ``ui/dist`` holds no built UI."""


def _ui_required() -> bool:
    return os.environ.get(REQUIRE_UI_ENV, "").strip().lower() in {"1", "true", "yes", "on"}


def config_files(root: Path) -> list[str]:
    """The bundled configuration files, relative to ``config/``, sorted."""
    config_dir = root / CONFIG_SOURCE
    missing = [name for name in CONFIG_FILES if not (config_dir / name).is_file()]
    if missing:
        msg = f"default configuration files are missing from {config_dir}: {missing}"
        raise FileNotFoundError(msg)
    found = set(CONFIG_FILES)
    for pattern in CONFIG_GLOBS:
        matches = [path for path in config_dir.glob(pattern) if path.is_file()]
        if not matches:
            msg = f"no default configuration file matches {CONFIG_SOURCE}/{pattern}"
            raise FileNotFoundError(msg)
        found.update(path.relative_to(config_dir).as_posix() for path in matches)
    return sorted(found)


def caddy_files(root: Path) -> list[str]:
    """The bundled Caddy files, relative to ``config/caddy``; each one must exist."""
    caddy_dir = root / CADDY_SOURCE
    missing = [name for name in CADDY_FILES if not (caddy_dir / name).is_file()]
    if missing:
        msg = f"Caddy configuration files are missing from {caddy_dir}: {missing}"
        raise FileNotFoundError(msg)
    return list(CADDY_FILES)


def _bundleable(ui_dir: Path, path: Path) -> bool:
    """Whether ``path`` under ``ui_dir`` is a build file safe to publish in the wheel.

    Hidden files and directories (``.env``, ``.git``, ``.DS_Store``), ``node_modules``,
    ``__pycache__``, source maps, precompressed copies, and anything reached through a
    symbolic link stay out: the bundled UI is served to every browser as is.
    """
    relative = path.relative_to(ui_dir)
    if any(part.startswith(".") or part in UI_EXCLUDED_DIRS for part in relative.parts):
        return False
    if path.name.endswith(UI_EXCLUDED_SUFFIXES):
        return False
    current = ui_dir
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            return False
    return path.is_file()


def ui_files(root: Path, *, required: bool) -> list[str]:
    """The built UI files to bundle, relative to ``ui/dist``; empty when there is no build.

    Raise :class:`UIBuildMissingError` when ``required`` and ``ui/dist`` lacks a bundleable
    ``index.html`` or any file under ``assets/``.
    """
    ui_dir = root / UI_SOURCE
    files = (
        sorted(
            path.relative_to(ui_dir).as_posix()
            for path in ui_dir.rglob("*")
            if _bundleable(ui_dir, path)
        )
        if ui_dir.is_dir()
        else []
    )
    built = "index.html" in files and any(name.startswith("assets/") for name in files)
    if built:
        return files
    if required:
        msg = (
            f"{REQUIRE_UI_ENV} is set, but {ui_dir} has no built UI (index.html and "
            "assets/). Build it first: bun install --frozen-lockfile && "
            "bun run --cwd ui build"
        )
        raise UIBuildMissingError(msg)
    return []


class CustomBuildHook(BuildHookInterface):
    """Add the default configuration, the Caddy files, and the built UI to both archives."""

    PLUGIN_NAME = "custom"

    def initialize(self, version: str, build_data: dict[str, Any]) -> None:
        """Register the resource files as forced inclusions of this build."""
        if self.target_name == "wheel" and version == "editable":
            return
        root = Path(self.root)
        force_include = build_data["force_include"]
        wheel = self.target_name == "wheel"
        config_target = CONFIG_TARGET if wheel else CONFIG_SOURCE
        for name in config_files(root):
            force_include[str(root / CONFIG_SOURCE / name)] = f"{config_target}/{name}"
        caddy_target = CADDY_TARGET if wheel else CADDY_SOURCE
        for name in caddy_files(root):
            force_include[str(root / CADDY_SOURCE / name)] = f"{caddy_target}/{name}"
        ui_target = UI_TARGET if wheel else UI_SOURCE
        for name in ui_files(root, required=_ui_required()):
            force_include[str(root / UI_SOURCE / name)] = f"{ui_target}/{name}"
