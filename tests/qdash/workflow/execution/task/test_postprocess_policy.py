from unittest.mock import MagicMock

import pytest

from qdash.plugin_sdk import PostProcessResult
from qdash.workflow.execution.task.results.postprocess_policy import R2_PASSED, evaluate_r2
from qdash.workflow.execution.task.results.result_processor import TaskResultProcessor


def _task(threshold: float = 0.7) -> MagicMock:
    task = MagicMock()
    task.get_name.return_value = "CheckRabi"
    task.r2_threshold = threshold
    return task


def _reporting(r2: float) -> PostProcessResult:
    return PostProcessResult(output_parameters={}, quality_metrics={"r2": r2})


def test_evaluate_r2_passes_a_result_without_r2() -> None:
    result = PostProcessResult(output_parameters={})

    assert evaluate_r2(TaskResultProcessor(), _task(), "0", result) is R2_PASSED
    assert evaluate_r2(TaskResultProcessor(), _task(), "0", None) is R2_PASSED


def test_evaluate_r2_defers_error_for_low_value() -> None:
    result = evaluate_r2(TaskResultProcessor(), _task(), "0", _reporting(0.5))

    assert result.passed is False
    with pytest.raises(
        ValueError, match=r"CheckRabi R² value too low: 0\.5000 \(threshold = 0\.7\)"
    ):
        result.raise_if_failed()


def test_evaluate_r2_passes_value_above_threshold() -> None:
    assert evaluate_r2(TaskResultProcessor(), _task(), "0", _reporting(0.95)) is R2_PASSED
