"""``qdash server`` for scripts and agents: detached starts, ``exec``, ``logs``, ``dev-token``.

Standard output carries only the result each command documents, so it can be parsed; progress and
errors go to standard error.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from typing import TYPE_CHECKING

from qdash.cli.main import EXIT_FAILURE, EXIT_OK, EXIT_USAGE, _error, _warn, _write

if TYPE_CHECKING:
    import argparse
    from pathlib import Path

    from qdash.runtime.local.background import BackgroundStartError
    from qdash.runtime.local.report import ReadyReport

EXIT_NOT_FOUND = 127
EXIT_NOT_EXECUTABLE = 126


def _progress(message: str) -> None:
    sys.stderr.write(message + "\n")
    sys.stderr.flush()


def _start_failure(exc: BackgroundStartError, signals: list[int]) -> int:
    _error(str(exc))
    if signals:
        return 128 + signals[0]
    return EXIT_USAGE if exc.exit_code == EXIT_USAGE else EXIT_FAILURE


def start_detached(args: argparse.Namespace) -> int:
    """Run the same ``server start`` in the background; return once it is ready."""
    from qdash.runtime.local.background import (
        BackgroundServer,
        BackgroundStartError,
        collect_signals,
    )

    with collect_signals() as signals:
        _progress("Starting QDash in the background")
        server = BackgroundServer.launch(args.argv, os.environ)
        try:
            report = server.wait_ready(args.start_timeout, signals)
        except BackgroundStartError as exc:
            return _start_failure(exc, signals)
    if args.json:
        _write(json.dumps(report))
        return EXIT_OK
    rows = (
        ("Open", report["ui_url"] or report["url"]),
        ("API", report["api_url"]),
        ("Home", report["home"]),
        ("Logs", report["logs_dir"]),
        ("Stop", f"qdash server stop --home {report['home']}"),
    )
    _write("QDash is running in the background")
    for label, value in rows:
        _write(f"  {label:<5} {value}")
    return EXIT_OK


def _command_env(report: ReadyReport) -> dict[str, str]:
    """The environment of an ``exec`` command: this one, and where the instance is."""
    env = dict(os.environ)
    for name, value in (
        ("QDASH_URL", report["url"]),
        ("QDASH_API_URL", report["api_url"]),
        ("QDASH_HOME", report["home"]),
        ("QDASH_LOGS_DIR", report["logs_dir"]),
        ("QDASH_CREDENTIALS_FILE", report["credentials_file"]),
    ):
        # An inherited value would name another instance.
        env.pop(name, None)
        if value is not None:
            env[name] = value
    return env


def exec_with_server(args: argparse.Namespace) -> int:
    """Run ``args.exec_command`` against an instance that lives only as long as it does."""
    from qdash.runtime.local.background import (
        BackgroundServer,
        BackgroundStartError,
        collect_signals,
        run_command,
    )

    command = args.exec_command
    if shutil.which(command[0]) is None:
        _error(f"command not found: {command[0]}")
        return EXIT_NOT_FOUND
    chosen = args.home is not None or args.ephemeral
    start = ["server", "start", *([] if chosen else ["--ephemeral"]), *args.start_options]
    with collect_signals() as signals:
        _progress("Starting QDash")
        server = BackgroundServer.launch(start, os.environ)
        try:
            report = server.wait_ready(args.start_timeout, signals)
            _progress(f"QDash is ready at {report['url']}")
            return run_command(command, _command_env(report), signals)
        except BackgroundStartError as exc:
            return _start_failure(exc, signals)
        except OSError as exc:
            _error(f"cannot run {command[0]}: {exc.strerror or exc}")
            return EXIT_NOT_EXECUTABLE
        finally:
            _progress("Stopping QDash")
            if not server.stop():
                _warn("some QDash processes or temporary data could not be removed")


def show_logs(home: Path, args: argparse.Namespace) -> int:
    """List or print the service logs of the instance in ``home``."""
    from qdash.runtime.instance import InstanceLayout
    from qdash.runtime.local.logs import LogsError, list_logs, read_logs

    layout = InstanceLayout(home)
    services = args.service or []
    try:
        logs = list_logs(layout, services) if args.list else read_logs(layout, services, args.tail)
    except LogsError as exc:
        _error(str(exc))
        return EXIT_FAILURE
    if args.json:
        entries = {
            name: {"path": str(log.path)} | ({} if log.lines is None else {"lines": log.lines})
            for name, log in logs.items()
        }
        report = {"home": str(home), "logs_dir": str(layout.logs_dir), "services": entries}
        _write(json.dumps(report))
    elif args.list:
        width = max(map(len, logs), default=0)
        for name, log in logs.items():
            _write(f"{name:<{width}}  {log.path}")
    else:
        for name, log in logs.items():
            _write(f"==> {name} ({log.path}) <==")
            for line in log.lines or []:
                _write(line)
            _write("")
    return EXIT_OK


def show_dev_token(home: Path, args: argparse.Namespace) -> int:
    """Print the API token of a disposable development instance."""
    from qdash.runtime.local.dev_token import DevTokenError, fetch_dev_token

    try:
        token = fetch_dev_token(home)
    except DevTokenError as exc:
        _error(str(exc))
        return EXIT_FAILURE
    _write(json.dumps(token) if args.json else token["access_token"])
    return EXIT_OK
