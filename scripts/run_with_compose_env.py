#!/usr/bin/env python3
"""Run a command with the named settings of the env files Docker Compose reads.

``run_with_compose_env.py NAME... -- COMMAND...`` resolves each ``NAME`` from the current
directory as Compose does (the shell, then ``COMPOSE_ENV_FILES`` or ``.env``) and passes only
those on, so nothing else of ``.env`` reaches the command. Stdlib only.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from check_deploy_config import MissingEnvFileError, compose_env_files, compose_environment


def main() -> None:
    """Replace this process with the command, or exit 2 for a usage error."""
    arguments = sys.argv[1:]
    split = arguments.index("--") if "--" in arguments else len(arguments)
    names, command = arguments[:split], arguments[split + 1 :]
    if not names or not command:
        sys.stderr.write("usage: run_with_compose_env.py NAME... -- COMMAND...\n")
        sys.exit(2)
    try:
        env_files = compose_env_files(Path(), os.environ)
    except MissingEnvFileError as err:
        sys.exit(str(err))
    settings = compose_environment(env_files, os.environ)
    environment = dict(os.environ)
    environment.update({name: settings[name] for name in names if name in settings})
    os.execvpe(command[0], command, environment)  # noqa: S606 - no shell wanted


if __name__ == "__main__":
    main()
