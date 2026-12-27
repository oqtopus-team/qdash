"""The Qubex fit-R² helpers refuse a bool instead of reading it as a perfect fit."""

import math
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import numpy as np
import pytest

from qdash.plugin_sdk import PostProcessResult, RunResult
from qdash_qubex.tasks._runtime.fit_quality import (
    best_r2,
    mean_r2,
    optional_r2,
    reports_fit_r2,
    weakest_r2,
    with_fit_r2,
)
from qdash_qubex.tasks.one_qubit_coarse.check_t1_average import CheckT1Average
from qdash_qubex.tasks.one_qubit_coarse.check_t2_echo_average import CheckT2EchoAverage

if TYPE_CHECKING:
    from qdash_qubex.backend import QubexBackend
    from qdash_qubex.tasks.base import QubexTask

BOOL_R2 = [True, False, np.True_, np.False_]


def _is_nan(value: float | None) -> bool:
    return value is not None and math.isnan(value)


def _task() -> "QubexTask":
    return cast("QubexTask", SimpleNamespace(name="CheckFit"))


@pytest.mark.parametrize("flag", BOOL_R2, ids=repr)
def test_optional_r2_reads_a_bool_as_nan(flag: Any) -> None:
    assert _is_nan(optional_r2(flag))


@pytest.mark.parametrize("value", ["0.9", [0.9], object()], ids=["str", "list", "object"])
def test_optional_r2_reads_a_non_number_as_nan(value: Any) -> None:
    assert _is_nan(optional_r2(value))


@pytest.mark.parametrize(
    ("value", "expected"), [(None, None), (0, 0.0), (0.9, 0.9), (np.float32(0.5), 0.5)]
)
def test_optional_r2_keeps_a_real_number_and_a_missing_r2(value: Any, expected: Any) -> None:
    assert optional_r2(value) == expected


@pytest.mark.parametrize("flag", BOOL_R2, ids=repr)
def test_best_r2_never_picks_a_bool(flag: Any) -> None:
    assert best_r2([flag, 0.1]) == 0.1
    assert best_r2([0.1, flag]) == 0.1
    assert _is_nan(best_r2([flag, None]))
    assert _is_nan(best_r2([flag, flag]))


def test_best_r2_without_any_r2_is_missing() -> None:
    assert best_r2([None, None]) is None
    assert best_r2([0.4, math.nan, 0.8]) == 0.8


@pytest.mark.parametrize("flag", BOOL_R2, ids=repr)
def test_weakest_r2_refuses_any_bool(flag: Any) -> None:
    assert _is_nan(weakest_r2([flag, 0.95]))
    assert _is_nan(weakest_r2([0.95, flag]))
    assert _is_nan(weakest_r2([flag, flag]))


def test_weakest_r2_is_missing_when_any_fit_is() -> None:
    assert weakest_r2([0.9, None]) is None
    assert weakest_r2([]) is None
    assert weakest_r2([0.9, 0.7]) == 0.7


@pytest.mark.parametrize("flag", BOOL_R2, ids=repr)
def test_mean_r2_refuses_any_bool(flag: Any) -> None:
    # np.mean([True, False]) is 0.5, an R² no fit produced.
    assert _is_nan(mean_r2([flag, 0.9]))
    assert _is_nan(mean_r2(np.array([flag, flag])))


def test_mean_r2_averages_real_fits() -> None:
    assert mean_r2([0.9, 0.7]) == pytest.approx(0.8)
    assert mean_r2([]) is None
    assert _is_nan(mean_r2([0.9, None]))


@pytest.mark.parametrize("flag", BOOL_R2, ids=repr)
def test_with_fit_r2_rejects_a_bool_reaching_it_directly(flag: Any) -> None:
    result = with_fit_r2(_task(), PostProcessResult(output_parameters={}), flag)

    assert result.quality_metrics == {}
    assert result.validation_error is not None
    assert "CheckFit R² value is not finite" in result.validation_error


@pytest.mark.parametrize("flag", BOOL_R2, ids=repr)
def test_reports_fit_r2_rejects_a_bool_fit_r2(flag: Any) -> None:
    class _Task:
        name = "CheckFit"

        def fit_r2(self, _backend: Any, _qid: str, result: Any) -> float | None:
            return optional_r2(result["r2"])

        @reports_fit_r2
        def postprocess(self, backend: Any, qid: str, run_result: RunResult) -> PostProcessResult:
            return PostProcessResult(output_parameters={})

    result = _Task().postprocess(None, "0", RunResult(raw_result={"r2": flag}))

    assert result.quality_metrics == {}
    assert result.validation_error == "CheckFit R² value is not finite: nan"


@pytest.mark.parametrize("task_class", [CheckT1Average, CheckT2EchoAverage])
@pytest.mark.parametrize("flag", BOOL_R2, ids=repr)
def test_an_averaging_task_refuses_a_boolean_r2(task_class: type["QubexTask"], flag: Any) -> None:
    backend = cast("QubexBackend", SimpleNamespace())

    assert _is_nan(task_class().fit_r2(backend, "0", {"r2_values": [0.95, flag]}))
