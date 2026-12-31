"""A postprocess result's ``quality_metrics`` are recorded, and its R² is judged.

``PostProcessResult.quality_metrics["r2"]`` is recorded on the task even when the result is
rejected, and fails the result when it is at or below the task's ``r2_threshold``. Storage is
faked by the fault-injection harness.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import MagicMock

import pytest

from qdash.common.plugins import clear_event_bus
from qdash.datamodel.quality_metrics import QUALITY_METRIC_R2
from qdash.datamodel.task import TaskStatusModel
from qdash.plugin_sdk import PostProcessResult
from qdash.workflow.execution.task.results.postprocess_policy import R2_PASSED, evaluate_r2
from qdash.workflow.execution.task.results.result_processor import TaskResultProcessor
from tests.qdash.workflow.execution.task.test_postprocess_fault_injection import (
    _Harness,
    _result,
    _Task,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from qdash.workflow.execution.task.types import TaskExecutionResult


@pytest.fixture(autouse=True)
def _isolated_event_bus() -> Iterator[None]:
    clear_event_bus()
    yield
    clear_event_bus()


def _policy_task(threshold: float = 0.7) -> MagicMock:
    task = MagicMock()
    task.get_name.return_value = "CheckRabi"
    task.r2_threshold = threshold
    return task


def _metrics(r2: float, **others: float) -> PostProcessResult:
    return PostProcessResult(output_parameters={}, quality_metrics={"r2": r2, **others})


def _execute(harness: _Harness, task: _Task, qid: str) -> TaskExecutionResult:
    _, result = harness.runner.execute(
        cast("Any", task), cast("Any", harness.backend), qid, execution_record=harness.record
    )
    return result


class TestEvaluateR2:
    def test_a_postprocess_r2_at_the_threshold_fails(self) -> None:
        evaluation = evaluate_r2(TaskResultProcessor(), _policy_task(), "0", _metrics(0.7))

        assert evaluation.passed is False
        with pytest.raises(ValueError, match=r"R² value too low: 0\.7000 \(threshold = 0\.7\)"):
            evaluation.raise_if_failed()

    def test_a_result_with_other_metrics_but_no_r2_passes(self) -> None:
        no_r2 = PostProcessResult(output_parameters={}, quality_metrics={"chi2": 1.0})

        assert evaluate_r2(TaskResultProcessor(), _policy_task(), "0", no_r2) is R2_PASSED

    def test_a_postprocess_r2_changed_after_validation_fails_as_not_finite(self) -> None:
        mutated = _metrics(0.9)
        mutated.quality_metrics["r2"] = math.nan

        evaluation = evaluate_r2(TaskResultProcessor(), _policy_task(), "0", mutated)

        assert evaluation.passed is False
        with pytest.raises(ValueError, match="not finite"):
            evaluation.raise_if_failed()


class TestExecution:
    def test_a_good_postprocess_r2_accepts_the_result(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        harness = _Harness(monkeypatch, ["0"])
        task = _Task({"0": _result(value=5.3, quality_metrics={"r2": 0.97})})

        result = _execute(harness, task, "0")

        assert result.success is True
        assert result.r2 == {"0": 0.97}
        harness.assert_completed_with("0", 5.3)
        assert harness.task("0").quality_metrics == {QUALITY_METRIC_R2: 0.97}

    def test_a_low_postprocess_r2_rejects_the_result_and_is_recorded(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        harness = _Harness(monkeypatch, ["0"])
        task = _Task({"0": _result(value=5.3, quality_metrics={"r2": 0.3, "chi2": 2.5})})

        with pytest.raises(ValueError, match=r"R² value too low: 0\.3000"):
            harness.execute(task, "0")

        harness.assert_failed_without_outputs("0")
        assert harness.task("0").quality_metrics == {QUALITY_METRIC_R2: 0.3, "chi2": 2.5}
        # The rejected result still updates its calibration note.
        assert harness.notes.updates == ["0"]

    def test_a_rejected_result_keeps_its_metrics(self, monkeypatch: pytest.MonkeyPatch) -> None:
        harness = _Harness(monkeypatch, ["0"])
        rejected = _result(
            value=5.3, validation_error="no dip found", quality_metrics={"r2": 0.95, "chi2": 1.5}
        )
        task = _Task({"0": rejected})

        with pytest.raises(ValueError, match="no dip found"):
            harness.execute(task, "0")

        harness.assert_failed_without_outputs("0")
        assert harness.task("0").quality_metrics == {QUALITY_METRIC_R2: 0.95, "chi2": 1.5}

    def test_a_result_without_r2_is_accepted_and_records_its_other_metrics(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        harness = _Harness(monkeypatch, ["0"])
        task = _Task({"0": _result(value=5.3, quality_metrics={"chi2": 1.5})})

        result = _execute(harness, task, "0")

        assert result.success is True
        assert result.r2 is None
        harness.assert_completed_with("0", 5.3)
        assert harness.task("0").quality_metrics == {"chi2": 1.5}

    def test_a_metric_changed_to_nan_after_validation_is_not_stored(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        harness = _Harness(monkeypatch, ["0"])
        mutated = _result(value=5.3, quality_metrics={"r2": 0.9})
        mutated.quality_metrics["r2"] = math.nan
        task = _Task({"0": mutated})

        with pytest.raises(ValueError, match="R² value is not finite"):
            harness.execute(task, "0")

        harness.assert_failed_without_outputs("0")
        assert QUALITY_METRIC_R2 not in harness.task("0").quality_metrics

    def test_each_batch_qid_is_judged_on_its_own_postprocess_r2(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        harness = _Harness(monkeypatch, ["0", "1"])
        task = _Task(
            {
                "0": _result(value=5.3, quality_metrics={"r2": 0.95}),
                "1": _result(value=5.4, quality_metrics={"r2": 0.2}),
            }
        )

        results = harness.execute_batch(task)

        assert results["0"].success is True
        assert results["0"].r2 == {"0": 0.95}
        assert results["1"].success is False
        assert results["1"].r2 == {"1": 0.2}
        assert "R² value too low" in results["1"].message
        harness.assert_completed_with("0", 5.3)
        harness.assert_failed_without_outputs("1")
        assert harness.task("0").quality_metrics == {QUALITY_METRIC_R2: 0.95}
        assert harness.task("1").quality_metrics == {QUALITY_METRIC_R2: 0.2}
        assert harness.task("1").status == TaskStatusModel.FAILED
