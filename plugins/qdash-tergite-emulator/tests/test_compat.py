"""Tests for the shims over the device element API of different tergite-tuner releases."""

from __future__ import annotations

import warnings
from importlib import metadata

import pytest

from qdash_tergite_emulator.backend.compat import (
    close_element,
    scheduler_version,
    setting_value,
)


class _Parameter:
    """A QCoDeS-style parameter: calling it returns its value (tergite-tuner 2026.10)."""

    def __init__(self, value: object) -> None:
        self._value = value

    def __call__(self) -> object:
        return self._value


class _Instrument:
    """Stands in for ``qcodes.instrument.Instrument``."""

    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


class _PydanticElement:
    """Mirrors the qblox-scheduler 1.0 element (tergite-tuner 2026.12): ``close()`` only warns."""

    def close(self) -> None:
        warnings.warn("ExtendedTransmon is not an instrument, no need to close it!", stacklevel=2)


@pytest.mark.parametrize("setting", [_Parameter(20e-9), 20e-9], ids=["parameter", "attribute"])
def test_setting_value_reads_a_parameter_or_a_plain_value(setting):
    assert setting_value(setting) == pytest.approx(20e-9)


def test_setting_value_keeps_a_measured_zero():
    assert setting_value(_Parameter(0)) == 0.0


@pytest.mark.parametrize("value", [None, True, "20e-9"])
def test_setting_value_rejects_a_non_numeric_setting(value):
    with pytest.raises(TypeError, match="numeric device element setting"):
        setting_value(_Parameter(value))
    with pytest.raises(TypeError, match="numeric device element setting"):
        setting_value(value)


def test_close_element_closes_a_qcodes_instrument():
    instrument = _Instrument()
    close_element(instrument, _Instrument)
    assert instrument.closed


@pytest.mark.parametrize("instrument_type", [_Instrument, None], ids=["qcodes", "no-qcodes"])
def test_close_element_leaves_a_non_instrument_alone(instrument_type):
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        close_element(_PydanticElement(), instrument_type)


def _installed(versions: dict[str, str]):
    def version(name: str) -> str:
        try:
            return versions[name]
        except KeyError:
            raise metadata.PackageNotFoundError(name) from None

    return version


@pytest.mark.parametrize(
    ("versions", "expected"),
    [
        ({"qblox-scheduler": "1.0.0b6"}, "qblox-scheduler 1.0.0b6"),
        ({"quantify-scheduler": "0.25.0"}, "quantify-scheduler 0.25.0"),
    ],
    ids=["tergite-2026.12", "tergite-2026.10"],
)
def test_scheduler_version_reports_the_installed_scheduler(versions, expected):
    assert scheduler_version(_installed(versions)) == expected


def test_scheduler_version_without_a_scheduler_raises():
    with pytest.raises(metadata.PackageNotFoundError):
        scheduler_version(_installed({}))
