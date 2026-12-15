"""Qubit ID, unit, and calibration-default helpers a backend plugin imports from the SDK."""

from __future__ import annotations

import math

import pytest

from qdash.plugin_sdk import MuxMappingError, Unit, convert_unit, resolve_qid
from qdash.plugin_sdk.calibration import DEFAULT_READOUT_DURATION
from qdash.plugin_sdk.qubit import (
    DEFAULT_NUM_QUBITS,
    canonical_qid,
    normalize_qid,
    qid_number,
    qid_to_label,
)
from qdash.plugin_sdk.units import require_finite_number, scaled_unit


def test_calibration_defaults() -> None:
    assert DEFAULT_NUM_QUBITS == 64
    assert DEFAULT_READOUT_DURATION == 1024


@pytest.mark.parametrize(
    ("qid", "num_qubits", "label"),
    [("0", 64, "Q00"), ("7", 16, "Q07"), ("7", 144, "Q007"), ("123", 144, "Q123")],
)
def test_qid_to_label_pads_to_the_chip_width(qid: str, num_qubits: int, label: str) -> None:
    assert qid_to_label(qid, num_qubits) == label


@pytest.mark.parametrize("qid", ["Q07", "", "-1", "7a"])
def test_qid_to_label_rejects_non_numeric_ids(qid: str) -> None:
    with pytest.raises(ValueError, match="Invalid qid format"):
        qid_to_label(qid, 64)


@pytest.mark.parametrize(("qid", "number"), [("7", 7), ("Q07", 7), (" q012 ", 12), (0, 0)])
def test_qid_number_accepts_numeric_and_labelled_ids(qid: str | int, number: int) -> None:
    assert qid_number(qid) == number
    assert normalize_qid(qid) == str(number)


@pytest.mark.parametrize("qid", [-1, "Q", "7-8", "abc"])
def test_qid_number_rejects_non_qubit_ids(qid: str | int) -> None:
    with pytest.raises(MuxMappingError, match="Invalid qubit ID"):
        qid_number(qid)


def test_mux_mapping_error_is_a_value_error() -> None:
    assert issubclass(MuxMappingError, ValueError)


def test_canonical_qid_keeps_unknown_ids_verbatim() -> None:
    assert canonical_qid("Q07") == "7"
    assert canonical_qid(3) == "3"
    assert canonical_qid("coupler-1") == "coupler-1"


@pytest.mark.parametrize(("value", "expected"), [(1, 1.0), (2.5, 2.5), (-0.0, -0.0)])
def test_require_finite_number_returns_a_float(value: float, expected: float) -> None:
    result = require_finite_number(value)

    assert isinstance(result, float)
    assert result == expected


@pytest.mark.parametrize("value", [True, math.nan, math.inf, "1.0", None])
def test_require_finite_number_rejects_bools_and_non_finite_values(value: object) -> None:
    with pytest.raises(ValueError, match="Expected a finite number"):
        require_finite_number(value)  # ty: ignore[invalid-argument-type]


@pytest.mark.parametrize(
    ("raw", "unit"),
    [
        ("GHz", Unit.GHz),
        (" ghz ", Unit.GHz),
        ("KHz", Unit.kHz),
        ("us", Unit.us),
        ("µs", Unit.us),
        ("μs", Unit.us),
        (Unit.ns, Unit.ns),
    ],
)
def test_scaled_unit_matches_frequency_and_time_units(raw: Unit | str, unit: Unit) -> None:
    assert scaled_unit(raw) is unit


@pytest.mark.parametrize("raw", ["a.u.", "dB", "", "MHz/a.u.", "furlong"])
def test_scaled_unit_is_none_outside_frequency_and_time(raw: str) -> None:
    assert scaled_unit(raw) is None


def test_convert_unit_rejects_non_finite_values() -> None:
    with pytest.raises(ValueError, match="Expected a finite number"):
        convert_unit(math.nan, Unit.GHz, Unit.MHz)


@pytest.mark.parametrize(
    ("task_qid", "role", "qid"),
    [
        ("0-1", "control", "0"),
        ("0-1", "target", "1"),
        ("0-1", "coupling", "0-1"),
        ("0-1", "", "0-1"),
        ("3", "self", "3"),
        ("3", "control", "3"),
        ("Q0-Q1", "target", "Q0-Q1"),
    ],
)
def test_resolve_qid_maps_roles_to_qubits(task_qid: str, role: str, qid: str) -> None:
    assert resolve_qid(task_qid, role) == qid
