"""Tests for metric unit normalization helpers."""

import logging
import statistics
from typing import Any

import pytest

from qdash.common.config.metrics import load_metrics_config, metric_storage_units
from qdash.common.units.metrics import (
    can_convert_metric_unit,
    convert_metric_value,
    merge_unit_average_buckets,
    metric_value_in_unit,
    resolve_metric_storage_unit,
)
from qdash.plugin_sdk import Unit


@pytest.mark.parametrize(
    ("unit", "scale", "expected"),
    [
        ("μs", 1, Unit.us),
        ("GHz", 1, Unit.GHz),
        ("MHz", 1, Unit.MHz),
        ("MHz", 1000, Unit.GHz),
        ("kHz", 1, Unit.kHz),
        ("kHz", 1_000_000, Unit.GHz),
        ("ns", 1, Unit.ns),
        ("ns", 1000, Unit.us),
        (Unit.MHz, 1000.0, Unit.GHz),
        ("%", 100, None),
        ("a.u.", 1, None),
        ("MHz/a.u.", 1, None),
        ("not-a-unit", 1, None),
    ],
)
def test_resolve_metric_storage_unit(unit: str, scale: float, expected: Unit | None) -> None:
    assert resolve_metric_storage_unit(unit, scale) == expected


def test_resolve_metric_storage_unit_rejects_a_scale_no_unit_produces() -> None:
    assert resolve_metric_storage_unit("MHz", 7) is None


def test_metrics_config_storage_units_match_parameter_storage_units() -> None:
    config = load_metrics_config()
    qubit = metric_storage_units(config.qubit_metrics)
    coupling = metric_storage_units(config.coupling_metrics)

    assert qubit["qubit_anharmonicity"] == Unit.MHz
    assert qubit["t1"] == Unit.us
    assert qubit["dispersive_shift"] == Unit.MHz
    assert qubit["average_readout_fidelity"] is None
    assert coupling["static_zz_interaction"] == Unit.kHz
    assert coupling["qubit_qubit_coupling_strength"] == Unit.MHz


@pytest.mark.parametrize(
    ("value", "from_unit", "target", "expected"),
    [
        (-250.0, "MHz", Unit.GHz, -0.25),
        (-20.0, "kHz", Unit.GHz, -0.00002),
        (-0.25, "GHz", Unit.GHz, -0.25),
        (25.5, "us", Unit.us, 25.5),
        (25500.0, "ns", Unit.us, 25.5),
        (0.95, "%", None, 0.95),
        (0.95, None, Unit.GHz, 0.95),
        (0.95, "", Unit.GHz, 0.95),
    ],
)
def test_convert_metric_value(
    value: float, from_unit: str | None, target: Unit | None, expected: float
) -> None:
    assert convert_metric_value(value, from_unit, target) == pytest.approx(expected)


@pytest.mark.parametrize("from_unit", ["bogus", "ns", "a.u."])
def test_convert_metric_value_keeps_unconvertible_values_and_warns(
    from_unit: str, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="qdash.common.units.metrics"):
        assert convert_metric_value(1.5, from_unit, Unit.GHz) == 1.5

    assert caplog.records


def test_can_convert_metric_unit() -> None:
    assert can_convert_metric_unit("MHz", Unit.GHz)
    assert can_convert_metric_unit("GHz", Unit.GHz)
    assert not can_convert_metric_unit("ns", Unit.GHz)
    assert not can_convert_metric_unit("bogus", Unit.GHz)
    assert not can_convert_metric_unit("", Unit.GHz)
    assert not can_convert_metric_unit("MHz", None)


def _converted_bucket(values: list[float], unit: str) -> tuple[int, float, float | None]:
    """Summarize ``values`` in their stored unit, as MongoDB does, then convert to GHz."""
    stddev = statistics.stdev(values) if len(values) > 1 else None
    return (
        len(values),
        convert_metric_value(statistics.mean(values), unit, Unit.GHz),
        convert_metric_value(stddev, unit, Unit.GHz) if stddev is not None else None,
    )


def test_merge_unit_average_buckets_matches_pooled_statistics() -> None:
    ghz = [-0.21, -0.215, -0.22]
    mhz = [-205.0, -230.0]
    khz = [-212_000.0]
    pooled = ghz + [v / 1000 for v in mhz] + [v / 1_000_000 for v in khz]

    mean, stddev = merge_unit_average_buckets(
        [
            _converted_bucket(ghz, "GHz"),
            _converted_bucket(mhz, "MHz"),
            _converted_bucket(khz, "kHz"),
        ]
    )

    assert mean == pytest.approx(statistics.mean(pooled), rel=1e-12)
    assert stddev == pytest.approx(statistics.stdev(pooled), rel=1e-9)


def test_merge_unit_average_buckets_single_bucket_is_identity() -> None:
    assert merge_unit_average_buckets([(3, 2.0, 0.5)]) == (2.0, 0.5)


def test_merge_unit_average_buckets_single_value_has_no_stddev() -> None:
    assert merge_unit_average_buckets([(1, 4.0, None)]) == (4.0, None)


def test_merge_unit_average_buckets_of_singletons_gives_their_stddev() -> None:
    mean, stddev = merge_unit_average_buckets([(1, 1.0, None), (1, 3.0, None)])

    assert mean == 2.0
    assert stddev == pytest.approx(statistics.stdev([1.0, 3.0]))


def test_merge_unit_average_buckets_requires_values() -> None:
    with pytest.raises(ValueError, match="without values"):
        merge_unit_average_buckets([])


@pytest.mark.parametrize(
    ("value", "unit", "target", "expected"),
    [
        (-0.3, "GHz", Unit.MHz, -300.0),
        (100.0, "KHz", Unit.kHz, 100.0),
        (-0.35953, "", Unit.MHz, None),
        (-0.35953, "   ", Unit.MHz, None),
        (-0.35953, None, Unit.MHz, None),
        (-310.0, "", None, -310.0),
        (-310.0, "ns", None, -310.0),
        (-300.0, "ns", Unit.MHz, None),
        (-300.0, "furlong", Unit.MHz, None),
        ("bad", "MHz", Unit.MHz, None),
        (True, "MHz", Unit.MHz, None),
        (None, "MHz", Unit.MHz, None),
    ],
)
def test_metric_value_in_unit(
    value: Any, unit: str | None, target: Unit | None, expected: float | None
) -> None:
    result = metric_value_in_unit(value, unit, target)
    if expected is None:
        assert result is None
    else:
        assert result == pytest.approx(expected)


def test_convert_metric_value_reads_legacy_khz_spelling() -> None:
    assert convert_metric_value(100.0, "KHz", Unit.GHz) == pytest.approx(0.0001)
