from unittest.mock import MagicMock

import pytest

from qdash.workflow.calibtasks.results import RunResult
from qdash.workflow.engine.task.postprocess_policy import R2_PASSED, evaluate_r2
from qdash.workflow.engine.task.result_processor import TaskResultProcessor


def _task(threshold: float = 0.7) -> MagicMock:
    task = MagicMock()
    task.get_name.return_value = "CheckRabi"
    task.r2_threshold = threshold
    return task


def test_evaluate_r2_passes_run_without_r2() -> None:
    result = evaluate_r2(TaskResultProcessor(), _task(), RunResult(raw_result=None), "0")

    assert result is R2_PASSED


def test_evaluate_r2_fails_silently_when_qid_value_missing() -> None:
    run_result = RunResult(raw_result=None, r2={"1": 0.99})

    result = evaluate_r2(TaskResultProcessor(), _task(), run_result, "0")

    assert result.passed is False
    result.raise_if_failed()


def test_evaluate_r2_defers_error_for_low_value() -> None:
    run_result = RunResult(raw_result=None, r2={"0": 0.5})

    result = evaluate_r2(TaskResultProcessor(), _task(), run_result, "0")

    assert result.passed is False
    with pytest.raises(
        ValueError, match=r"CheckRabi R² value too low: 0\.5000 \(threshold = 0\.7\)"
    ):
        result.raise_if_failed()


def test_evaluate_r2_passes_value_above_threshold() -> None:
    run_result = RunResult(raw_result=None, r2={"0": 0.95})

    assert evaluate_r2(TaskResultProcessor(), _task(), run_result, "0") is R2_PASSED
