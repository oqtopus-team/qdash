"""Tests for Qubex task output validation helpers."""

from typing import Any

import numpy as np
import pytest

from qdash.workflow.calibtasks.qubex._runtime.validation import finite_value_error


@pytest.mark.parametrize("value", [True, False, np.True_])
def test_finite_value_error_rejects_bools(value: Any) -> None:
    assert finite_value_error(value, "zeta") == f"zeta is not numeric: {value}"


@pytest.mark.parametrize("value", [0.00002, "0.00002", np.float64(1.5), 0])
def test_finite_value_error_accepts_finite_numbers(value: Any) -> None:
    assert finite_value_error(value, "zeta") is None
