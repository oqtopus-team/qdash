"""Run a persistent plugin development instance from a source checkout."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from qdash.runtime import init_cli, lab_setup
from qdash.runtime.env_file import load_env_file
from qdash.runtime.instance import InstanceLayout
from qdash.runtime.paths import select_config_tree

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


def _setup(args: argparse.Namespace, choices: dict[str, PluginRecord]) -> init_cli.InitSettings:
    options = init_cli.InitOptions(home=args.home, backend="qubex", env="lab", port=args.port)
    settings = init_cli.resolve_settings(options, os.environ, Path.cwd())
    interactive = sys.stdin.isatty() and not args.non_interactive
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
        backend = args.backend or (lab_setup.choose_backend(choices) if interactive else "qubex")
    if backend not in choices:
        raise ValueError(f"Unknown lab backend {backend!r}. Choose from {', '.join(choices)}.")
    if os.environ.get("DEFAULT_BACKEND", backend) != backend:
        raise ValueError("Unset DEFAULT_BACKEND in the shell. It conflicts with the lab backend.")
    directory = None
    if backend == "qubex":
        raw = saved.get("QUBEX_CONFIG_PATH") if existing else args.qubex_config
        if existing and not Path(raw or "").is_absolute():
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
        if (
            "QUBEX_CONFIG_PATH" in os.environ
            and _config_dir(os.environ["QUBEX_CONFIG_PATH"]) != directory
        ):
            raise ValueError(
                "Unset QUBEX_CONFIG_PATH in the shell. It conflicts with the lab path."
            )
        sys.stdout.write(f"Qubex hardware   {directory}\nRuns can change calibration data.\n")
    elif args.qubex_config is not None:
        raise ValueError("--qubex-config only applies to the qubex backend.")
    settings = replace(settings, backend=backend, qubex_config_path=directory)
    if not existing:
        if interactive and args.port is None:
            port = init_cli.parse_port(_prompt("Browser port", str(settings.port)))
            settings = replace(settings, port=port)
        sys.stdout.write(
            f"Backend: {backend}\nPort: {settings.port}\nSettings: {settings.env_file}\n"
        )
        question = (
            "Install and save settings"
            if args.init_only
            else "Install, save settings and start QDash Lab"
        )
        if interactive and _prompt(question + "? [Y/n]").lower() not in {"", "y", "yes"}:
            raise EOFError
    return settings


def main(argv: Sequence[str] | None = None) -> int:
    """Configure the lab once, then use the native server's normal lifecycle."""
    parser = argparse.ArgumentParser(prog="mise run lab --", description=__doc__)
    parser.add_argument(
        "--home", default="~/.qdash/lab", help="persistent home (default: ~/.qdash/lab)"
    )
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
        python = lab_setup.install(settings.home, choices[settings.backend])
        if not settings.env_file.exists():
            if settings.qubex_config_path == InstanceLayout(settings.home).qubex_config_dir:
                settings.qubex_config_path.mkdir(parents=True, exist_ok=True)
            init_cli.scaffold(settings, force=False)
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
    command = [
        str(python),
        "-m",
        "qdash.runtime",
        "server",
        "start",
        "--dev",
        "--home",
        str(settings.home),
        *(args.flags or []),
    ]
    if args.port is not None:
        command.extend(["--port", args.port])
    if args.mcp_path:
        command.extend(["--mcp-path", args.mcp_path])
    env = {**os.environ, "QDASH_LAB_TASK_CATALOG": "1", "VIRTUAL_ENV": str(python.parent.parent)}
    return os.execve(python, command, env)  # noqa: S606 - replace the launcher with the lab interpreter


if __name__ == "__main__":
    sys.exit(main())
