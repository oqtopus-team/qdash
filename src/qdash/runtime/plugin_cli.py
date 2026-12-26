"""Inspect plugins and manage checkout packages in the invoking QDash virtual environment."""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from importlib.metadata import Distribution, entry_points
from pathlib import Path
from typing import TYPE_CHECKING

from packaging.version import InvalidVersion, Version

from qdash.common.plugins.__main__ import add_diagnostics, run_diagnostics
from qdash.common.plugins.catalog import load_catalog, read_project

if TYPE_CHECKING:
    from collections.abc import Sequence


def _name(value: str) -> str:
    name = value.replace("_", "-").removeprefix("qdash-")
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name):
        raise argparse.ArgumentTypeError("expected a plugin ID such as qibocal_emulator")
    return name


def _checkout(source: Path | None) -> Path | None:
    if source is not None:
        return source.resolve()
    module = Path(__file__).resolve()
    return module.parents[3] if module.parents[2].name == "src" else None


def _origin(dist: Distribution) -> str:
    try:
        data = json.loads(dist.read_text("direct_url.json") or "{}")
    except (OSError, ValueError):
        return "unknown"
    if isinstance(data, dict):
        if "vcs_info" in data:
            return "vcs"
        directory = data.get("dir_info")
        if isinstance(directory, dict):
            return "editable" if directory.get("editable") else "local"
        if "archive_info" in data:
            return "archive"
    return "unknown"


def _list(args: argparse.Namespace) -> int:
    if not args.available and not args.outdated and args.source is None:
        return run_diagnostics(args)
    root = _checkout(args.source)
    rows: dict[str, dict[str, str]] = {}
    try:
        records = load_catalog(root).plugins
    except (OSError, ValueError) as exc:
        sys.stderr.write(f"qdash plugin: {exc}\n")
        return 1
    for record in records:
        row = rows[record.id] = {"package": record.package, "catalog": record.version}
        if root is not None:
            row["checkout"] = record.version
        if record.worker_python is not None:
            row["worker_python"] = record.worker_python
        if record.experimental:
            row["status"] = "experimental"
        if record.published_version is not None:
            row["published"] = record.published_version
    for ep in entry_points(group="qdash.plugins"):
        if ep.dist is None:
            continue
        row = rows.setdefault(ep.name, {})
        row.update(installed=ep.dist.version, source=_origin(ep.dist))
        for source in ("checkout", "published"):
            if source in row:
                try:
                    if Version(row[source]) > Version(ep.dist.version):
                        row[f"{source}_update"] = row[source]
                except InvalidVersion:
                    row["status"] = "unknown version"
    if args.outdated:
        rows = {
            key: row
            for key, row in rows.items()
            if "checkout_update" in row or "published_update" in row
        }
    if args.json:
        sys.stdout.write(json.dumps(rows, indent=2, sort_keys=True) + "\n")
    else:
        column = "checkout" if root is not None else "catalog"
        sys.stdout.write(
            f"{'Plugin':20} {column.title():12} {'Published':12} {'Installed':12} {'Source':10} Status\n"
        )
        for name, row in sorted(rows.items()):
            status = [row["status"]] if "status" in row else []
            status.extend(
                f"{source} update"
                for source in ("checkout", "published")
                if f"{source}_update" in row
            )
            sys.stdout.write(
                f"{name:20} {row.get(column, '-'):12} {row.get('published', '-'):12} "
                f"{row.get('installed', '-'):12} {row.get('source', '-'):10} {', '.join(status) or '-'}\n"
            )
    return 0


def _install_args(args: argparse.Namespace) -> list[str]:
    package = f"qdash-{args.name}"
    if args.name in {"app", "client", "sdk", "plugin-sdk"}:
        raise ValueError(f"{package} is not a plugin")
    plugin_id = args.name.replace("-", "_")
    matches = [ep.dist for ep in entry_points(group="qdash.plugins") if ep.name == plugin_id]
    if matches and (len(matches) != 1 or matches[0] is None or matches[0].name != package):
        raise ValueError(f"ambiguous provider for {plugin_id}")
    installed = matches[0] if matches else None
    updating = args.action == "update"
    if updating and installed is None:
        raise ValueError(f"{package} is not installed")
    if installed is not None and not updating and not args.replace:
        raise ValueError(f"{package} is installed. Use update or install --replace")
    root = _checkout(args.source)
    if updating and installed is not None and _origin(installed) == "editable":
        raise ValueError("editable install: update its checkout or use install --replace")
    if args.from_index is not None or root is None:
        version = args.from_index
        if version is None or version == "registered":
            version = next(
                (item.published_version for item in load_catalog().plugins if item.id == plugin_id),
                None,
            )
            if version is None:
                raise ValueError(
                    f"no registered release for {package}. Pass --source PATH to a checkout"
                )
        target = Version(version)
        if updating and installed is not None and target <= Version(installed.version):
            return []
        extra = "[worker]" if args.worker else ""
        return ["--no-sources", "--reinstall-package", package, f"{package}{extra}=={target}"]
    directory = root / "plugins" / package
    record = read_project(directory / "pyproject.toml")
    if args.worker and record.worker_python is None:
        raise ValueError(f"{package} has no worker extra")
    if updating and installed is not None and Version(record.version) <= Version(installed.version):
        return []
    paths = [directory]
    if args.name == "qubex-emulator" and not any(
        ep.name == "qubex" for ep in entry_points(group="qdash.plugins")
    ):
        paths.insert(0, directory.parent / "qdash-qubex")
    targets = [f"{path}[worker]" if args.worker else str(path) for path in paths]
    return ["--reinstall-package", package, *targets] if installed is not None else targets


def _uninstall_args(args: argparse.Namespace) -> list[str]:
    package = f"qdash-{args.name}"
    installed = {
        ep.name: ep.dist.name for ep in entry_points(group="qdash.plugins") if ep.dist is not None
    }
    if installed.get(args.name.replace("-", "_")) != package:
        raise ValueError(f"{package} is not an installed QDash plugin. Run qdash plugin list")
    if args.name == "qubex" and "qubex_emulator" in installed:
        raise ValueError("uninstall qubex_emulator first because it requires qubex")
    return [package]


def _manage(args: argparse.Namespace) -> int:
    if sys.prefix == sys.base_prefix:
        sys.stderr.write("Run qdash from a virtual environment to change plugins.\n")
        return 1
    uv = shutil.which("uv")
    if uv is None:
        sys.stderr.write("Install uv to manage plugins.\n")
        return 1
    try:
        action = "uninstall" if args.action == "uninstall" else "install"
        targets = _install_args(args) if action == "install" else _uninstall_args(args)
        if not targets:
            sys.stdout.write("No newer version available from the selected source.\n")
            return 0
        sys.stderr.write(f"QDash environment: {sys.prefix}\n")
        result = subprocess.run(  # noqa: S603 - fixed uv subcommands and validated plugin names
            [uv, "pip", action, "--python", sys.executable, *targets], check=False
        )
    except (OSError, ValueError) as exc:
        sys.stderr.write(f"qdash plugin: {exc}\n")
        return 1
    if result.returncode == 0:
        sys.stderr.write(
            "Restart affected QDash processes. A later uv sync can undo this change.\n"
        )
    return result.returncode


def main(argv: Sequence[str]) -> int:
    """Run a plugin subcommand without starting any services."""
    parser = argparse.ArgumentParser(prog="qdash plugin")
    commands = parser.add_subparsers(dest="action", required=True)
    listing = add_diagnostics(commands)
    listing.add_argument(
        "--available", action="store_true", help="compare checkout and installed versions"
    )
    listing.add_argument("--source", type=Path, help="compare against this QDash checkout")
    listing.add_argument(
        "--outdated", action="store_true", help="show newer checkout or registered versions"
    )
    listing.set_defaults(handler=_list)
    install = commands.add_parser("install", help="install a plugin in this virtual environment")
    install.add_argument(
        "--replace", action="store_true", help="allow replacing an installed plugin"
    )
    update = commands.add_parser("update", help="install only a newer plugin version")
    for command in (install, update):
        origin = command.add_mutually_exclusive_group(required=command is update)
        origin.add_argument("--source", type=Path, help="trusted QDash checkout root")
        origin.add_argument(
            "--from-index",
            metavar="VERSION",
            help="exact version or 'registered' for the catalog release",
        )
        command.add_argument("--worker", action="store_true", help="include worker dependencies")
    uninstall = commands.add_parser("uninstall", help="remove an installed plugin")
    for command in (install, update, uninstall):
        command.add_argument("name", type=_name, help="plugin ID or qdash- package name")
        command.set_defaults(handler=_manage)
    args = parser.parse_args(argv)
    return int(args.handler(args))
