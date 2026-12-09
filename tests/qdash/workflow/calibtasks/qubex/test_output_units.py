"""Tests for converting Qubex GHz results to declared output units."""

import math
from typing import Any

import numpy as np
import pytest

from qdash.common.units import Unit
from qdash.workflow.calibtasks.qubex._runtime.output_units import from_ghz, to_ghz


@pytest.mark.parametrize(
    ("value", "unit", "expected"),
    [
        (0.00002, Unit.kHz, 20.0),
        ("0.00002", Unit.kHz, 20.0),
        (np.float64(-0.33), Unit.MHz, -330.0),
        (0, Unit.MHz, 0.0),
    ],
)
def test_from_ghz_converts_finite_numbers(value: Any, unit: Unit, expected: float) -> None:
    assert from_ghz(value, unit) == pytest.approx(expected)


@pytest.mark.parametrize("value", [None, True, np.True_, math.nan, math.inf, "bad", "nan"])
def test_from_ghz_returns_none_for_unreadable_values(value: Any) -> None:
    assert from_ghz(value, Unit.kHz) is None


def test_to_ghz() -> None:
    assert to_ghz(-330.0, Unit.MHz) == pytest.approx(-0.33)
