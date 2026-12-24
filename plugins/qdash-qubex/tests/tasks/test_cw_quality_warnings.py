"""The frequency edge warning the Qubex CW tasks attach to accepted results."""

from typing import Any

import numpy as np
import pytest

from qdash.plugin_sdk import TaskWarning
from qdash_qubex.tasks.cw._quality_warnings import (
    FREQUENCY_NEAR_WINDOW_EDGE,
    frequency_edge_warning,
)


def test_frequency_edge_warning_flags_a_frequency_within_5_mhz_of_a_bound() -> None:
    warning = frequency_edge_warning(7.004, 7.0, 7.5, range_name="window")

    assert isinstance(warning, TaskWarning)
    assert warning.code == FREQUENCY_NEAR_WINDOW_EDGE
    assert warning.message == (
        "coarse_qubit_frequency=7.004 GHz is 4.0 MHz from the window [7, 7.5] GHz"
    )


def test_frequency_edge_warning_includes_a_bound_exactly_5_mhz_away() -> None:
    assert frequency_edge_warning(7.495, 7.0, 7.5, range_name="sweep") is not None


@pytest.mark.parametrize(
    ("frequency", "low", "high"),
    [
        (7.25, 7.0, 7.5),
        (7.006, 7.0, 7.5),
        (float("nan"), 7.0, 7.5),
        (7.0, 7.0, float("inf")),
        (7.0, 7.5, 7.0),
        (7.0, 7.0, 7.0),
    ],
)
def test_frequency_edge_warning_ignores_interior_or_invalid_ranges(
    frequency: float, low: float, high: float
) -> None:
    assert frequency_edge_warning(frequency, low, high, range_name="window") is None


def test_frequency_edge_warning_names_a_custom_parameter() -> None:
    warning = frequency_edge_warning(
        7.499, 7.0, 7.5, range_name="sweep", parameter_name="qubit_frequency"
    )

    assert warning is not None
    assert warning.message == "qubit_frequency=7.499 GHz is 1.0 MHz from the sweep [7, 7.5] GHz"


def test_frequency_edge_warning_uses_a_custom_margin() -> None:
    assert frequency_edge_warning(7.008, 7.0, 7.5, range_name="window") is None

    warning = frequency_edge_warning(7.008, 7.0, 7.5, range_name="window", margin_ghz=0.01)

    assert warning is not None
    assert "8.0 MHz" in warning.message


def test_frequency_edge_warning_with_zero_margin_flags_only_a_bound() -> None:
    assert frequency_edge_warning(7.0, 7.0, 7.5, range_name="window", margin_ghz=0) is not None
    assert frequency_edge_warning(7.001, 7.0, 7.5, range_name="window", margin_ghz=0) is None


@pytest.mark.parametrize("margin_ghz", [-0.001, float("nan"), float("inf"), float("-inf")])
def test_frequency_edge_warning_ignores_an_invalid_margin(margin_ghz: float) -> None:
    assert frequency_edge_warning(7.0, 7.0, 7.5, range_name="window", margin_ghz=margin_ghz) is None


@pytest.mark.parametrize("flag", [True, False])
@pytest.mark.parametrize("argument", ["frequency", "low", "high", "margin_ghz"])
def test_frequency_edge_warning_ignores_a_bool(argument: str, flag: bool) -> None:
    values: dict[str, Any] = {"frequency": 1.0, "low": 0.0, "high": 2.0, "margin_ghz": 1.0}
    values[argument] = flag

    assert frequency_edge_warning(range_name="window", **values) is None


@pytest.mark.parametrize("argument", ["frequency", "low", "high", "margin_ghz"])
def test_frequency_edge_warning_ignores_a_numpy_bool(argument: str) -> None:
    values: dict[str, Any] = {"frequency": 1.0, "low": 0.0, "high": 2.0, "margin_ghz": 1.0}
    values[argument] = np.bool_(True)

    assert frequency_edge_warning(range_name="window", **values) is None
