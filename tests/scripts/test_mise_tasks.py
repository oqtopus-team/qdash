"""mise.toml keeps the main entrypoints and includes the task files of mise/tasks."""

import tomllib

from tests.mise_tasks import MISE_TASKS, ROOT

CONFIG = tomllib.loads((ROOT / "mise.toml").read_text())


def test_every_task_file_is_included() -> None:
    """`includes` replaces the default mise/tasks directory, so an unlisted file is ignored."""
    files = [path.relative_to(ROOT).as_posix() for path in (ROOT / "mise/tasks").iterdir()]
    assert sorted(CONFIG["task_config"]["includes"]) == sorted(files)


def test_every_task_has_a_description_and_a_command() -> None:
    """A `[tasks.<name>]` table in an included file would define one task named `tasks`."""
    assert [
        name for name, task in MISE_TASKS.items() if not (task.get("description") and task["run"])
    ] == []


def test_mise_toml_defines_the_main_entrypoints() -> None:
    assert set(CONFIG["tasks"]) == {
        "setup",
        "sync",
        "dev",
        "dev-core",
        "dev-agent",
        "dev-api",
        "lab",
        "check",
        "check-core",
        "check-full",
    }


def test_check_full_locks_without_dependencies() -> None:
    """Dependencies would run outside the lock; the full check builds inside it."""
    task = MISE_TASKS["check-full"]
    assert task["lock"] is True
    assert "depends" not in task
