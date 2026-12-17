"""Unit conversion between QDash storage units and Tergite Tuner device-state units."""

from __future__ import annotations

import math

import numpy as np
import pytest

from qdash_tergite_emulator import units


def test_unit_helpers_round_trip():
    assert units.ghz_to_hz(6.15) == pytest.approx(6.15e9)
    assert units.hz_to_ghz(4.44e9) == pytest.approx(4.44)
    assert units.ns_to_s(28.0) == pytest.approx(28e-9)
    assert units.s_to_ns(2.8e-8) == pytest.approx(28.0)
    assert units.identity(0.5) == 0.5
    assert units.s_to_ns(units.ns_to_s(40.0)) == pytest.approx(40.0)
    assert units.hz_to_ghz(units.ghz_to_hz(7.25)) == pytest.approx(7.25)


def test_qdash_parameters_map_to_tergite_paths():
    assert {name: field.path for name, field in units.TERGITE_FIELDS.items()} == {
        "readout_frequency": "clock_freqs:readout",
        "qubit_frequency": "clock_freqs:f01",
        "pi_amplitude": "rxy:amp180",
        "pi_duration": "rxy:duration",
        "t1": "t1_time",
    }


def test_to_tergite_state_converts_each_unit():
    assert units.to_tergite_state(
        {
            "readout_frequency": 6.15,
            "qubit_frequency": 4.44,
            "pi_amplitude": 0.5,
            "pi_duration": 28,
            "t1": 60.0,
        }
    ) == {
        "clock_freqs:readout": pytest.approx(6.15e9),
        "clock_freqs:f01": pytest.approx(4.44e9),
        "rxy:amp180": pytest.approx(0.5),
        "rxy:duration": pytest.approx(28e-9),
        # Tergite's T1 analysis already reports μs, so the value passes through.
        "t1_time": pytest.approx(60.0),
    }


@pytest.mark.parametrize(
    ("name", "tergite", "qdash"),
    [
        ("readout_frequency", 6.832164502e9, 6.832164502),
        ("qubit_frequency", 4.8402e9, 4.8402),
        ("pi_amplitude", 0.5, 0.5),
        ("pi_duration", 2.8e-8, 28.0),
        ("t1", 60.0, 60.0),
    ],
)
def test_from_tergite_value_returns_qdash_units(name, tergite, qdash):
    assert units.from_tergite_value(name, tergite) == pytest.approx(qdash)


def test_a_measured_zero_stays_a_value():
    assert units.from_tergite_value("pi_amplitude", 0) == 0.0
    assert units.to_tergite_state({"pi_amplitude": 0.0}) == {"rxy:amp180": 0.0}


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf, np.float64("nan")])
def test_non_finite_values_are_rejected(value):
    with pytest.raises(ValueError, match="must be finite"):
        units.to_tergite_state({"qubit_frequency": value})
    with pytest.raises(ValueError, match="must be finite"):
        units.from_tergite_value("qubit_frequency", value)
    with pytest.raises(ValueError, match="must be finite"):
        units.ghz_to_hz(value)


@pytest.mark.parametrize("value", [True, False, "5.0", None, [5.0]])
def test_bools_and_non_numbers_are_rejected(value):
    with pytest.raises(TypeError, match="must be a number"):
        units.to_tergite_state({"qubit_frequency": value})
    with pytest.raises(TypeError, match="must be a number"):
        units.from_tergite_value("t1", value)


def test_unknown_parameters_are_rejected():
    with pytest.raises(ValueError, match="has no Tergite Tuner counterpart"):
        units.to_tergite_state({"readout_amplitude": 0.1})
    with pytest.raises(ValueError, match="supported parameters: pi_amplitude"):
        units.from_tergite_value("t2_echo", 30.0)


def test_numpy_scalars_are_numbers():
    assert units.from_tergite_value("readout_frequency", np.float64(6e9)) == pytest.approx(6.0)


def test_sweeps_convert_to_their_display_units():
    values, unit = units.sweep_in_display_unit("ro_frequencies", [6.0e9, 6.5e9])
    assert unit == "GHz"
    assert list(values) == pytest.approx([6.0, 6.5])
    values, unit = units.sweep_in_display_unit("delays", [8e-9, 1e-6])
    assert unit == "μs"
    assert list(values) == pytest.approx([0.008, 1.0])
    values, unit = units.sweep_in_display_unit("artificial_detunings", [-2.1e6])
    assert (unit, list(values)) == ("MHz", pytest.approx([-2.1]))
    values, unit = units.sweep_in_display_unit("T1_repetitions", [0, 1])
    assert (unit, list(values)) == ("", [0.0, 1.0])


@pytest.mark.parametrize(
    ("parameters", "message"),
    [
        ({"qubit_frequency": 1e308}, "frequency in Hz must be finite"),
        ({"readout_frequency": -1e308}, "frequency in Hz must be finite"),
    ],
)
def test_a_conversion_that_overflows_is_rejected(parameters, message):
    with pytest.raises(ValueError, match=message):
        units.to_tergite_state(parameters)


def test_a_tergite_value_that_overflows_is_rejected():
    with pytest.raises(ValueError, match="duration in ns must be finite"):
        units.from_tergite_value("pi_duration", 1e308)
    with pytest.raises(ValueError, match="duration in ns must be finite"):
        units.s_to_ns(1e308)
    with pytest.raises(ValueError, match="frequency in Hz must be finite"):
        units.ghz_to_hz(1e300)
