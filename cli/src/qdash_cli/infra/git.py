"""Changed files of a git working tree, read through the command runner."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from qdash_cli.infra.runtime import RuntimeContext

# The status of a removed path; there is nothing left to copy.
_DELETED = "D"


def parse_porcelain(output: str) -> list[str]:
    """Return the paths ``git status --porcelain=v1 -z`` lists as added, changed, or untracked.

    Paths stay relative to the repository root. A rename or copy names its new path, and a
    deleted path is left out.
    """
    entries = output.split("\0")
    paths: list[str] = []
    index = 0
    while index < len(entries):
        entry = entries[index]
        index += 1
        if len(entry) < 4:
            continue
        status, path = entry[:2], entry[3:]
        if status[0] in "RC":
            # The original path follows as its own entry.
            index += 1
        if _DELETED in status:
            continue
        paths.append(path)
    return paths


def changed_files(runtime: RuntimeContext, directory: Path, pathspec: str) -> list[Path] | None:
    """Return the added, changed, and untracked files under ``directory / pathspec``.

    The paths are absolute. None means they cannot be told: git is missing, or
    ``directory`` is not inside a git working tree. Ignored files are never listed.
    """
    if runtime.runner.which("git") is None:
        return None
    top = runtime.runner.run(["git", "-C", str(directory), "rev-parse", "--show-toplevel"])
    if not top.ok or not top.stdout.strip():
        return None
    status = runtime.runner.run(
        [
            "git",
            "-C",
            str(directory),
            "status",
            "--porcelain=v1",
            "-z",
            "--untracked-files=all",
            "--",
            pathspec,
        ]
    )
    if not status.ok:
        return None
    # Resolved like the caller's paths, so a symlinked temporary directory still compares.
    root = Path(top.stdout.strip()).resolve()
    return [root / path for path in parse_porcelain(status.stdout)]
