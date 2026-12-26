"""Install a checkout's backend in a persistent instance and start it in Lab mode.

Lab and ``qdash server`` instances share one directory of names. The picker offers only Lab
instances; ``qdash server list --all``, ``status`` and ``stop`` also cover them.
"""

from __future__ import annotations

import argparse
import os
import shlex
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from qdash.runtime import init_cli, lab_setup
from qdash.runtime.env_file import load_env_file
from qdash.runtime.instance import InstanceLayout, lock_is_held, read_venv_metadata
from qdash.runtime.named_instances import (
    instance_kind,
    named_home,
    saved_instances,
    suggest_port,
)
from qdash.runtime.paths import CONFIG_TREE_ENVS, QUBEX_CONFIG_PATH_ENV, select_config_tree

if TYPE_CHECKING:
    from collections.abc import Sequence

    from qdash.common.plugins.catalog import PluginRecord


def _config_dir(raw: str) -> Path:
    if not raw.strip():
        raise ValueError("Specify the Qubex configuration directory with --qubex-config PATH.")
    path = Path(raw).expanduser().resolve()
    if not path.is_dir():
        raise ValueError(f"Qubex configuration directory does not exist: {path}")
    return path


def _suggest_config(home: Path) -> Path:
    """Prefer an explicit tree, then existing lab and checkout configuration."""
    configured = select_config_tree(os.environ)
    if configured is not None:
        return Path(configured[1]).expanduser().resolve()
    local = InstanceLayout(home).config_tree_dir
    if local.is_dir():
        return local
    for path in (lab_setup.ROOT.parent / "qubex-config", lab_setup.ROOT / "data/plugins/qubex"):
        if path.is_dir() and any(p.is_dir() and not p.name.startswith(".") for p in path.iterdir()):
            return path.resolve()
    return local


def _prompt(label: str, default: str = "") -> str:
    sys.stdout.write(label + (f" [{default}]" if default else "") + ": ")
    sys.stdout.flush()
    answer = str(sys.stdin.readline())
    if not answer:
        raise EOFError
    return answer.strip() or default


def _name_is_free(home: Path) -> bool:
    """Whether ``home`` is absent or only the ``run/`` leftover of a start that saved nothing."""
    layout = InstanceLayout(home)
    run, lock = layout.run_dir, layout.lock_file
    try:
        if not home.exists():
            return True
        entries = list(home.iterdir())
        if not entries:
            return True
        if entries != [run] or run.is_symlink():
            return False
        entries = list(run.iterdir())
        if not entries:
            return True
        return (
            entries == [lock]
            and not lock.is_symlink()
            and lock.is_file()
            and not lock_is_held(layout)
        )
    except OSError:
        return False


def _select_name(args: argparse.Namespace, interactive: bool) -> str:
    """The instance to open or create, from ``--name`` or the picker."""
    if args.name is not None or not interactive:
        return str(args.name or "lab")
    saved = saved_instances(kind="lab")
    if saved:
        labels = {name: item.label() for name, item in saved.items()}
        labels[""] = "+ Create a new instance"
        selected = lab_setup.choose("Open an instance in Lab mode", labels)
        if selected:
            return selected
    default = "lab"
    number = 2
    while not _name_is_free(named_home(default)):
        default = f"lab-{number}"
        number += 1
    name = _prompt("New instance name", default)
    home = named_home(name)
    if not _name_is_free(home):
        raise ValueError(f"{home} already exists. Use --name {name} to open it.")
    return name


def _is_server_instance(layout: InstanceLayout) -> bool:
    """Whether the home holds an instance that ``mise run lab`` has not installed into."""
    saved = (layout.home / ".env").is_file() or layout.data_dir.is_dir()
    return saved and instance_kind(layout) == "server"


def _warn_server_instance(settings: init_cli.InitSettings) -> None:
    """Explain what Lab mode changes in an instance of ``qdash server``."""
    layout = InstanceLayout(settings.home)
    selector = (
        ["--home", str(settings.home)]
        if settings.instance_name is None
        else ["--name", settings.instance_name]
    )
    sys.stderr.write(
        f"Warning: {settings.home} is a qdash server instance, not a Lab instance.\n"
        f"Lab mode installs an editable checkout environment in {layout.venv_dir} and runs\n"
        "the server with --dev and QDASH_LAB_MODE=1 against this instance's data.\n"
        f"To start it normally, use: qdash server start {shlex.join(selector)}\n"
    )
    sys.stderr.flush()


def _check_effective_config(settings: init_cli.InitSettings, directory: Path) -> None:
    """Refuse a shell that makes the server read another tree than the displayed one.

    The server loads the settings file over the shell, where even a blank variable hides the
    saved one and ``${NAME}`` references take the shell's value.
    """
    environ = dict(os.environ)
    load_env_file(str(settings.env_file), environ, strict=True)
    selected = select_config_tree(environ)
    effective = (
        InstanceLayout(settings.home).config_tree_dir if selected is None else Path(selected[1])
    )
    if effective.expanduser().resolve() != directory.resolve():
        raise ValueError(
            f"The shell changes the Qubex configuration from {directory} to {effective}. Unset "
            f"{' and '.join(CONFIG_TREE_ENVS)}, and any variable {settings.env_file} refers to."
        )


def _setup(args: argparse.Namespace, choices: dict[str, PluginRecord]) -> init_cli.InitSettings:
    interactive = sys.stdin.isatty() and not args.non_interactive
    name = None if args.home is not None else _select_name(args, interactive)
    options = init_cli.InitOptions(
        home=args.home if name is None else str(named_home(name)),
        backend="qubex",
        env="lab",
        port=args.port,
        instance_name=name,
    )
    settings = init_cli.resolve_settings(options, os.environ, Path.cwd())
    is_server = _is_server_instance(InstanceLayout(settings.home))
    if is_server:
        lab_setup.check_environment_owner(settings.home)
        _warn_server_instance(settings)
        if not interactive and not args.non_interactive:
            raise ValueError(
                "Refusing to open a qdash server instance in Lab mode without confirmation. "
                "Pass -y to confirm."
            )
    existing = settings.env_file.exists()
    saved: dict[str, str] = {}
    if existing:
        load_env_file(str(settings.env_file), saved, strict=True)
        if args.qubex_config is not None:
            raise ValueError(f"Edit QUBEX_CONFIG_PATH in {settings.env_file} instead.")
        backend = saved.get("DEFAULT_BACKEND", "")
        if args.backend is not None and args.backend != backend:
            raise ValueError(
                f"This home uses {backend}. Select a separate --home for {args.backend}."
            )
    else:
        sys.stdout.write(f"QDash Lab   {settings.home}\n")
        # An installation without saved settings still records the backend it was for.
        recorded = read_venv_metadata(InstanceLayout(settings.home)).get("backend")
        if args.backend is not None:
            backend = args.backend
        elif recorded in choices:
            backend = recorded
        else:
            backend = lab_setup.choose_backend(choices) if interactive else "qubex"
    if backend not in choices:
        raise ValueError(f"Unknown lab backend {backend!r}. Choose from {', '.join(choices)}.")
    if os.environ.get("DEFAULT_BACKEND", backend) != backend:
        raise ValueError("Unset DEFAULT_BACKEND in the shell. It conflicts with the lab backend.")
    directory = None
    if backend == "qubex":
        # The server reads the legacy CONFIG_PATH too, from the settings file and the shell.
        selected = select_config_tree(saved)
        raw = (selected[1] if selected else None) if existing else args.qubex_config
        if existing and raw is None:
            directory = InstanceLayout(settings.home).config_tree_dir
        elif existing and not Path(raw or "").is_absolute():
            raise ValueError(f"Set an absolute QUBEX_CONFIG_PATH in {settings.env_file}.")
        if interactive and not existing and raw is None:
            suggested = _suggest_config(settings.home)
            raw = _prompt("Qubex configuration directory", str(suggested))
            if (
                raw == str(suggested)
                and suggested == InstanceLayout(settings.home).qubex_config_dir
                and not suggested.exists()
            ):
                directory = suggested
                sys.stdout.write(
                    "A new directory will be created. Add chip settings before running hardware tasks.\n"
                )
        if directory is None:
            directory = _config_dir(raw or "")
        for name in CONFIG_TREE_ENVS:
            value = os.environ.get(name)
            # Even a blank QUBEX_CONFIG_PATH hides the saved one from the server.
            if value is None or (name != QUBEX_CONFIG_PATH_ENV and not value.strip()):
                continue
            if not value.strip() or Path(value).expanduser().resolve() != directory.resolve():
                raise ValueError(f"Unset {name} in the shell. It conflicts with the lab path.")
        if existing:
            _check_effective_config(settings, directory)
        sys.stdout.write(f"Qubex hardware   {directory}\nRuns can change calibration data.\n")
    elif args.qubex_config is not None:
        raise ValueError("--qubex-config only applies to the qubex backend.")
    settings = replace(settings, backend=backend, qubex_config_path=directory)
    if not existing:
        if args.port is None:
            port = suggest_port()
            if interactive:
                port = init_cli.parse_port(_prompt("Browser port", str(port)))
            settings = replace(settings, port=port)
        sys.stdout.write(
            f"Backend: {backend}\nPort: {settings.port}\nSettings: {settings.env_file}\n"
        )
        question = (
            "Install and save settings"
            if args.init_only
            else "Install, save settings and start QDash Lab"
        )
    else:
        question = "Open this server instance in Lab mode"
    if interactive and (is_server or not existing):
        # Converting a server instance needs an explicit yes.
        accepted = {"y", "yes"} if is_server else {"", "y", "yes"}
        hint = "[y/N]" if is_server else "[Y/n]"
        if _prompt(f"{question}? {hint}").lower() not in accepted:
            raise EOFError
    return settings


def main(argv: Sequence[str] | None = None) -> int:
    """Configure the lab once, then use the native server's normal lifecycle."""
    parser = argparse.ArgumentParser(
        prog="mise run lab --",
        description="Install a checkout's backend in a persistent instance and start it.",
    )
    homes = parser.add_mutually_exclusive_group()
    homes.add_argument("--home", help="custom persistent home outside the named lab picker")
    homes.add_argument("--name", help="open or create a named lab (default: lab)")
    parser.add_argument(
        "--backend",
        type=lambda value: value.removeprefix("qdash-").replace("-", "_"),
        help="worker backend (default: qubex)",
    )
    parser.add_argument(
        "--qubex-config", help="existing chip configuration directory for initial setup"
    )
    parser.add_argument(
        "--port", help="browser port, saved on first setup and temporary thereafter"
    )
    parser.add_argument(
        "--init-only",
        action="store_true",
        help="install the backend and save settings without starting services",
    )
    parser.add_argument("--non-interactive", "-y", action="store_true", help="skip setup prompts")
    for flag in ("--no-ui", "--no-worker", "--no-mcp", "--no-agent"):
        parser.add_argument(flag, action="append_const", dest="flags", const=flag)
    parser.add_argument("--mcp-path", help="local qdash-mcp executable")
    args = parser.parse_args(argv)
    try:
        choices = lab_setup.backends()
        settings = _setup(args, choices)
        # Settings saved without an environment would look like a server instance.
        lab_setup.require_uv(choices[settings.backend])
        with lab_setup.environment_lock(settings.home):
            # Save the answers first, so an interrupted installation resumes without asking again.
            if not settings.env_file.exists():
                if settings.qubex_config_path == InstanceLayout(settings.home).qubex_config_dir:
                    settings.qubex_config_path.mkdir(parents=True, exist_ok=True)
                init_cli.scaffold(settings, force=False)
            python = lab_setup.install_locked(settings.home, choices[settings.backend])
    except (EOFError, KeyboardInterrupt):
        sys.stderr.write("Lab setup cancelled.\n")
        return 1
    except subprocess.CalledProcessError as exc:
        sys.stderr.write(f"Lab dependency installation failed (exit {exc.returncode}).\n")
        return 1
    except (OSError, ValueError, RuntimeError) as exc:
        sys.stderr.write(f"QDash Lab: {exc}\n")
        return 1
    sys.stdout.write(f"QDash Lab   {settings.backend}   {settings.home}\nPython: {python}\n")
    sys.stdout.flush()
    if args.init_only:
        return 0
    selector = (
        ["--home", str(settings.home)]
        if settings.instance_name is None
        else ["--name", settings.instance_name]
    )
    command = [
        str(python),
        "-m",
        "qdash.runtime",
        "server",
        "start",
        "--dev",
        *selector,
        *(args.flags or []),
    ]
    if args.port is not None:
        command.extend(["--port", args.port])
    if args.mcp_path:
        command.extend(["--mcp-path", args.mcp_path])
    env = {
        **os.environ,
        "QDASH_LAB_MODE": "1",
        "VIRTUAL_ENV": str(InstanceLayout(settings.home).venv_dir),
    }
    return os.execve(python, command, env)  # noqa: S606 - replace the launcher with the lab interpreter


if __name__ == "__main__":
    sys.exit(main())
