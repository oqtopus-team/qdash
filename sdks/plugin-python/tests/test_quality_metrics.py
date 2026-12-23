"""PostProcessResult.quality_metrics accepts only finite numbers."""

from __future__ import annotations

import math
from collections import UserDict
from collections.abc import Iterator, Mapping
from decimal import Decimal

import pytest
from pydantic import ValidationError
from typing_extensions import override

from qdash.plugin_sdk import PostProcessResult


def test_quality_metrics_default_to_empty() -> None:
    assert PostProcessResult(output_parameters={}).quality_metrics == {}


def test_finite_numbers_are_kept_as_floats() -> None:
    result = PostProcessResult(output_parameters={}, quality_metrics={"r2": 1, "chi2": 0.0})

    assert result.quality_metrics == {"r2": 1.0, "chi2": 0.0}
    assert all(isinstance(value, float) for value in result.quality_metrics.values())


@pytest.mark.parametrize(
    "value",
    [True, False, math.nan, math.inf, -math.inf, "0.9", None, Decimal("0.9")],
)
def test_invalid_metrics_are_refused(value: object) -> None:
    with pytest.raises(ValidationError, match="r2"):
        PostProcessResult(output_parameters={}, quality_metrics={"r2": value})


def test_numpy_numbers_pass_and_numpy_bools_are_refused() -> None:
    np = pytest.importorskip("numpy")

    result = PostProcessResult(output_parameters={}, quality_metrics={"r2": np.float64(0.91)})
    assert result.quality_metrics == {"r2": 0.91}

    with pytest.raises(ValidationError, match="r2"):
        PostProcessResult(output_parameters={}, quality_metrics={"r2": np.bool_(True)})
    with pytest.raises(ValidationError, match="r2"):
        PostProcessResult(output_parameters={}, quality_metrics={"r2": np.float64("nan")})


def test_a_rejected_result_keeps_its_metrics() -> None:
    result = PostProcessResult(
        output_parameters={}, validation_error="fit failed", quality_metrics={"r2": 0.2}
    )

    assert result.quality_metrics == {"r2": 0.2}


class _ReadOnlyMetrics(Mapping[str, object]):
    """A mapping that is not a dict, as a plugin may build its metrics."""

    def __init__(self, data: dict[str, object]) -> None:
        self._data = data

    @override
    def __getitem__(self, key: str) -> object:
        return self._data[key]

    @override
    def __iter__(self) -> Iterator[str]:
        return iter(self._data)

    @override
    def __len__(self) -> int:
        return len(self._data)


@pytest.mark.parametrize("factory", [UserDict, _ReadOnlyMetrics], ids=["UserDict", "Mapping"])
@pytest.mark.parametrize("value", [True, "0.9", math.nan, math.inf])
def test_a_mapping_that_is_not_a_dict_is_checked_too(factory: type, value: object) -> None:
    with pytest.raises(ValidationError, match="r2"):
        PostProcessResult(output_parameters={}, quality_metrics=factory({"r2": value}))


@pytest.mark.parametrize("factory", [UserDict, _ReadOnlyMetrics], ids=["UserDict", "Mapping"])
def test_finite_metrics_in_any_mapping_become_a_plain_dict(factory: type) -> None:
    result = PostProcessResult(
        output_parameters={}, quality_metrics=factory({"r2": 0.93, "chi2": 2})
    )

    assert type(result.quality_metrics) is dict
    assert result.quality_metrics == {"r2": 0.93, "chi2": 2.0}


def test_a_metric_name_must_be_a_string() -> None:
    with pytest.raises(ValidationError, match="names must be strings"):
        PostProcessResult(output_parameters={}, quality_metrics={1: 0.9})
