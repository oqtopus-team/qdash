"""Tests for backend-independent progress helpers."""

from contextlib import nullcontext
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from qdash.datamodel.task import RunParameterModel
from qdash.workflow.engine.progress import (
    ProgressPlan,
    capture_backend_progress,
    resolve_progress_plan,
)


def _task(name: str, **attrs: Any) -> SimpleNamespace:
    return SimpleNamespace(get_name=lambda: name, run_parameters={}, **attrs)


def test_task_supplied_plan_takes_precedence_over_name_table() -> None:
    plan = ProgressPlan(1, 9)
    task = _task("CheckRamsey", get_progress_plan=lambda: plan)

    assert resolve_progress_plan(task) is plan


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("CheckRamsey", ProgressPlan(2, 2)),
        ("CreateDRAGPIPulse", ProgressPlan(4, 4)),
        ("CheckCrossResonance", ProgressPlan(4, 8)),
        ("CheckRabi", None),
    ],
)
def test_fixed_plans_are_looked_up_by_task_name(name: str, expected: ProgressPlan | None) -> None:
    assert resolve_progress_plan(_task(name)) == expected


def test_averaged_tasks_plan_one_phase_per_run() -> None:
    task = _task("CheckT1Average")
    task.run_parameters["n_runs"] = RunParameterModel(value=3, value_type="int")

    assert resolve_progress_plan(task) == ProgressPlan(3, 3)


def test_unsupported_backend_skips_reporter_and_plan() -> None:
    create_reporter = MagicMock()
    task = MagicMock()

    context = capture_backend_progress(object(), task, create_reporter)

    assert isinstance(context, nullcontext)
    create_reporter.assert_not_called()
    task.get_name.assert_not_called()


def test_supported_backend_receives_reporter_and_plan() -> None:
    report = MagicMock()
    backend = MagicMock()
    task = _task("CheckRamsey")

    capture_backend_progress(backend, task, lambda: report)

    backend.capture_progress.assert_called_once_with(
        report, task_name="CheckRamsey", plan=ProgressPlan(2, 2)
    )
