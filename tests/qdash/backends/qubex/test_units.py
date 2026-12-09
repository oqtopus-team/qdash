import math

import pytest

from qdash.backends.qubex.units import convert_param_value_for_yaml, to_qubex_base
from qdash.common.units import Unit

GREEK_MU_US = "μs"
MICRO_SIGN_US = "µs"


@pytest.mark.parametrize("value", [True, False, math.nan, math.inf, -math.inf])
def test_conversions_reject_bool_and_non_finite_values(value: float) -> None:
    with pytest.raises(ValueError, match="finite number"):
        to_qubex_base(value, Unit.GHz)
    with pytest.raises(ValueError, match="finite number"):
        convert_param_value_for_yaml(value, Unit.us, None)
    with pytest.raises(ValueError, match="finite number"):
        convert_param_value_for_yaml(value, Unit.au, None)
    with pytest.raises(ValueError, match="finite number"):
        convert_param_value_for_yaml(value, None, None)


@pytest.mark.parametrize(
    ("value", "unit", "expected"),
    [
        (5.0, Unit.MHz, 0.005),
        (8e9, "Hz", 8.0),
        (25.5, GREEK_MU_US, 25500.0),
        (2.0, "mhz", 0.002),
        (0.3, Unit.au, 0.3),
        (4.0, Unit.ndelay, 4.0),
    ],
)
def test_to_qubex_base(value: float, unit: Unit | str, expected: float) -> None:
    assert to_qubex_base(value, unit) == expected


@pytest.mark.parametrize(
    ("param_unit", "file_unit", "expected"),
    [
        (GREEK_MU_US, None, 25500.0),
        (GREEK_MU_US, "us", 25.5),
        (GREEK_MU_US, MICRO_SIGN_US, 25.5),
        (MICRO_SIGN_US, "ms", 0.0255),
        ("us", "ns", 25500.0),
        ("MHz", "", 0.0255),
        ("mhz", "MHz", 25.5),
        ("a.u.", "ns", 25.5),
        ("", None, 25.5),
    ],
)
def test_convert_param_value_for_yaml(
    param_unit: str, file_unit: str | None, expected: float
) -> None:
    assert convert_param_value_for_yaml(25.5, param_unit, file_unit) == expected


def test_convert_param_value_for_yaml_leaves_strings_and_unitless_values() -> None:
    assert convert_param_value_for_yaml("label", GREEK_MU_US, None) == "label"
    assert type(convert_param_value_for_yaml(3, None, "ns")) is int
    assert convert_param_value_for_yaml(3, None, "ns") == 3


def test_convert_param_value_for_yaml_rejects_greek_mu_file_unit() -> None:
    with pytest.raises(ValueError, match="Qubex does not recognize"):
        convert_param_value_for_yaml(25.5, GREEK_MU_US, GREEK_MU_US)


@pytest.mark.parametrize("file_unit", ["GHz", "a.u.", "invalid"])
def test_convert_param_value_for_yaml_rejects_incompatible_file_unit(file_unit: str) -> None:
    with pytest.raises(ValueError, match="Cannot convert"):
        convert_param_value_for_yaml(25.5, GREEK_MU_US, file_unit)
