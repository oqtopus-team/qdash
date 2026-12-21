"""Static checks of project-defined task sources."""

from __future__ import annotations

import textwrap

import pytest

from qdash.api.lib.task_catalog import analyze_user_task_source


def check(source: str, task_name: str | None = None) -> list[str]:
    analysis = analyze_user_task_source(
        textwrap.dedent(source), backend="qubex", task_name=task_name
    )
    return [str(problem) for problem in analysis.problems]


def test_reads_the_one_task_a_source_declares() -> None:
    analysis = analyze_user_task_source(
        textwrap.dedent(
            '''
            from qdash_qubex.tasks.base import QubexTask


            class LabProbe(QubexTask):
                """Probe."""

                name = "LabProbe"
                task_type = "qubit"
            '''
        ),
        backend="qubex",
    )

    assert analysis.ok
    assert analysis.task is not None
    assert analysis.task.name == "LabProbe"
    assert analysis.task.description == "Probe."
    assert analysis.task.file_path == "user-tasks/qubex/LabProbe.py"


@pytest.mark.parametrize(
    ("source", "problem"),
    [
        (
            """
            class A(Base):
                name = "A"
            class B(Base):
                name = "B"
            """,
            "declares 2 tasks (A, B); register one task",
        ),
        (
            """
            def factory():
                class Inner(Base):
                    name = "Inner"
            """,
            "Task class Inner must be defined at module level",
        ),
        (
            """
            class Bare:
                name = "Bare"
            """,
            "line 2: Task class Bare must subclass BaseTask",
        ),
        (
            """
            class Other(Base):
                name = "Other"
                backend = "qubex_emulator"
            """,
            'sets backend = "qubex_emulator", but the task is registered for backend "qubex"',
        ),
        (
            """
            class Odd(Base):
                name = "has space"
            """,
            'Task name "has space" must start with a letter',
        ),
        (
            """
            class Documented(Base):
                name = "Documented"
                documentation = TaskDocumentation(description=f"{x}")
            """,
            "Documented: TaskDocumentation.description must be a string literal",
        ),
    ],
)
def test_rejects_sources_the_worker_could_not_register(source: str, problem: str) -> None:
    problems = check(source)

    assert any(problem in item for item in problems), problems


def test_the_registered_name_must_match_the_class() -> None:
    assert check('class A(Base):\n    name = "A"\n', task_name="B") == [
        'line 1: Task class A sets name = "A", but the task is registered as "B"'
    ]


def test_syntax_errors_carry_their_position() -> None:
    analysis = analyze_user_task_source("x = (\n", backend="qubex")

    assert analysis.task is None
    assert analysis.problems[0].line == 1
    assert analysis.problems[0].message.startswith("Invalid Python syntax")
