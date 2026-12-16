"""Tests for backend-independent progress helpers."""

from contextlib import nullcontext
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

from qdash.plugin_sdk import ProgressPlan
from qdash.workflow.engine.progress import capture_backend_progress, resolve_progress_plan


def _task(name: str, **attrs: Any) -> SimpleNamespace:
    return SimpleNamespace(get_name=lambda: name, run_parameters={}, **attrs)


def test_task_supplied_plan_is_used() -> None:
    plan = ProgressPlan(1, 9)
    task = _task("AnyTask", get_progress_plan=lambda: plan)

    assert resolve_progress_plan(task) is plan


def test_engine_keeps_no_plans_keyed_by_task_name() -> None:
    assert resolve_progress_plan(_task("CheckRamsey")) is None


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
    plan = ProgressPlan(2, 2)
    task = _task("AnyTask", get_progress_plan=lambda: plan)

    capture_backend_progress(backend, task, lambda: report)

    backend.capture_progress.assert_called_once_with(report, task_name="AnyTask", plan=plan)
