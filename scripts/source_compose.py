#!/usr/bin/env python3
"""Run ``docker compose`` on the source-build stack of this checkout.

The stack is the shared topology ``compose.yaml`` with ``deploy/compose.build.yaml`` over it,
which builds the QDash images here. Naming files with ``-f`` turns off Compose's automatic
override file, so the site's ``compose.override.yaml`` is appended when it exists. A
``COMPOSE_FILE`` in the shell or the env files Compose reads, ``--env-file`` included, is the operator's own choice of
files: Compose then reads it itself, and no ``-f`` is passed. A choice of ``compose.yaml`` without
the build overlay runs published images, so it gets a warning.

A leading ``--add-profile NAME`` enables a profile next to the ones ``COMPOSE_PROFILES`` selects;
Compose's own ``--profile`` replaces those of ``COMPOSE_PROFILES``. Every other argument goes to
``docker compose`` unchanged. ``QDASH_BUILD_REVISION``, unless already set, becomes the commit
checked out here, which the build overlay records as the revision label of the images.
Files that combine the overlays of two backends, or name the build
overlay after a backend's, are refused, whether ``COMPOSE_FILE`` or ``-f`` names them. Stdlib
only, because the deploy tasks run it on hosts without the project environment.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from check_deploy_config import (
    BUILD_OVERLAY,
    MissingEnvFileError,
    backend_overlay_errors,
    compose_env_files,
    compose_environment,
    compose_file_names,
    is_build_overlay,
    same_file,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

ROOT = Path(__file__).resolve().parents[1]
CANONICAL_FILE = "compose.yaml"
SOURCE_FILES = (CANONICAL_FILE, BUILD_OVERLAY)
# The names Compose loads by itself without -f, in its order; it takes the first one found.
OVERRIDE_FILES = (
    "compose.override.yml",
    "compose.override.yaml",
    "docker-compose.override.yml",
    "docker-compose.override.yaml",
)
REVISION_ENV = "QDASH_BUILD_REVISION"
# The options of `docker compose` before its command that take the next argument as their value.
VALUE_OPTIONS = frozenset(
    {
        "--ansi",
        "--env-file",
        "--file",
        "--parallel",
        "--profile",
        "--progress",
        "--project-directory",
        "--project-name",
        "--workdir",
        "-f",
        "-p",
    }
)
# Set by a Git hook, for example, these make Git answer for another repository than its directory.
GIT_REPOSITORY_ENVS = frozenset(
    {
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_CEILING_DIRECTORIES",
        "GIT_COMMON_DIR",
        "GIT_DIR",
        "GIT_INDEX_FILE",
        "GIT_OBJECT_DIRECTORY",
        "GIT_WORK_TREE",
    }
)
WARNING = (
    "source_compose.py: warning: {choice} compose.yaml without "
    "deploy/compose.build.yaml, so this runs the published images instead of building this "
    "checkout. Add deploy/compose.build.yaml after compose.yaml in {place}."
)


def env_file_options(arguments: Sequence[str]) -> list[str]:
    """The ``--env-file`` values before the Compose command; ``run --env-file`` is another option."""
    names: list[str] = []
    remaining = iter(arguments)
    for argument in remaining:
        if argument == "--" or not argument.startswith("-"):
            break
        option, separator, value = argument.partition("=")
        if not separator and option in VALUE_OPTIONS:
            value = next(remaining, "")
        if option == "--env-file" and value:
            names.append(value)
    return names


def project_settings(
    project: Path, environ: Mapping[str, str], arguments: Sequence[str] = ()
) -> dict[str, str]:
    """The variables Compose sees when it runs ``arguments`` in ``project``.

    ``--env-file`` options replace ``.env`` and ``COMPOSE_ENV_FILES``, as they do in Compose,
    which also reports a missing one.
    """
    named = env_file_options(arguments)
    if named:
        return compose_environment([project / name for name in named], environ)
    return compose_environment(compose_env_files(project, environ), environ)


def compose_files(
    project: Path, environ: Mapping[str, str], arguments: Sequence[str] = ()
) -> list[str]:
    """The ``-f`` files of the source stack, or none when ``COMPOSE_FILE`` chooses them."""
    # An empty COMPOSE_FILE chooses nothing; -f keeps Compose from reading it as a path.
    if project_settings(project, environ, arguments).get("COMPOSE_FILE", "") != "":
        return []
    override = [name for name in OVERRIDE_FILES if (project / name).is_file()]
    return [*SOURCE_FILES, *override[:1]]


def argument_files(arguments: list[str]) -> list[str]:
    """The files that ``-f`` or ``--file`` names among Compose's options before the subcommand.

    After the subcommand ``-f`` means something else, such as ``logs -f``.
    """
    files: list[str] = []
    remaining = iter(arguments)
    for argument in remaining:
        if not argument.startswith("-"):
            break
        name, equals, value = argument.partition("=")
        if name in VALUE_OPTIONS and not equals:
            value = next(remaining, "")
        elif name.startswith("-f") and name != "-f":
            # The attached short form, -fcompose.yaml.
            name, value = "-f", argument[2:]
        if name in ("-f", "--file") and value:
            files.append(value)
    return files


def effective_files(project: Path, environ: Mapping[str, str], arguments: list[str]) -> list[str]:
    """The files Compose loads, in order: any ``-f`` makes it ignore ``COMPOSE_FILE``."""
    named = [*compose_files(project, environ, arguments), *argument_files(arguments)]
    return named or compose_file_names(project_settings(project, environ, arguments))


def bypass_warning(
    project: Path, environ: Mapping[str, str], arguments: list[str] | None = None
) -> str | None:
    """A warning when the operator's files hold ``compose.yaml`` without the build overlay."""
    arguments = arguments or []
    files = effective_files(project, environ, arguments)
    if any(is_build_overlay(name, project) for name in files) or not any(
        same_file(project / name, project / CANONICAL_FILE) for name in files
    ):
        return None
    if argument_files(arguments):
        return WARNING.format(choice="the -f options select", place="the -f options")
    value = project_settings(project, environ, arguments)["COMPOSE_FILE"]
    return WARNING.format(choice=f"COMPOSE_FILE={value} selects", place="COMPOSE_FILE, or unset it")


def overlay_conflict(project: Path, environ: Mapping[str, str], arguments: list[str]) -> str | None:
    """Why the backend overlays among the files Compose would load cannot work, or None."""
    errors = backend_overlay_errors(project, effective_files(project, environ, arguments))
    return "\n".join(errors) or None


def compose_command(project: Path, environ: Mapping[str, str], arguments: list[str]) -> list[str]:
    """The ``docker compose`` command line that runs ``arguments`` on the source stack."""
    files = [part for name in compose_files(project, environ, arguments) for part in ("-f", name)]
    return ["docker", "compose", *files, *arguments]


def with_profile(
    project: Path, environ: Mapping[str, str], profile: str, arguments: Sequence[str] = ()
) -> dict[str, str]:
    """``environ`` with ``profile`` added to the ``COMPOSE_PROFILES`` Compose sees."""
    selected = project_settings(project, environ, arguments).get("COMPOSE_PROFILES", "")
    profiles = [name for name in selected.split(",") if name.strip()]
    return {**environ, "COMPOSE_PROFILES": ",".join([*profiles, profile])}


def checked_out_commit(project: Path, environ: Mapping[str, str]) -> str | None:
    """The commit checked out in ``project``, or None when Git cannot tell."""
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--show-toplevel", "HEAD"],  # noqa: S607 - git from PATH
            cwd=project,
            env={k: v for k, v in environ.items() if k not in GIT_REPOSITORY_ENVS},
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    lines = result.stdout.splitlines()
    # An exported source tree inside another repository must not get that repository's commit.
    if result.returncode != 0 or len(lines) != 2 or Path(lines[0]).resolve() != project.resolve():
        return None
    return lines[1]


def with_revision(
    project: Path, environ: Mapping[str, str], arguments: Sequence[str] = ()
) -> dict[str, str]:
    """``environ`` with the checked-out commit, unless the shell or an env file sets one."""
    if REVISION_ENV in project_settings(project, environ, arguments):
        return dict(environ)
    commit = checked_out_commit(project, environ)
    return dict(environ) if commit is None else {**environ, REVISION_ENV: commit}


def main() -> None:
    """Replace this process with ``docker compose``, run from the repository root."""
    environ, arguments = dict(os.environ), sys.argv[1:]
    try:
        if arguments[:1] == ["--add-profile"] and len(arguments) > 1:
            profile, arguments = arguments[1], arguments[2:]
            environ = with_profile(ROOT, environ, profile, arguments)
        command = compose_command(ROOT, environ, arguments)
        warning = bypass_warning(ROOT, environ, arguments)
        conflict = overlay_conflict(ROOT, environ, arguments)
        environ = with_revision(ROOT, environ, arguments)
    except MissingEnvFileError as err:
        sys.exit(str(err))
    if conflict is not None:
        sys.exit(conflict)
    if warning is not None:
        sys.stderr.write(warning + "\n")
        sys.stderr.flush()
    os.chdir(ROOT)
    os.execvpe(command[0], command, environ)  # noqa: S606 - no shell wanted


if __name__ == "__main__":
    main()
