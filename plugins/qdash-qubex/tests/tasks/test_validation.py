"""Tests for Qubex task output validation helpers."""

from typing import Any

import numpy as np
import pytest

from qdash_qubex.tasks._runtime.validation import (
    finite_value_error,
    require_mapping,
    validate_shots_interval,
)


@pytest.mark.parametrize("value", [True, False, np.True_])
def test_finite_value_error_rejects_bools(value: Any) -> None:
    assert finite_value_error(value, "zeta") == f"zeta is not numeric: {value}"


@pytest.mark.parametrize("value", [0.00002, "0.00002", np.float64(1.5), 0])
def test_finite_value_error_accepts_finite_numbers(value: Any) -> None:
    assert finite_value_error(value, "zeta") is None


@pytest.mark.parametrize(
    ("shots", "interval", "minimum", "message"),
    [
        (0, 1024, 1, "shots must be positive"),
        (1, 1024, 2, "shots must be at least two"),
        (1024, 0.0, 1, "interval must be finite and positive"),
        (1024, float("nan"), 1, "interval must be finite and positive"),
        (1024, float("inf"), 1, "interval must be finite and positive"),
    ],
)
def test_validate_shots_interval_rejects_unusable_values(
    shots: Any, interval: Any, minimum: int, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        validate_shots_interval(shots, interval, minimum_shots=minimum)


def test_validate_shots_interval_returns_qubex_types() -> None:
    shots, interval = validate_shots_interval(np.int64(2048), "1024")

    assert (shots, interval) == (2048, 1024.0)
    assert type(shots) is int
    assert type(interval) is float


def test_require_mapping_names_the_result_field() -> None:
    data = {"snr": {}}

    assert require_mapping(data, "data", owner="CPMG") is data
    with pytest.raises(TypeError, match="CPMG result field 'snr' must be a mapping"):
        require_mapping([], "snr", owner="CPMG")
