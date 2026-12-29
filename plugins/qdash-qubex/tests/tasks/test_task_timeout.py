"""Qubex tasks run without a Prefect task timeout.

A hardware run such as a multi-MUX ``parallel_batch`` spectroscopy legitimately
takes hours, and a Prefect timeout cannot interrupt a blocking hardware call: it
only abandons the run while the hardware keeps measuring.
"""

import ast
import importlib
from pathlib import Path

import pytest

import qdash_qubex.tasks
from qdash.plugin_sdk import BaseTask

TEMPLATES = Path(qdash_qubex.tasks.__file__).resolve().parents[1] / "templates"
QUBEX_TASKS = {task.name: task for task in qdash_qubex.tasks.ALL_TASKS}


def _template_task_names(path: Path) -> set[str]:
    literals = {
        node.value
        for node in ast.walk(ast.parse(path.read_text()))
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    }
    return literals & set(QUBEX_TASKS)


@pytest.mark.parametrize(
    "template", sorted(path.stem for path in TEMPLATES.glob("*.py") if path.stem != "__init__")
)
def test_every_task_a_template_runs_has_no_timeout(template: str) -> None:
    names = _template_task_names(TEMPLATES / f"{template}.py")

    assert {name: QUBEX_TASKS[name].timeout for name in names} == dict.fromkeys(names)


@pytest.mark.parametrize(
    ("module", "tasks"),
    [("bringupv2", "BRINGUPV2_TASKS"), ("bringupv3", "BRINGUPV3_TASKS")],
)
def test_bringup_tasks_have_no_timeout(module: str, tasks: str) -> None:
    calls = getattr(importlib.import_module(f"qdash_qubex.templates.{module}"), tasks)

    assert len(calls) == 5
    assert [QUBEX_TASKS[call.name].timeout for call in calls] == [None] * 5


def test_the_sdk_default_timeout_is_unchanged() -> None:
    assert BaseTask.timeout == 60 * 120
