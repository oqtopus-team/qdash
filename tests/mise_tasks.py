"""The mise tasks of this repository: those in mise.toml and in the files it includes."""

import tomllib
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


def load_mise_tasks() -> dict[str, dict[str, Any]]:
    """Return every task by name.

    An included file holds the task tables at its top level, without the `tasks` prefix.

    Raises:
        ValueError: when two files define the same task, because mise would silently keep one.
    """
    config = tomllib.loads((ROOT / "mise.toml").read_text())
    tasks: dict[str, dict[str, Any]] = dict(config["tasks"])
    for path in config["task_config"]["includes"]:
        included = tomllib.loads((ROOT / path).read_text())
        if duplicates := tasks.keys() & included.keys():
            raise ValueError(f"{path} redefines the tasks {sorted(duplicates)}")
        tasks.update(included)
    return tasks


MISE_TASKS = load_mise_tasks()
