#!/usr/bin/env python3
"""Run ``docker compose`` on the source-build stack of this checkout.

The stack is the shared topology ``compose.yaml`` with ``deploy/compose.build.yaml`` over it,
which builds the QDash images here. Naming files with ``-f`` turns off Compose's automatic
override file, so the site's ``compose.override.yaml`` is appended when it exists. A
``COMPOSE_FILE`` in the shell or the env files Compose reads is the operator's own choice of
files: Compose then reads it itself, and no ``-f`` is passed. A choice of ``compose.yaml`` without
the build overlay runs published images, so it gets a warning.

A leading ``--add-profile NAME`` enables a profile next to the ones ``COMPOSE_PROFILES`` selects;
Compose's own ``--profile`` replaces those of ``COMPOSE_PROFILES``. Every other argument goes to
``docker compose`` unchanged. Stdlib only, because the deploy tasks run
it on hosts without the project environment.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from check_deploy_config import MissingEnvFileError, compose_env_files, compose_environment

if TYPE_CHECKING:
    from collections.abc import Mapping

ROOT = Path(__file__).resolve().parents[1]
CANONICAL_FILE = "compose.yaml"
BUILD_FILE = "deploy/compose.build.yaml"
SOURCE_FILES = (CANONICAL_FILE, BUILD_FILE)
# The names Compose loads by itself without -f, in its order; it takes the first one found.
OVERRIDE_FILES = (
    "compose.override.yml",
    "compose.override.yaml",
    "docker-compose.override.yml",
    "docker-compose.override.yaml",
)
WARNING = (
    "source_compose.py: warning: COMPOSE_FILE={value} selects compose.yaml without "
    "deploy/compose.build.yaml, so this runs the published images instead of building this "
    "checkout. Add deploy/compose.build.yaml after compose.yaml in COMPOSE_FILE, or unset it."
)


def project_settings(project: Path, environ: Mapping[str, str]) -> dict[str, str]:
    """The variables Compose sees when it runs in ``project``."""
    return compose_environment(compose_env_files(project, environ), environ)


def bypass_warning(project: Path, environ: Mapping[str, str]) -> str | None:
    """A warning when ``COMPOSE_FILE`` selects ``compose.yaml`` without the build overlay."""
    settings = project_settings(project, environ)
    value = settings.get("COMPOSE_FILE", "")
    separator = settings.get("COMPOSE_PATH_SEPARATOR") or os.pathsep
    chosen = {(project / name).resolve() for name in value.split(separator) if name}
    canonical, build = ((project / name).resolve() for name in SOURCE_FILES)
    if canonical in chosen and build not in chosen:
        return WARNING.format(value=value)
    return None


def compose_files(project: Path, environ: Mapping[str, str]) -> list[str]:
    """The ``-f`` files of the source stack, or none when ``COMPOSE_FILE`` chooses them."""
    # An empty COMPOSE_FILE chooses nothing; -f keeps Compose from reading it as a path.
    if project_settings(project, environ).get("COMPOSE_FILE", "") != "":
        return []
    override = [name for name in OVERRIDE_FILES if (project / name).is_file()]
    return [*SOURCE_FILES, *override[:1]]


def compose_command(project: Path, environ: Mapping[str, str], arguments: list[str]) -> list[str]:
    """The ``docker compose`` command line that runs ``arguments`` on the source stack."""
    files = [part for name in compose_files(project, environ) for part in ("-f", name)]
    return ["docker", "compose", *files, *arguments]


def with_profile(project: Path, environ: Mapping[str, str], profile: str) -> dict[str, str]:
    """``environ`` with ``profile`` added to the ``COMPOSE_PROFILES`` Compose sees."""
    selected = project_settings(project, environ).get("COMPOSE_PROFILES", "")
    profiles = [name for name in selected.split(",") if name.strip()]
    return {**environ, "COMPOSE_PROFILES": ",".join([*profiles, profile])}


def main() -> None:
    """Replace this process with ``docker compose``, run from the repository root."""
    environ, arguments = dict(os.environ), sys.argv[1:]
    try:
        if arguments[:1] == ["--add-profile"] and len(arguments) > 1:
            environ, arguments = with_profile(ROOT, environ, arguments[1]), arguments[2:]
        command = compose_command(ROOT, environ, arguments)
        warning = bypass_warning(ROOT, environ)
    except MissingEnvFileError as err:
        sys.exit(str(err))
    if warning is not None:
        sys.stderr.write(warning + "\n")
        sys.stderr.flush()
    os.chdir(ROOT)
    os.execvpe(command[0], command, environ)  # noqa: S606 - no shell wanted


if __name__ == "__main__":
    main()
