"""Tests for converting Qubex GHz results to declared output units."""

import math
from typing import Any

import numpy as np
import pytest

from qdash.plugin_sdk import Unit
from qdash_qubex.tasks._runtime.output_units import from_ghz, from_ns, to_ghz, to_ns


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


@pytest.mark.parametrize(
    ("value", "unit", "expected"),
    [(25_500.0, Unit.us, 25.5), (np.float64(1_000.0), Unit.us, 1.0), (0, Unit.us, 0.0)],
)
def test_from_ns_converts_qubex_times(value: Any, unit: Unit, expected: float) -> None:
    assert from_ns(value, unit) == expected


def test_to_ns_converts_declared_times_to_qubex() -> None:
    assert to_ns(25.5, Unit.us) == 25_500.0
    assert to_ns(0.5, "us") == 500.0


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf])
def test_time_conversions_keep_non_finite_values_visible(value: float) -> None:
    # Output validation must still see and reject them; they are never coerced.
    assert from_ns(value, Unit.us) is not None
    assert math.isnan(from_ns(value, Unit.us)) == math.isnan(value)
    assert math.isnan(to_ns(value, Unit.us)) == math.isnan(value)
