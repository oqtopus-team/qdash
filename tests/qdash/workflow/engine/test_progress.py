"""Tests for backend-independent progress helpers."""

from contextlib import nullcontext
from types import SimpleNamespace
from typing import Any, cast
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


def test_batch_progress_is_one_write_for_all_qids() -> None:
    from contextlib import contextmanager

    from qdash.plugin_sdk import TaskProgress
    from qdash.workflow.engine.progress import capture_task_progress

    reporters: list[Any] = []

    @contextmanager
    def capture_progress(report: Any, **_kwargs: Any) -> Any:
        reporters.append(report)
        yield

    backend = SimpleNamespace(capture_progress=capture_progress)
    models = {qid: SimpleNamespace(task_id=f"task-{qid}", note={}) for qid in ("0", "1", "2")}
    state_manager = MagicMock()
    state_manager.get_task.side_effect = lambda _name, _type, qid: models[qid]
    history_recorder = MagicMock()
    task = _task("CheckRabi", get_task_type=lambda: "qubit")
    progress = TaskProgress(
        current=1,
        total=4,
        description="sweep",
        elapsed_seconds=1.0,
        eta_seconds=3.0,
        updated_at="2026-12-22T00:00:00+00:00",
    )

    with capture_task_progress(
        backend=cast("Any", backend),
        task=cast("Any", task),
        qids=["0", "1", "2"],
        state_manager=state_manager,
        history_recorder=history_recorder,
        project_id="p1",
    ):
        reporters[0](progress)

    history_recorder.update_progress.assert_called_once_with(
        project_id="p1", task_ids=["task-0", "task-1", "task-2"], progress=progress
    )
    assert all(model.note == {"progress": progress.to_dict()} for model in models.values())
