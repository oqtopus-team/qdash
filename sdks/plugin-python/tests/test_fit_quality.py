"""Fit quality helpers: ``BaseTask.check_fit_quality`` and ``r2_quality_metrics``."""

from __future__ import annotations

import math
from typing import Any

import pytest
from pydantic import ValidationError
from typing_extensions import override

from qdash.plugin_sdk import BaseTask, PostProcessResult, RunResult, r2_quality_metrics


class _FitTask(BaseTask):
    name: str = "CheckFit"
    backend: str = "test"
    task_type: str = "qubit"
    r2_threshold: float = 0.7

    @override
    def run(self, backend: Any, qid: str) -> RunResult:
        return RunResult(raw_result=None)

    @override
    def postprocess(self, backend: Any, qid: str, run_result: RunResult) -> PostProcessResult:
        return PostProcessResult(output_parameters={})


def test_a_good_fit_may_be_stored() -> None:
    assert _FitTask().check_fit_quality(r2=0.95, value=1.5, parameter_name="tau") is None


@pytest.mark.parametrize(
    ("r2", "value"),
    [(math.nan, 1.0), (math.inf, 1.0), (0.9, math.nan), (0.9, -math.inf), (True, 1.0)],
)
def test_a_fit_with_a_non_finite_r2_or_value_is_refused(r2: Any, value: float) -> None:
    reason = _FitTask().check_fit_quality(r2=r2, value=value, parameter_name="tau")

    assert reason == f"the fit returned non-finite values (R²={r2}, tau={value})"


@pytest.mark.parametrize("r2", [0.7, 0.2, -1.0])
def test_a_fit_at_or_below_the_threshold_is_refused(r2: float) -> None:
    reason = _FitTask().check_fit_quality(r2=r2, value=1.0, parameter_name="tau")

    assert reason == f"R²={r2:.3f} is at or below the threshold 0.7"


def test_a_fit_at_the_edge_of_its_search_range_is_refused() -> None:
    reason = _FitTask().check_fit_quality(
        r2=0.99, value=1.0, parameter_name="center", at_bound=True
    )

    assert reason == "the fitted center lies at the edge of the sweep's search range"


def test_a_finite_r2_becomes_the_r2_metric() -> None:
    np = pytest.importorskip("numpy")

    assert r2_quality_metrics(0.0) == {"r2": 0.0}
    assert r2_quality_metrics(np.float64(0.91)) == {"r2": 0.91}
    assert type(r2_quality_metrics(np.float64(0.91))["r2"]) is float


@pytest.mark.parametrize("r2", [None, math.nan, math.inf, -math.inf, True, False, "0.9"])
def test_a_missing_or_invalid_r2_reports_no_metric(r2: Any) -> None:
    assert r2_quality_metrics(r2) == {}


def test_the_r2_metric_is_accepted_by_a_postprocess_result() -> None:
    result = PostProcessResult(output_parameters={}, quality_metrics=r2_quality_metrics(0.8))

    assert result.quality_metrics == {"r2": 0.8}


def test_a_run_result_carries_only_the_raw_result() -> None:
    assert set(RunResult.model_fields) == {"raw_result"}
    with pytest.raises(ValidationError, match=r"RunResult\.r2 was removed"):
        RunResult.model_validate({"raw_result": None, "r2": {"0": 0.9}})
    with pytest.raises(ValidationError, match="Extra inputs"):
        RunResult.model_validate({"raw_result": None, "fit": 0.9})
